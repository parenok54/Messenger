"""
Рассылка событий реального времени.

Каждое событие публикуется в Redis-канал пользователя `user:{id}`; каждое
WebSocket-соединение слушает свой канал (см. app/ws/gateway.py). Поэтому
доставка работает между процессами и серверами без sticky sessions.

Модуль зависит только от core и моделей — сервисы и роутеры импортируют
его напрямую, без циклических импортов через gateway.
"""
import json
import logging
import uuid
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.models.chat import ChatMember

logger = logging.getLogger(__name__)


def user_channel(user_id: str | uuid.UUID) -> str:
    return f"user:{user_id}"


async def publish_to_user(user_id: str | uuid.UUID, payload: dict) -> None:
    """Опубликовать событие в Redis-канал пользователя (работает между процессами)."""
    try:
        redis = await get_redis()
        await redis.publish(user_channel(user_id), json.dumps(payload))
    except Exception:
        # Без Redis события не доставляются, но запрос не должен падать
        logger.exception("publish_to_user failed")


async def publish_to_users(user_ids: Iterable[str | uuid.UUID], payload: dict) -> None:
    for uid in dict.fromkeys(str(u) for u in user_ids):
        await publish_to_user(uid, payload)


async def broadcast_to_chat(
    chat_id: str | uuid.UUID,
    payload: dict,
    db: AsyncSession,
    extra_user_ids: Iterable[str | uuid.UUID] = (),
) -> None:
    """
    Отправить событие всем участникам чата.
    extra_user_ids — тем, кто уже не участник (например, только что удалённым).
    """
    try:
        chat_uuid = uuid.UUID(str(chat_id))
    except (ValueError, TypeError):
        return

    result = await db.execute(select(ChatMember.user_id).where(ChatMember.chat_id == chat_uuid))
    member_ids = [str(r) for r in result.scalars().all()]
    await publish_to_users([*member_ids, *(str(u) for u in extra_user_ids)], payload)
