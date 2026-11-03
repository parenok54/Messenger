import uuid
from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_, or_, desc, delete as sa_delete
from sqlalchemy.orm import selectinload
from fastapi import HTTPException

from app.models.chat import Chat, ChatMember, ChatRole, ChatType, MemberRole
from app.models.message import Message
from app.models.user import User
from app.schemas.chat import ChatCreate, ChatRoleCreate, ChatRoleUpdate, ChatUpdate, MemberRoleUpdate
from app.core.storage import delete_file
from app.services.events import broadcast_to_chat, publish_to_users


def has_permission(member: ChatMember, perm_name: str) -> bool:
    """Проверяет наличие прав у участника (владелец, прямое право или через роль)."""
    if member.role == MemberRole.owner:
        return True
    # Прямой флаг на участнике
    if getattr(member, perm_name, False):
        return True
    # Флаг из кастомной роли
    if member.custom_role and getattr(member.custom_role, perm_name, False):
        return True
    # Дефолтные права для администратора (за исключением управления ролями!)
    if member.role == MemberRole.admin:
        if perm_name == "can_manage_roles":
            return False  # Обычный администратор НЕ может управлять ролями без специального разрешения!
        if perm_name in ("can_manage_members", "can_delete_messages", "can_pin_messages", "can_post_messages"):
            return True
    return False


def can_post_messages(member: ChatMember, chat: Chat) -> bool:
    """Может ли участник писать в чат."""
    if member.role == MemberRole.owner:
        return True
    if chat.type == ChatType.channel:
        # В канале публикуют только администраторы
        return member.role == MemberRole.admin
    # В личных и групповых чатах можно ограничить отправку («мут»)
    if member.can_post_messages is False:
        return False
    if member.custom_role is not None and member.custom_role.can_post_messages is False:
        return False
    return True


def can_pin_messages(member: ChatMember, chat: Chat) -> bool:
    if chat.type == ChatType.private:
        return True
    return has_permission(member, "can_pin_messages")


def can_delete_others_messages(member: ChatMember, chat: Chat) -> bool:
    if chat.type == ChatType.private:
        return False
    return has_permission(member, "can_delete_messages")


async def get_membership(
    chat_id: uuid.UUID, user_id: uuid.UUID, db: AsyncSession
) -> tuple[ChatMember, Chat] | None:
    """(участник, чат) с загруженной кастомной ролью, или None если не участник."""
    result = await db.execute(
        select(ChatMember, Chat)
        .join(Chat, Chat.id == ChatMember.chat_id)
        .where(ChatMember.chat_id == chat_id, ChatMember.user_id == user_id)
        .options(selectinload(ChatMember.custom_role))
    )
    row = result.first()
    return (row[0], row[1]) if row else None


def _grants_role_management(member: ChatMember) -> bool:
    """Участник обладает правом управления ролями (напрямую, через роль или как владелец)."""
    return has_permission(member, "can_manage_roles")


async def _load_chat_with_members(chat_id: uuid.UUID, db: AsyncSession) -> Chat:
    """Загружает чат с участниками и их профилями (избегает lazy-load)."""
    result = await db.execute(
        select(Chat)
        .where(Chat.id == chat_id)
        .options(
            selectinload(Chat.members).selectinload(ChatMember.user),
            selectinload(Chat.members).selectinload(ChatMember.custom_role),
            selectinload(Chat.roles),
            selectinload(Chat.pinned_message).selectinload(Message.sender),
            selectinload(Chat.pinned_message).selectinload(Message.reactions),
        )
    )
    return result.scalar_one()


async def create_chat(data: ChatCreate, current_user: User, db: AsyncSession) -> Chat:
    # Без дублей и без себя — иначе ошибка первичного ключа (500)
    member_ids: list[uuid.UUID] = []
    for member_id in data.member_ids:
        if member_id != current_user.id and member_id not in member_ids:
            member_ids.append(member_id)

    title = (data.title or "").strip() or None
    description = (data.description or "").strip() or None

    if data.type == ChatType.private:
        if len(data.member_ids) != 1:
            raise HTTPException(400, "Личный чат должен содержать ровно 1 собеседника")
        other_id = data.member_ids[0]
        if other_id == current_user.id:
            raise HTTPException(400, "Нельзя создать чат с самим собой")

        # Проверить, существует ли уже личный чат
        existing = await db.execute(
            select(Chat)
            .join(ChatMember, Chat.id == ChatMember.chat_id)
            .where(
                Chat.type == ChatType.private,
                ChatMember.user_id == current_user.id,
            )
            .where(
                Chat.id.in_(
                    select(ChatMember.chat_id).where(ChatMember.user_id == other_id)
                )
            )
            .limit(1)
        )
        existing_chat = existing.scalars().first()
        if existing_chat:
            return await _load_chat_with_members(existing_chat.id, db)
        title = None
        description = None
    elif not title:
        raise HTTPException(400, "Укажите название группы или канала")

    users_res = await db.execute(select(User.id).where(User.id.in_(member_ids)))
    found_ids = set(users_res.scalars().all())
    missing = [str(m) for m in member_ids if m not in found_ids]
    if missing:
        raise HTTPException(404, "Пользователь не найден")

    chat = Chat(type=data.type, title=title, description=description, created_by=current_user.id)
    db.add(chat)
    await db.flush()

    # Добавить создателя
    db.add(ChatMember(chat_id=chat.id, user_id=current_user.id, role=MemberRole.owner))

    # Добавить остальных участников
    for member_id in member_ids:
        db.add(ChatMember(chat_id=chat.id, user_id=member_id, role=MemberRole.member))

    await db.commit()

    # Сообщаем приглашённым, чтобы новый чат сразу появился у них в списке
    # (клиент по member_added перезагружает список чатов).
    for member_id in member_ids:
        await publish_to_users(
            [member_id],
            {
                "type": "member_added",
                "chat_id": str(chat.id),
                "user_id": str(member_id),
                "added_by": str(current_user.id),
            },
        )
    # Перезагрузить с явным selectinload чтобы не было MissingGreenlet при сериализации
    return await _load_chat_with_members(chat.id, db)


async def get_user_chats(user_id: uuid.UUID, db: AsyncSession) -> list[Chat]:
    result = await db.execute(
        select(Chat)
        .join(ChatMember, Chat.id == ChatMember.chat_id)
        .where(ChatMember.user_id == user_id)
        .options(
            selectinload(Chat.members).selectinload(ChatMember.user),
            selectinload(Chat.members).selectinload(ChatMember.custom_role),
            selectinload(Chat.roles),
            selectinload(Chat.pinned_message).selectinload(Message.sender),
            selectinload(Chat.pinned_message).selectinload(Message.reactions),
        )
        .order_by(desc(Chat.created_at))
    )
    chats = result.scalars().unique().all()
    if not chats:
        return []

    chat_ids = [chat.id for chat in chats]

    # Последнее сообщение каждого чата одним запросом (DISTINCT ON)
    last_messages_res = await db.execute(
        select(Message)
        .where(
            Message.chat_id.in_(chat_ids),
            Message.is_deleted == False,  # noqa: E712
        )
        .options(
            selectinload(Message.sender),
            selectinload(Message.reply_to).selectinload(Message.sender),
            selectinload(Message.reactions),
        )
        .distinct(Message.chat_id)
        .order_by(Message.chat_id, desc(Message.created_at))
    )
    last_messages = {msg.chat_id: msg for msg in last_messages_res.scalars().all()}

    # Счётчики непрочитанных одним запросом с учётом last_read_at участника
    unread_res = await db.execute(
        select(Message.chat_id, func.count(Message.id))
        .join(
            ChatMember,
            and_(
                ChatMember.chat_id == Message.chat_id,
                ChatMember.user_id == user_id,
            ),
        )
        .where(
            Message.is_deleted == False,  # noqa: E712
            Message.sender_id != user_id,
            or_(
                ChatMember.last_read_at.is_(None),
                Message.created_at > ChatMember.last_read_at,
            ),
        )
        .group_by(Message.chat_id)
    )
    unread_counts = {chat_id: count for chat_id, count in unread_res.all()}

    for chat in chats:
        chat.last_message = last_messages.get(chat.id)
        chat.unread_count = unread_counts.get(chat.id, 0)

    # Как в мессенджерах: сверху чаты с самой свежей активностью
    return sorted(
        chats,
        key=lambda c: c.last_message.created_at if c.last_message else c.created_at,
        reverse=True,
    )


async def get_chat(chat_id: uuid.UUID, user_id: uuid.UUID, db: AsyncSession) -> Chat:
    result = await db.execute(
        select(Chat)
        .where(Chat.id == chat_id)
        .options(
            selectinload(Chat.members).selectinload(ChatMember.user),
            selectinload(Chat.members).selectinload(ChatMember.custom_role),
            selectinload(Chat.roles),
            selectinload(Chat.pinned_message).selectinload(Message.sender),
            selectinload(Chat.pinned_message).selectinload(Message.reactions),
        )
    )
    chat = result.scalar_one_or_none()
    if not chat:
        raise HTTPException(404, "Чат не найден")

    # Проверить доступ
    member_ids = {m.user_id for m in chat.members}
    if user_id not in member_ids:
        raise HTTPException(403, "Нет доступа к этому чату")

    return chat


async def pin_message(
    chat_id: uuid.UUID,
    message_id: uuid.UUID | None,
    current_user: User,
    db: AsyncSession,
) -> Chat:
    chat = await get_chat(chat_id, current_user.id, db)
    current_member = next((m for m in chat.members if m.user_id == current_user.id), None)
    if not current_member or not can_pin_messages(current_member, chat):
        raise HTTPException(403, "У вас нет прав на закрепление сообщений")

    if message_id is not None:
        msg_res = await db.execute(
            select(Message)
            .where(
                Message.id == message_id,
                Message.chat_id == chat_id,
                Message.is_deleted == False,
            )
            .options(
                selectinload(Message.sender),
                selectinload(Message.reactions),
            )
        )
        msg = msg_res.scalar_one_or_none()
        if not msg:
            raise HTTPException(404, "Сообщение не найдено в этом чате")
        chat.pinned_message_id = message_id
    else:
        chat.pinned_message_id = None

    await db.commit()
    return await get_chat(chat_id, current_user.id, db)


async def _purge_chat(chat_id: uuid.UUID, db: AsyncSession) -> None:
    """Удалить чат со всеми сообщениями и файлами вложений."""
    files = await db.execute(
        select(Message.file_url).where(Message.chat_id == chat_id, Message.file_url.is_not(None))
    )
    file_urls = [u for u in files.scalars().all() if u]
    avatar_url = await db.scalar(select(Chat.avatar_url).where(Chat.id == chat_id))
    if avatar_url:
        file_urls.append(avatar_url)
    # Один SQL DELETE: участники, роли, сообщения и реакции удаляются каскадом
    # на уровне БД (ON DELETE CASCADE). ORM-удаление через db.delete(chat)
    # лениво грузило бы коллекции — в async-сессии это ошибка.
    await db.execute(sa_delete(Chat).where(Chat.id == chat_id))
    await db.commit()
    db.expunge_all()

    for url in file_urls:
        try:
            await delete_file(url)
        except OSError:
            pass


async def delete_chat(chat_id: uuid.UUID, current_user: User, db: AsyncSession) -> None:
    """Удалить группу / канал целиком (только владелец)."""
    chat = await get_chat(chat_id, current_user.id, db)
    if chat.type == ChatType.private:
        raise HTTPException(400, "Личный чат нельзя удалить для обоих участников")
    current_member = next((m for m in chat.members if m.user_id == current_user.id), None)
    if not current_member or current_member.role != MemberRole.owner:
        raise HTTPException(403, "Удалить чат может только владелец")

    member_ids = [m.user_id for m in chat.members]
    await _purge_chat(chat_id, db)
    await publish_to_users(member_ids, {"type": "chat_deleted", "chat_id": str(chat_id), "deleted_by": str(current_user.id)})


async def ensure_can_change_info(chat_id: uuid.UUID, current_user: User, db: AsyncSession) -> Chat:
    """Проверить право can_change_info в группе/канале и вернуть чат."""
    chat = await get_chat(chat_id, current_user.id, db)
    if chat.type == ChatType.private:
        raise HTTPException(400, "У личного чата нет названия, описания и аватара")
    current_member = next((m for m in chat.members if m.user_id == current_user.id), None)
    if not current_member or not has_permission(current_member, "can_change_info"):
        raise HTTPException(403, "У вас нет прав на изменение информации о чате")
    return chat


async def update_chat_info(
    chat_id: uuid.UUID, data: ChatUpdate, current_user: User, db: AsyncSession
) -> Chat:
    """Изменить название / описание группы или канала (право can_change_info)."""
    chat = await ensure_can_change_info(chat_id, current_user, db)

    fields = data.model_dump(exclude_unset=True)
    if "title" in fields:
        title = (fields["title"] or "").strip()
        if not title:
            raise HTTPException(400, "Название не может быть пустым")
        chat.title = title
    if "description" in fields:
        chat.description = (fields["description"] or "").strip() or None

    await db.commit()
    await _broadcast_chat_updated(chat_id, db)
    return await get_chat(chat_id, current_user.id, db)


async def set_chat_avatar(
    chat_id: uuid.UUID, avatar_url: str | None, current_user: User, db: AsyncSession
) -> tuple[Chat, str | None]:
    """Установить / убрать аватар чата. Возвращает (чат, старый URL для удаления)."""
    chat = await ensure_can_change_info(chat_id, current_user, db)
    old_url = chat.avatar_url
    chat.avatar_url = avatar_url
    await db.commit()
    await _broadcast_chat_updated(chat_id, db)
    return await get_chat(chat_id, current_user.id, db), old_url


async def _broadcast_chat_updated(chat_id: uuid.UUID, db: AsyncSession) -> None:
    chat = await db.get(Chat, chat_id)
    if not chat:
        return
    await broadcast_to_chat(
        str(chat_id),
        {
            "type": "chat_updated",
            "chat_id": str(chat_id),
            "title": chat.title,
            "description": chat.description,
            "avatar_url": chat.avatar_url,
        },
        db,
    )


async def add_member(chat_id: uuid.UUID, user_id: uuid.UUID, current_user: User, db: AsyncSession):
    chat = await get_chat(chat_id, current_user.id, db)
    if chat.type == ChatType.private:
        raise HTTPException(400, "Нельзя добавить участника в личный чат")

    # Проверить права текущего пользователя
    current_member = next((m for m in chat.members if m.user_id == current_user.id), None)
    if not current_member or not has_permission(current_member, "can_manage_members"):
        raise HTTPException(403, "У вас нет прав на добавление участников")

    result = await db.execute(select(User).where(User.id == user_id))
    if not result.scalar_one_or_none():
        raise HTTPException(404, "Пользователь не найден")

    # Уже участник? Идемпотентность вместо ошибки первичного ключа
    already_member = await db.execute(
        select(ChatMember).where(
            ChatMember.chat_id == chat_id, ChatMember.user_id == user_id
        )
    )
    if already_member.scalar_one_or_none():
        raise HTTPException(400, "Пользователь уже состоит в этом чате")

    db.add(ChatMember(chat_id=chat_id, user_id=user_id, role=MemberRole.member))
    await db.commit()

    # Оповещаем участников чата через WS

    await broadcast_to_chat(
        str(chat_id),
        {
            "type": "member_added",
            "chat_id": str(chat_id),
            "user_id": str(user_id),
            "added_by": str(current_user.id),
        },
        db,
    )


async def remove_member(
    chat_id: uuid.UUID,
    user_id: uuid.UUID,
    current_user: User,
    db: AsyncSession,
):
    chat = await get_chat(chat_id, current_user.id, db)
    if chat.type == ChatType.private:
        raise HTTPException(400, "Нельзя удалить участника из личного чата")

    target_member = next((m for m in chat.members if m.user_id == user_id), None)
    if not target_member:
        raise HTTPException(404, "Участник не найден в этом чате")

    current_member = next((m for m in chat.members if m.user_id == current_user.id), None)
    if not current_member:
        raise HTTPException(403, "Вы не являетесь участником чата")

    if current_user.id == user_id:
        if current_member.role == MemberRole.owner and len(chat.members) > 1:
            raise HTTPException(400, "Владелец не может покинуть чат, пока не передаст права")
    else:
        if not has_permission(current_member, "can_manage_members"):
            raise HTTPException(403, "У вас нет прав на удаление участников")
        if target_member.role == MemberRole.owner:
            raise HTTPException(403, "Нельзя удалить владельца чата")
        if current_member.role != MemberRole.owner:
            # Не-владелец не может удалить того, кто не ниже его по положению:
            # администраторов и участников с правом управления ролями.
            if target_member.role == MemberRole.admin and not _grants_role_management(current_member):
                raise HTTPException(403, "Нельзя удалить администратора без права управления ролями")
            if _grants_role_management(target_member):
                raise HTTPException(403, "Только владелец может удалить участника с правом управления ролями")

    await db.delete(target_member)
    await db.commit()

    # Последний участник ушёл — чат больше никому не доступен, удаляем его
    remaining = await db.scalar(select(func.count()).select_from(ChatMember).where(ChatMember.chat_id == chat_id))
    if not remaining:
        await _purge_chat(chat_id, db)
        return

    await broadcast_to_chat(
        str(chat_id),
        {
            "type": "member_removed",
            "chat_id": str(chat_id),
            "user_id": str(user_id),
            "removed_by": str(current_user.id),
        },
        db,
        # Удалённый уже не участник — уведомляем его отдельно, иначе его клиент
        # продолжит показывать чат и пытаться в него писать.
        extra_user_ids=[user_id],
    )


async def update_member_role(
    chat_id: uuid.UUID,
    user_id: uuid.UUID,
    role_update: MemberRoleUpdate,
    current_user: User,
    db: AsyncSession,
):
    chat = await get_chat(chat_id, current_user.id, db)
    if chat.type == ChatType.private:
        raise HTTPException(400, "В личном чате нет ролей")

    current_member = next((m for m in chat.members if m.user_id == current_user.id), None)
    if not current_member or not has_permission(current_member, "can_manage_roles"):
        raise HTTPException(403, "Только владелец или администраторы со специальными правами могут изменять роли и права")

    target_member = next((m for m in chat.members if m.user_id == user_id), None)
    if not target_member:
        raise HTTPException(404, "Участник не найден")

    if target_member.user_id == current_user.id:
        raise HTTPException(400, "Нельзя изменить собственную роль")

    if target_member.role == MemberRole.owner:
        raise HTTPException(403, "Нельзя изменить роль владельца чата")

    is_owner = current_member.role == MemberRole.owner
    zero_uuid = uuid.UUID(int=0)

    # Если текущий пользователь не владелец, он не может назначать владельца,
    # выдавать право управления ролями (ни напрямую, ни через кастомную роль)
    # и менять тех, у кого это право уже есть (равных или старших).
    if not is_owner:
        if role_update.role == MemberRole.owner:
            raise HTTPException(403, "Только владелец может передать права владельца")
        if role_update.can_manage_roles is not None:
            raise HTTPException(403, "Только владелец чата может управлять правом управления ролями")
        if _grants_role_management(target_member):
            raise HTTPException(403, "Только владелец может изменять участников с правом управления ролями")
        if role_update.custom_role_id is not None and role_update.custom_role_id != zero_uuid:
            new_role = next((r for r in chat.roles if r.id == role_update.custom_role_id), None)
            if new_role is not None and new_role.can_manage_roles:
                raise HTTPException(403, "Только владелец может назначать роль с правом управления ролями")

    if role_update.role is not None:
        if role_update.role == MemberRole.owner:
            # Передача владения: у чата остаётся ровно один владелец
            current_member.role = MemberRole.admin
        target_member.role = role_update.role

    # Привязка кастомной роли
    if role_update.custom_role_id is not None:
        if role_update.custom_role_id == zero_uuid:
            target_member.custom_role_id = None
        else:
            role_exists = any(r.id == role_update.custom_role_id for r in chat.roles)
            if not role_exists:
                raise HTTPException(404, "Кастомная роль не найдена в этом чате")
            target_member.custom_role_id = role_update.custom_role_id
    elif "custom_role_id" in role_update.model_fields_set and role_update.custom_role_id is None:
        target_member.custom_role_id = None

    if role_update.custom_title is not None:
        target_member.custom_title = role_update.custom_title.strip() or None

    # Точечные разрешения
    for field in ("can_manage_roles", "can_manage_members", "can_delete_messages", "can_pin_messages", "can_change_info", "can_post_messages"):
        val = getattr(role_update, field)
        if val is not None:
            setattr(target_member, field, val)

    await db.commit()

    await broadcast_to_chat(
        str(chat_id),
        {
            "type": "member_role_changed",
            "chat_id": str(chat_id),
            "user_id": str(user_id),
            "new_role": target_member.role.value,
        },
        db,
    )
    return await get_chat(chat_id, current_user.id, db)


async def list_chat_roles(chat_id: uuid.UUID, current_user: User, db: AsyncSession) -> list[ChatRole]:
    chat = await get_chat(chat_id, current_user.id, db)
    return chat.roles


async def create_chat_role(chat_id: uuid.UUID, data: ChatRoleCreate, current_user: User, db: AsyncSession) -> ChatRole:
    chat = await get_chat(chat_id, current_user.id, db)
    if chat.type == ChatType.private:
        raise HTTPException(400, "В личном чате нет кастомных ролей")

    current_member = next((m for m in chat.members if m.user_id == current_user.id), None)
    if not current_member or not has_permission(current_member, "can_manage_roles"):
        raise HTTPException(403, "У вас нет прав на создание кастомных ролей")

    if data.can_manage_roles and current_member.role != MemberRole.owner:
        raise HTTPException(403, "Только владелец может создавать роли с правом управления ролями")
    if not data.name.strip():
        raise HTTPException(400, "Укажите название роли")

    new_role = ChatRole(
        chat_id=chat_id,
        name=data.name.strip(),
        color=data.color or "#2AABEE",
        can_manage_roles=data.can_manage_roles,
        can_manage_members=data.can_manage_members,
        can_delete_messages=data.can_delete_messages,
        can_pin_messages=data.can_pin_messages,
        can_change_info=data.can_change_info,
        can_post_messages=data.can_post_messages,
        position=data.position or len(chat.roles),
    )
    db.add(new_role)
    await db.commit()
    await db.refresh(new_role)

    await broadcast_to_chat(
        str(chat_id),
        {"type": "chat_roles_updated", "chat_id": str(chat_id)},
        db,
    )
    return new_role


async def update_chat_role(
    chat_id: uuid.UUID, role_id: uuid.UUID, data: ChatRoleUpdate, current_user: User, db: AsyncSession
) -> ChatRole:
    chat = await get_chat(chat_id, current_user.id, db)
    current_member = next((m for m in chat.members if m.user_id == current_user.id), None)
    if not current_member or not has_permission(current_member, "can_manage_roles"):
        raise HTTPException(403, "У вас нет прав на редактирование ролей")

    role = next((r for r in chat.roles if r.id == role_id), None)
    if not role:
        raise HTTPException(404, "Роль не найдена")

    if current_member.role != MemberRole.owner:
        if data.can_manage_roles is not None and data.can_manage_roles != role.can_manage_roles:
            raise HTTPException(403, "Только владелец может изменять право управления ролями")
        if role.can_manage_roles:
            raise HTTPException(403, "Только владелец может изменять роль с правом управления ролями")

    for field, val in data.model_dump(exclude_unset=True).items():
        if val is not None:
            if field == "name":
                val = val.strip()
                if not val:
                    raise HTTPException(400, "Укажите название роли")
            setattr(role, field, val)

    await db.commit()
    await db.refresh(role)

    await broadcast_to_chat(
        str(chat_id),
        {"type": "chat_roles_updated", "chat_id": str(chat_id)},
        db,
    )
    return role


async def delete_chat_role(
    chat_id: uuid.UUID, role_id: uuid.UUID, current_user: User, db: AsyncSession
):
    chat = await get_chat(chat_id, current_user.id, db)
    current_member = next((m for m in chat.members if m.user_id == current_user.id), None)
    if not current_member or not has_permission(current_member, "can_manage_roles"):
        raise HTTPException(403, "У вас нет прав на удаление ролей")

    role = next((r for r in chat.roles if r.id == role_id), None)
    if not role:
        raise HTTPException(404, "Роль не найдена")
    if role.can_manage_roles and current_member.role != MemberRole.owner:
        raise HTTPException(403, "Только владелец может удалить роль с правом управления ролями")

    await db.delete(role)
    await db.commit()

    await broadcast_to_chat(
        str(chat_id),
        {"type": "chat_roles_updated", "chat_id": str(chat_id)},
        db,
    )


async def mark_chat_read(
    chat_id: uuid.UUID, user_id: uuid.UUID, db: AsyncSession, message_id: uuid.UUID | None = None
) -> datetime:
    """Отметить чат прочитанным и разослать read_receipt участникам."""
    result = await db.execute(
        select(ChatMember).where(
            ChatMember.chat_id == chat_id, ChatMember.user_id == user_id
        )
    )
    member = result.scalar_one_or_none()
    if not member:
        raise HTTPException(403, "Нет доступа к чату")

    if message_id:
        # Сообщение должно принадлежать этому чату (иначе FK-ошибка / подмена)
        msg_res = await db.execute(
            select(Message.id).where(Message.id == message_id, Message.chat_id == chat_id)
        )
        if not msg_res.scalar_one_or_none():
            raise HTTPException(404, "Сообщение не найдено в этом чате")

    now = datetime.now(timezone.utc)
    member.last_read_at = now
    if message_id:
        member.last_read_message_id = message_id
    await db.commit()

    await broadcast_to_chat(
        str(chat_id),
        {
            "type": "read_receipt",
            "chat_id": str(chat_id),
            "user_id": str(user_id),
            "message_id": str(message_id) if message_id else None,
            "read_at": now.isoformat(),
        },
        db,
    )
    return now
