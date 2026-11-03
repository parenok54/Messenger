"""
WebSocket Gateway

Подключение:  ws://host/ws?ticket=<билет из POST /api/v1/auth/ws-ticket>
              (устаревший вариант: ?token=<access JWT>)
Коды закрытия: 4001 — не авторизован / сессия отозвана, 4004 — пользователь не найден.

Протокол:
  Клиент → Сервер:
    { "type": "send_message",   "chat_id": "...", "content": "...", "reply_to_id": null }
    { "type": "typing_start",   "chat_id": "..." }
    { "type": "typing_stop",    "chat_id": "..." }
    { "type": "read",           "chat_id": "...", "message_id": "..." }
    { "type": "reaction",       "chat_id": "...", "message_id": "...", "emoji": "👍" }
    { "type": "pin_message",    "chat_id": "...", "message_id": "..." | null }
    { "type": "call_offer",     "target_user_id": "...", "chat_id": "...", "offer": {...}, "is_video": bool }
    { "type": "call_answer",    "target_user_id": "...", "answer": {...} }
    { "type": "ice_candidate",  "target_user_id": "...", "candidate": {...} }
    { "type": "call_end",       "target_user_id": "...", "reason": "..." }
    { "type": "media_state",    "target_user_id": "...", "is_video_enabled": bool, "is_audio_enabled": bool, "is_screen_sharing": bool }
    { "type": "ping" }

  Сервер → Клиент:
    { "type": "new_message",         "message": { ...MessageOut } }
    { "type": "message_edited",      "message": { ...MessageOut } }
    { "type": "message_deleted",     "message_id": "...", "chat_id": "..." }
    { "type": "message_reaction",    "chat_id": "...", "message_id": "...", "reactions": [...] }
    { "type": "chat_pinned_message", "chat_id": "...", "pinned_message_id": "..." | null, "pinned_message": {...} | null }
    { "type": "typing",              "chat_id": "...", "user_id": "...", "action": "start"|"stop" }
    { "type": "read_receipt",        "chat_id": "...", "message_id": "...", "user_id": "...", "read_at": "..." }
    { "type": "member_added",        "chat_id": "...", "user_id": "...", "added_by": "..." }   (в т.ч. при создании чата)
    { "type": "member_removed",      "chat_id": "...", "user_id": "...", "removed_by": "..." } (получает и удалённый)
    { "type": "member_role_changed", "chat_id": "...", "user_id": "...", "new_role": "..." }
    { "type": "chat_roles_updated",  "chat_id": "..." }
    { "type": "chat_updated",        "chat_id": "...", "title": "...", "description": "...", "avatar_url": "..." }
    { "type": "chat_deleted",        "chat_id": "...", "deleted_by": "..." }
    { "type": "user_online",         "user_id": "...", "is_online": bool, "last_seen": "..." | null }
    { "type": "call_offer" | "call_answer" | "ice_candidate" | "call_end" | "media_state", "from_user_id": "...", "chat_id": "...", ... }
    { "type": "pong" }
    { "type": "error",               "detail": "..." }

Ограничения: кадр до 64 КБ, до 200 кадров за 10 секунд на соединение.
"""

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.redis import get_redis
from app.core.security import verify_token
from app.core.sessions import is_token_current
from app.core.database import AsyncSessionLocal
from app.models.user import User
from app.models.chat import Chat, ChatMember, ChatType, MemberRole
from app.models.message import Message, MessageType
from app.schemas.message import MAX_EMOJI_LENGTH, MessageCreate, MessageOut
from app.services import chat_service, message_service
from app.services.auth_service import redeem_ws_ticket
from app.services.events import broadcast_to_chat, publish_to_user, user_channel  # noqa: F401

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_uuid(value) -> uuid.UUID | None:
    """Разобрать UUID, не роняя WS-соединение исключением."""
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


# ---------- Redis PubSub Listener ----------

async def redis_listener(user_id: str, ws: WebSocket):
    """Подписаться на Redis-канал пользователя и форвардить сообщения в WS."""
    redis = await get_redis()
    channel = user_channel(user_id)
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel)
    try:
        async for msg in pubsub.listen():
            if msg["type"] == "message":
                try:
                    data = json.loads(msg["data"])
                except (json.JSONDecodeError, TypeError):
                    logger.warning("bad redis payload on channel %s", channel)
                    continue
                try:
                    await ws.send_json(data)
                except (WebSocketDisconnect, RuntimeError):
                    # Сокет закрыт или упал — завершаем слушатель
                    break
    except (WebSocketDisconnect, asyncio.CancelledError):
        pass
    except Exception:
        logger.exception("redis_listener error")
    finally:
        try:
            await pubsub.unsubscribe(channel)
            await pubsub.close()
        except Exception:
            pass


# publish_to_user / broadcast_to_chat живут в app.services.events;
# реэкспорт оставлен для обратной совместимости импортов.


async def _get_membership(
    chat_id: uuid.UUID, user_id: uuid.UUID, db: AsyncSession
) -> tuple[ChatMember, Chat] | None:
    """Вернуть (участник, чат) или None, если пользователь не в чате."""
    result = await db.execute(
        select(ChatMember, Chat)
        .join(Chat, Chat.id == ChatMember.chat_id)
        .where(ChatMember.chat_id == chat_id, ChatMember.user_id == user_id)
    )
    return result.first()


async def notify_presence(
    user_id: str, is_online: bool, db: AsyncSession, last_seen: datetime | None = None
):
    """Разослать всем, у кого есть общий чат, событие user_online."""
    user_uuid = _parse_uuid(user_id)
    if not user_uuid:
        return

    result = await db.execute(
        select(ChatMember.user_id)
        .where(
            ChatMember.chat_id.in_(
                select(ChatMember.chat_id).where(ChatMember.user_id == user_uuid)
            ),
            ChatMember.user_id != user_uuid,
        )
        .distinct()
    )
    payload = {
        "type": "user_online",
        "user_id": user_id,
        "is_online": is_online,
        "last_seen": last_seen.isoformat() if last_seen else None,
    }
    for uid in result.scalars().all():
        await publish_to_user(str(uid), payload)


# ---------- Message handling ----------

def _error_detail(exc: Exception) -> str:
    """Текст ошибки для клиента: детали HTTPException, без внутренностей прочих исключений."""
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    return "Внутренняя ошибка"


async def handle_send_message(data: dict, user: User, db: AsyncSession):
    chat_id = _parse_uuid(data.get("chat_id"))
    raw_content = data.get("content")
    if not chat_id or not isinstance(raw_content, str):
        return {"type": "error", "detail": "chat_id и content обязательны"}

    reply_to_id = _parse_uuid(data.get("reply_to_id"))
    if data.get("reply_to_id") and not reply_to_id:
        return {"type": "error", "detail": "Некорректный reply_to_id"}

    # Та же валидация и те же права, что и у REST-эндпоинта
    try:
        payload = MessageCreate(content=raw_content, reply_to_id=reply_to_id)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        detail = str(first.get("msg", "Некорректное сообщение")).removeprefix("Value error, ")
        return {"type": "error", "detail": detail}

    try:
        await message_service.send_message(chat_id, payload, user, db)
    except HTTPException as exc:
        return {"type": "error", "detail": str(exc.detail)}
    return None


async def handle_typing(data: dict, user: User, action: str, db: AsyncSession):
    chat_id = _parse_uuid(data.get("chat_id"))
    if not chat_id:
        return

    if not await _get_membership(chat_id, user.id, db):
        return

    await broadcast_to_chat(
        str(chat_id),
        {
            "type": "typing",
            "chat_id": str(chat_id),
            "user_id": str(user.id),
            "action": action,
        },
        db,
    )


async def handle_read(data: dict, user: User, db: AsyncSession):
    chat_id = _parse_uuid(data.get("chat_id"))
    if not chat_id:
        return

    message_id = _parse_uuid(data.get("message_id"))
    try:
        await chat_service.mark_chat_read(chat_id, user.id, db, message_id)
    except HTTPException:
        await db.rollback()


async def handle_reaction(data: dict, user: User, db: AsyncSession) -> dict | None:
    """Обработка реакции на сообщение (добавить/удалить)."""
    chat_id = _parse_uuid(data.get("chat_id"))
    message_id = _parse_uuid(data.get("message_id"))
    emoji = data.get("emoji")
    if not chat_id or not message_id or not isinstance(emoji, str) or not emoji:
        return {"type": "error", "detail": "chat_id, message_id и emoji обязательны"}
    if len(emoji) > MAX_EMOJI_LENGTH:
        return {"type": "error", "detail": "Некорректная реакция"}

    try:
        await message_service.toggle_reaction(chat_id, message_id, user.id, emoji, db)
    except HTTPException as e:
        return {"type": "error", "detail": str(e.detail)}
    return None


# ---------- Call signaling ----------

async def handle_call_signal(
    data: dict, user: User, msg_type: str, db: AsyncSession
) -> dict | None:
    """
    Сигналинг WebRTC. Проверяем, что отправитель и цель состоят
    в одном приватном чате, иначе любой мог бы слать произвольному
    пользователю offer / answer / ice_candidate.
    """
    target_id = _parse_uuid(data.get("target_user_id"))
    if not target_id:
        return {"type": "error", "detail": "Некорректный target_user_id"}

    if target_id == user.id:
        return {"type": "error", "detail": "Нельзя позвонить самому себе"}

    chat_id = _parse_uuid(data.get("chat_id"))
    effective_chat_id = None

    if chat_id:
        # Проверяем, что оба пользователя состоят в переданном чате
        m_res = await db.execute(
            select(ChatMember.user_id).where(
                ChatMember.chat_id == chat_id,
                ChatMember.user_id.in_([user.id, target_id]),
            )
        )
        members = set(m_res.scalars().all())
        if user.id in members and target_id in members:
            effective_chat_id = chat_id
        else:
            return {"type": "error", "detail": "Пользователи не состоят в общем чате"}
    else:
        # Поиск общего приватного чата
        common_chat = await db.execute(
            select(Chat)
            .join(ChatMember, Chat.id == ChatMember.chat_id)
            .where(
                Chat.type == ChatType.private,
                ChatMember.user_id == user.id,
                Chat.id.in_(
                    select(ChatMember.chat_id).where(ChatMember.user_id == target_id)
                ),
            )
            .limit(1)
        )
        shared_chat = common_chat.scalar_one_or_none()
        if not shared_chat:
            return {"type": "error", "detail": "Нет общего чата с этим пользователем"}
        effective_chat_id = shared_chat.id

    payload: dict = {
        "type": msg_type,
        "from_user_id": str(user.id),
        "chat_id": str(effective_chat_id),
    }

    if msg_type == "call_offer":
        payload["from_user_name"] = user.display_name or user.phone
        payload["offer"] = data.get("offer")
        payload["is_video"] = bool(data.get("is_video", False))
    elif msg_type == "call_answer":
        payload["answer"] = data.get("answer")
    elif msg_type == "ice_candidate":
        payload["candidate"] = data.get("candidate")
    elif msg_type == "call_end":
        # причина завершения: отмена, отбой, занято
        payload["reason"] = data.get("reason") or "ended"
    elif msg_type == "media_state":
        payload["is_video_enabled"] = bool(data.get("is_video_enabled", False))
        payload["is_audio_enabled"] = bool(data.get("is_audio_enabled", True))
        payload["is_screen_sharing"] = bool(data.get("is_screen_sharing", False))

    await publish_to_user(str(target_id), payload)
    return None


async def handle_pin_message(data: dict, user: User, db: AsyncSession):
    """Закрепить или открепить сообщение в чате."""
    chat_id = _parse_uuid(data.get("chat_id"))
    msg_id = _parse_uuid(data.get("message_id"))
    if not chat_id:
        return {"type": "error", "detail": "Не указан chat_id"}
    try:
        chat = await chat_service.pin_message(chat_id, msg_id, user, db)
        pinned_out = (
            MessageOut.model_validate(chat.pinned_message).model_dump(mode="json")
            if chat.pinned_message
            else None
        )
        await broadcast_to_chat(
            str(chat_id),
            {
                "type": "chat_pinned_message",
                "chat_id": str(chat_id),
                "pinned_message_id": str(msg_id) if msg_id else None,
                "pinned_message": pinned_out,
            },
            db,
        )
        return None
    except HTTPException as e:
        return {"type": "error", "detail": str(e.detail)}


# ---------- Main WS endpoint ----------

MAX_FRAME_BYTES = 64 * 1024          # SDP-offer с кандидатами укладывается с запасом
RATE_LIMIT_WINDOW_SECONDS = 10
RATE_LIMIT_MAX_FRAMES = 200          # ~20 кадров/с в среднем (ICE-кандидаты идут пачками)
TOKEN_RECHECK_SECONDS = 60


async def _authenticate(token: str | None, ticket: str | None) -> dict | None:
    """Проверить билет (предпочтительно) или access-токен. Вернуть {"sub", "ver"}."""
    if ticket:
        payload = await redeem_ws_ticket(ticket)
    elif token:
        payload = verify_token(token, "access")
    else:
        payload = None

    if not payload:
        return None
    if not await is_token_current(payload):
        return None
    return payload


async def websocket_endpoint(websocket: WebSocket, token: str | None = None, ticket: str | None = None):
    """
    Точка входа для WebSocket соединений.
    URL: ws://host/ws?ticket=<одноразовый билет из POST /auth/ws-ticket>
    (устаревший вариант: ws://host/ws?token=<jwt>)
    """
    payload = await _authenticate(token, ticket)
    if not payload:
        await websocket.accept()
        await websocket.close(code=4001, reason="Unauthorized")
        return

    user_id = payload.get("sub")
    parsed_uid = _parse_uuid(user_id)
    await websocket.accept()

    if not parsed_uid:
        await websocket.close(code=4004, reason="Invalid user id")
        return

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(User).where(User.id == parsed_uid))
        user = result.scalar_one_or_none()
        if not user:
            await websocket.close(code=4004, reason="User not found")
            return

        # Подписка на Redis-канал ДО статуса online,
        # чтобы не пропустить входящие сообщения
        listener_task = asyncio.create_task(redis_listener(str(parsed_uid), websocket))

        # Считаем активные соединения (вкладки) — offline только при закрытии последней.
        # TTL продлевается ping'ами, поэтому если процесс умрёт без finally,
        # счётчик сам истечёт и не оставит пользователя "офлайн навсегда".
        try:
            redis_conn = await get_redis()
            await redis_conn.incr(f"user_connections:{parsed_uid}")
            await redis_conn.expire(f"user_connections:{parsed_uid}", 120)
        except Exception:
            logger.exception("presence increment failed")

        was_offline = not user.is_online
        user.is_online = True
        await db.commit()
        if was_offline:
            await notify_presence(str(parsed_uid), True, db)

    loop = asyncio.get_running_loop()
    window_started = loop.time()
    frames_in_window = 0
    last_token_check = loop.time()

    try:
        while True:
            raw = await websocket.receive_text()

            if len(raw) > MAX_FRAME_BYTES:
                await websocket.send_json({"type": "error", "detail": "Слишком большое сообщение"})
                continue

            now = loop.time()
            if now - window_started > RATE_LIMIT_WINDOW_SECONDS:
                window_started = now
                frames_in_window = 0
            frames_in_window += 1
            if frames_in_window > RATE_LIMIT_MAX_FRAMES:
                if frames_in_window == RATE_LIMIT_MAX_FRAMES + 1:
                    await websocket.send_json({"type": "error", "detail": "Слишком много запросов"})
                continue

            # Пользователь вышел из аккаунта — закрываем и уже открытые сокеты
            if now - last_token_check > TOKEN_RECHECK_SECONDS:
                last_token_check = now
                if not await is_token_current(payload):
                    await websocket.close(code=4001, reason="Session revoked")
                    break

            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "detail": "Неверный JSON"})
                continue
            if not isinstance(data, dict):
                await websocket.send_json({"type": "error", "detail": "Неверный формат"})
                continue

            msg_type = data.get("type")

            if msg_type == "ping":
                await websocket.send_json({"type": "pong"})
                # Продлеваем TTL presence-счётчика вместе с keepalive-ping'ом
                try:
                    ping_redis = await get_redis()
                    await ping_redis.expire(f"user_connections:{parsed_uid}", 120)
                except Exception:
                    logger.exception("presence expire failed")
                continue

            async with AsyncSessionLocal() as db:
                result = await db.execute(select(User).where(User.id == parsed_uid))
                user = result.scalar_one_or_none()
                if not user:
                    await websocket.close(code=4004, reason="User not found")
                    break

                # Ошибка в одном обработчике не должна рвать всё соединение
                try:
                    err = None
                    if msg_type == "send_message":
                        err = await handle_send_message(data, user, db)
                    elif msg_type == "typing_start":
                        await handle_typing(data, user, "start", db)
                    elif msg_type == "typing_stop":
                        await handle_typing(data, user, "stop", db)
                    elif msg_type == "read":
                        await handle_read(data, user, db)
                    elif msg_type == "reaction":
                        err = await handle_reaction(data, user, db)
                    elif msg_type == "pin_message":
                        err = await handle_pin_message(data, user, db)
                    elif msg_type in ("call_offer", "call_answer", "ice_candidate", "call_end", "media_state"):
                        err = await handle_call_signal(data, user, msg_type, db)
                    if err:
                        await websocket.send_json(err)
                except WebSocketDisconnect:
                    raise
                except Exception as exc:
                    logger.exception("ws handler %s failed", msg_type)
                    await db.rollback()
                    await websocket.send_json({"type": "error", "detail": _error_detail(exc)})

    except (WebSocketDisconnect, RuntimeError):
        # RuntimeError: отправка в уже закрытый сокет
        pass
    finally:
        listener_task.cancel()

        # Уменьшаем счётчик соединений (вкладок) и переходим в offline
        # только когда закрылось последнее соединение пользователя.
        remaining = None
        try:
            redis = await get_redis()
            remaining = await redis.decr(f"user_connections:{parsed_uid}")
            if remaining <= 0:
                await redis.delete(f"user_connections:{parsed_uid}")
        except Exception:
            logger.exception("presence decrement failed")

        if remaining is None or remaining <= 0:
            now_ts = _utcnow()
            async with AsyncSessionLocal() as db:
                result = await db.execute(select(User).where(User.id == parsed_uid))
                user = result.scalar_one_or_none()
                if user:
                    user.is_online = False
                    user.last_seen = now_ts
                    await db.commit()

                await notify_presence(str(parsed_uid), False, db, last_seen=now_ts)
