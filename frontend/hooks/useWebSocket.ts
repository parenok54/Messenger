'use client';

import { useEffect, useRef, useCallback } from 'react';
import toast from 'react-hot-toast';
import { useAuthStore, useChatStore } from '@/store/useStore';
import { WsEvent } from '@/types';
import { authApi, chatsApi, forceLogout } from '@/lib/api';
import { soundEffects } from '@/lib/sound';
import { pushNotifications } from '@/lib/notifications';

// Глобальный диспетчер событий WebRTC (чтобы окно звонка могло слушать answer/candidates)
type WsCallback = (data: any) => void;
const callListeners = new Set<WsCallback>();
const earlyCallEventsBuffer: any[] = [];

export function subscribeToCallEvents(callback: WsCallback) {
  callListeners.add(callback);
  if (earlyCallEventsBuffer.length > 0) {
    const eventsToDrain = [...earlyCallEventsBuffer];
    earlyCallEventsBuffer.length = 0;
    eventsToDrain.forEach((evt) => {
      try {
        callback(evt);
      } catch (err) {
        console.error('Error delivering buffered call event', err);
      }
    });
  }
  return () => {
    callListeners.delete(callback);
  };
}

export function clearCallEventsBuffer() {
  earlyCallEventsBuffer.length = 0;
}

/** Событие окна: соединение восстановлено — компоненты могут догрузить пропущенное. */
export const WS_RECONNECTED_EVENT = 'ws-reconnected';

const WS_URL = process.env.NEXT_PUBLIC_WS_URL || 'ws://localhost:8000/ws';
const PING_INTERVAL_MS = 25_000;
const MAX_BACKOFF_MS = 30_000;
const TYPING_SEND_INTERVAL_MS = 3_000;   // typing_start не чаще раза в 3 с
const TYPING_IDLE_MS = 4_000;            // после паузы в наборе — typing_stop
const TYPING_EXPIRE_MS = 6_000;          // чужой индикатор гаснет, если stop потерялся

async function reloadChat(chatId: string) {
  try {
    const res = await chatsApi.getById(chatId);
    const { chats, updateChat, setChats } = useChatStore.getState();
    const existing = chats.find((c) => c.id === chatId);
    if (existing) {
      updateChat(res.data); // сохраняет last_message и unread_count
    } else {
      setChats([res.data, ...chats]);
    }
  } catch (err: any) {
    // 403/404 — нас больше нет в чате или чат удалён
    if (err?.response?.status === 403 || err?.response?.status === 404) {
      useChatStore.getState().removeChat(chatId);
    }
  }
}

export function useWebSocket(refreshChats?: () => void) {
  const token = useAuthStore((s) => s.token);
  const socketRef = useRef<WebSocket | null>(null);

  // Колбэк обновления списка чатов, чтобы не пересоздавать WS-соединение
  const refreshChatsRef = useRef<(() => void) | undefined>(refreshChats);
  refreshChatsRef.current = refreshChats;

  // Троттлинг typing: время последней отправки и таймеры typing_stop по чатам
  const typingSentAtRef = useRef<Record<string, number>>({});
  const typingStopTimersRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({});

  useEffect(() => {
    if (!token) return;

    let isSubscribed = true;
    let pingInterval: ReturnType<typeof setInterval> | null = null;
    let reconnectTimeout: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;
    let hasConnectedBefore = false;
    let connecting = false;
    const typingExpireTimers: Record<string, ReturnType<typeof setTimeout>> = {};

    const scheduleReconnect = () => {
      if (!isSubscribed || reconnectTimeout) return;
      // Экспоненциальная задержка с небольшим разбросом, чтобы после падения
      // сервера все клиенты не переподключались в одну и ту же секунду
      const base = Math.min(MAX_BACKOFF_MS, 1000 * 2 ** attempt);
      const delay = base / 2 + Math.random() * (base / 2);
      attempt += 1;
      reconnectTimeout = setTimeout(() => {
        reconnectTimeout = null;
        connect();
      }, delay);
    };

    const expireTypingLater = (chatId: string, userId: string) => {
      const key = `${chatId}:${userId}`;
      if (typingExpireTimers[key]) clearTimeout(typingExpireTimers[key]);
      typingExpireTimers[key] = setTimeout(() => {
        useChatStore.getState().setTyping(chatId, userId, false);
        delete typingExpireTimers[key];
      }, TYPING_EXPIRE_MS);
    };

    async function connect() {
      if (!isSubscribed || connecting) return;
      const current = socketRef.current;
      if (current && (current.readyState === WebSocket.OPEN || current.readyState === WebSocket.CONNECTING)) return;
      connecting = true;

      // Билет вместо токена в URL: токен не попадает в логи прокси.
      // Запрос идёт через axios — при истёкшем токене интерцептор сам его
      // обновит, а если сессия отозвана — разлогинит.
      let ticket: string;
      try {
        ticket = (await authApi.wsTicket()).data.ticket;
      } catch {
        connecting = false;
        scheduleReconnect();
        return;
      }
      connecting = false;
      if (!isSubscribed) return;

      const ws = new WebSocket(`${WS_URL}?ticket=${encodeURIComponent(ticket)}`);
      socketRef.current = ws;

      ws.onopen = () => {
        attempt = 0;
        pingInterval = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: 'ping' }));
          }
        }, PING_INTERVAL_MS);

        if (hasConnectedBefore) {
          // Пока соединения не было, события могли потеряться — догружаем
          refreshChatsRef.current?.();
          window.dispatchEvent(new Event(WS_RECONNECTED_EVENT));
        }
        hasConnectedBefore = true;
      };

      ws.onmessage = (event) => {
        try {
          const data: WsEvent = JSON.parse(event.data);
          const {
            addMessage,
            updateMessage,
            deleteMessage,
            setTyping,
            setIncomingCall,
          } = useChatStore.getState();
          const myId = useAuthStore.getState().user?.id;

          const isCallEvent =
            data.type === 'call_offer' ||
            data.type === 'call_answer' ||
            data.type === 'ice_candidate' ||
            data.type === 'call_end' ||
            data.type === 'media_state';

          if (isCallEvent) {
            if (callListeners.size === 0) {
              earlyCallEventsBuffer.push(data);
              if (earlyCallEventsBuffer.length > 100) earlyCallEventsBuffer.shift();
            } else {
              callListeners.forEach((listener) => {
                try {
                  listener(data);
                } catch (e) {
                  console.error('Error in callListener', e);
                }
              });
            }
          }

          switch (data.type) {
            case 'new_message': {
              addMessage(data.message.chat_id, data.message);
              const curUser = useAuthStore.getState().user;
              const isOtherSender = data.message.sender?.id !== curUser?.id;

              if (isOtherSender) {
                soundEffects.playReceived();

                // Показываем Push-уведомление, если вкладка не активна или открыт другой чат
                const isTabInactive = typeof document !== 'undefined' && (document.hidden || !document.hasFocus());
                const isDifferentChat = useChatStore.getState().activeChatId !== data.message.chat_id;

                if (isTabInactive || isDifferentChat) {
                  const chats = useChatStore.getState().chats;
                  const targetChat = chats.find((c) => c.id === data.message.chat_id);
                  const senderName = data.message.sender?.display_name || data.message.sender?.username || 'Собеседник';
                  const title = targetChat && targetChat.type !== 'private'
                    ? `${targetChat.title}: ${senderName}`
                    : senderName;

                  let body = data.message.content || '';
                  if (data.message.type === 'image') body = '📷 Фотография';
                  else if (data.message.type === 'video') body = '🎥 Видеозапись';
                  else if (data.message.type === 'voice') body = '🎙️ Голосовое сообщение';
                  else if (data.message.type === 'file') body = `📎 ${data.message.file_name || 'Файл'}`;

                  pushNotifications.show({
                    title,
                    body,
                    icon: data.message.sender?.avatar_url || targetChat?.avatar_url || undefined,
                    chatId: data.message.chat_id,
                  });
                }
              }
              break;
            }
            case 'message_edited':
              updateMessage(data.message.chat_id, data.message);
              break;
            case 'message_deleted':
              deleteMessage(data.chat_id, data.message_id);
              useChatStore.getState().removeChatMessageRef(data.chat_id, data.message_id);
              break;
            case 'message_reaction':
              useChatStore.getState().updateMessageReactions(data.chat_id, data.message_id, data.reactions);
              break;
            case 'chat_pinned_message':
              useChatStore.getState().setChatPinnedMessage(
                data.chat_id,
                data.pinned_message_id,
                data.pinned_message
              );
              if (data.pinned_message_id) {
                soundEffects.playPin();
              }
              break;
            case 'typing':
              if (data.user_id === myId) break;
              setTyping(data.chat_id, data.user_id, data.action === 'start');
              if (data.action === 'start') expireTypingLater(data.chat_id, data.user_id);
              break;
            case 'read_receipt':
              if (data.read_at) {
                useChatStore.getState().updateMemberRead(data.chat_id, data.user_id, data.read_at);
              }
              break;
            case 'member_added':
              if (useChatStore.getState().chats.some((c) => c.id === data.chat_id)) {
                reloadChat(data.chat_id);
              } else {
                // Нас добавили в новый чат — он должен сразу появиться в списке
                refreshChatsRef.current?.();
              }
              break;
            case 'member_removed':
              if (data.user_id === myId) {
                const removedChat = useChatStore.getState().chats.find((c) => c.id === data.chat_id);
                useChatStore.getState().removeChat(data.chat_id);
                if (removedChat && data.removed_by !== myId) {
                  toast(`Вас удалили из «${removedChat.title || 'чата'}»`, { icon: '🚪' });
                }
              } else {
                reloadChat(data.chat_id);
              }
              break;
            case 'member_role_changed':
            case 'chat_roles_updated':
              reloadChat(data.chat_id);
              break;
            case 'chat_updated':
              useChatStore.getState().patchChat(data.chat_id, {
                title: data.title,
                description: data.description,
                avatar_url: data.avatar_url,
              });
              break;
            case 'chat_deleted': {
              const deletedChat = useChatStore.getState().chats.find((c) => c.id === data.chat_id);
              useChatStore.getState().removeChat(data.chat_id);
              if (deletedChat && data.deleted_by !== myId) {
                toast(`Чат «${deletedChat.title || 'без названия'}» удалён владельцем`, { icon: '🗑️' });
              }
              break;
            }
            case 'user_online':
              useChatStore.getState().updateMemberOnline(
                data.user_id,
                Boolean(data.is_online),
                data.last_seen
              );
              break;
            case 'error':
              // Ошибка от сервера (нет доступа к чату, нет общего чата для звонка и т.п.)
              if (data.detail) toast.error(data.detail);
              break;
            case 'call_offer':
              if (useChatStore.getState().activeCall) {
                if (socketRef.current?.readyState === WebSocket.OPEN) {
                  socketRef.current.send(
                    JSON.stringify({
                      type: 'call_end',
                      target_user_id: data.from_user_id,
                      chat_id: data.chat_id,
                      reason: 'busy',
                    })
                  );
                }
                break;
              }
              soundEffects.startIncomingRingtone();
              pushNotifications.show({
                title: '📞 Входящий звонок',
                body: `${data.from_user_name} звонит вам (${data.is_video ? 'видео' : 'аудио'})...`,
                chatId: data.chat_id,
              });
              setIncomingCall({
                targetUserId: data.from_user_id,
                targetUserName: data.from_user_name,
                chatId: data.chat_id,
                isVideo: data.is_video,
                isIncoming: true,
                offer: data.offer,
              });
              break;
            case 'call_end':
              clearCallEventsBuffer();
              soundEffects.stopCallSounds();
              soundEffects.playCallEnd();
              useChatStore.getState().setActiveCall(null);
              useChatStore.getState().setIncomingCall(null);
              break;
            default:
              break;
          }
        } catch (err) {
          console.error('Failed to parse WS event', err);
        }
      };

      ws.onclose = (ev) => {
        if (pingInterval) clearInterval(pingInterval);
        pingInterval = null;
        if (socketRef.current === ws) socketRef.current = null;
        if (!isSubscribed) return;
        if (ev.code === 4004) {
          // Пользователь удалён — сессию не восстановить
          forceLogout();
          return;
        }
        // 4001 (токен истёк / сессия отозвана) и обрывы сети: переподключаемся.
        // Запрос нового билета либо обновит токен, либо разлогинит.
        scheduleReconnect();
      };

      ws.onerror = () => {
        ws.close();
      };
    }

    // Вернулись в сеть или на вкладку — переподключаемся сразу, не дожидаясь таймера
    const reconnectNow = () => {
      if (!isSubscribed) return;
      if (document.visibilityState === 'hidden') return;
      const current = socketRef.current;
      if (current && current.readyState <= WebSocket.OPEN) return;
      if (reconnectTimeout) {
        clearTimeout(reconnectTimeout);
        reconnectTimeout = null;
      }
      attempt = 0;
      connect();
    };
    window.addEventListener('online', reconnectNow);
    document.addEventListener('visibilitychange', reconnectNow);

    connect();

    return () => {
      isSubscribed = false;
      window.removeEventListener('online', reconnectNow);
      document.removeEventListener('visibilitychange', reconnectNow);
      if (pingInterval) clearInterval(pingInterval);
      if (reconnectTimeout) clearTimeout(reconnectTimeout);
      Object.values(typingExpireTimers).forEach(clearTimeout);
      const ws = socketRef.current;
      socketRef.current = null;
      // 4000 — закрытие по нашей инициативе (смена токена / выход)
      ws?.close(4000, 'client closing');
    };
  }, [token]);

  const send = useCallback((payload: unknown): boolean => {
    const ws = socketRef.current;
    if (ws?.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }, []);

  /** Отправить сообщение. false — сокет не подключён (вызывающий отправит через REST). */
  const sendMessage = useCallback(
    (chatId: string, content: string, replyToId?: string): boolean =>
      send({ type: 'send_message', chat_id: chatId, content, reply_to_id: replyToId || null }),
    [send]
  );

  const sendTyping = useCallback(
    (chatId: string, isTyping: boolean) => {
      const timers = typingStopTimersRef.current;
      if (timers[chatId]) {
        clearTimeout(timers[chatId]);
        delete timers[chatId];
      }
      if (!isTyping) {
        if (typingSentAtRef.current[chatId]) {
          delete typingSentAtRef.current[chatId];
          send({ type: 'typing_stop', chat_id: chatId });
        }
        return;
      }
      const now = Date.now();
      const last = typingSentAtRef.current[chatId] || 0;
      if (now - last > TYPING_SEND_INTERVAL_MS) {
        if (send({ type: 'typing_start', chat_id: chatId })) {
          typingSentAtRef.current[chatId] = now;
        }
      }
      timers[chatId] = setTimeout(() => {
        delete timers[chatId];
        if (typingSentAtRef.current[chatId]) {
          delete typingSentAtRef.current[chatId];
          send({ type: 'typing_stop', chat_id: chatId });
        }
      }, TYPING_IDLE_MS);
    },
    [send]
  );

  const sendRead = useCallback(
    (chatId: string, messageId?: string) => {
      send({ type: 'read', chat_id: chatId, message_id: messageId || null });
    },
    [send]
  );

  const sendReaction = useCallback(
    (chatId: string, messageId: string, emoji: string): boolean =>
      send({ type: 'reaction', chat_id: chatId, message_id: messageId, emoji }),
    [send]
  );

  const sendPinMessage = useCallback(
    (chatId: string, messageId: string | null) => {
      send({ type: 'pin_message', chat_id: chatId, message_id: messageId });
    },
    [send]
  );

  const sendWsRaw = useCallback((payload: any) => {
    send(payload);
  }, [send]);

  return { sendMessage, sendTyping, sendRead, sendReaction, sendPinMessage, sendWsRaw };
}
