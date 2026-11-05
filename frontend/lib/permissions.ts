/**
 * Права участника чата — зеркало backend/app/services/chat_service.py.
 *
 * Интерфейс показывает только те действия, которые сервер разрешит.
 * Финальная проверка всегда на сервере: здесь только UX.
 */
import { Chat, ChatMember } from '@/types';

export type Permission =
  | 'can_manage_roles'
  | 'can_manage_members'
  | 'can_delete_messages'
  | 'can_pin_messages'
  | 'can_change_info'
  | 'can_post_messages';

const ADMIN_DEFAULTS: Permission[] = ['can_manage_members', 'can_delete_messages', 'can_pin_messages', 'can_post_messages'];

export function findMember(chat: Chat | undefined, userId: string | undefined): ChatMember | undefined {
  if (!chat || !userId) return undefined;
  return chat.members.find((m) => m.user.id === userId);
}

export function hasPermission(member: ChatMember | undefined, perm: Permission): boolean {
  if (!member) return false;
  if (member.role === 'owner') return true;
  if (member[perm]) return true;
  if (member.custom_role?.[perm]) return true;
  if (member.role === 'admin') {
    if (perm === 'can_manage_roles') return false;
    return ADMIN_DEFAULTS.includes(perm);
  }
  return false;
}

export function canPostMessages(member: ChatMember | undefined, chat: Chat | undefined): boolean {
  if (!member || !chat) return false;
  if (member.role === 'owner') return true;
  if (chat.type === 'channel') return member.role === 'admin';
  if (member.can_post_messages === false) return false;
  if (member.custom_role && member.custom_role.can_post_messages === false) return false;
  return true;
}

export function canPinMessages(member: ChatMember | undefined, chat: Chat | undefined): boolean {
  if (!member || !chat) return false;
  return chat.type === 'private' || hasPermission(member, 'can_pin_messages');
}

export function canDeleteOthersMessages(member: ChatMember | undefined, chat: Chat | undefined): boolean {
  if (!member || !chat || chat.type === 'private') return false;
  return hasPermission(member, 'can_delete_messages');
}

export function canChangeInfo(member: ChatMember | undefined, chat: Chat | undefined): boolean {
  if (!member || !chat || chat.type === 'private') return false;
  return hasPermission(member, 'can_change_info');
}
