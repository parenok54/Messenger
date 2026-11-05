"""
Простой rate limiter на Redis (фиксированное окно).

Используется для защиты от перебора паролей / OTP-кодов и от спама
письмами с кодами. Ключи живут в Redis, поэтому лимиты общие для всех
воркеров.
"""
import logging

from fastapi import HTTPException, Request

from app.core.redis import get_redis

logger = logging.getLogger(__name__)


def client_ip(request: Request | None) -> str:
    if request is None or request.client is None:
        return "unknown"
    return request.client.host or "unknown"


async def hit(key: str, limit: int, window_seconds: int) -> int:
    """
    Учесть одно обращение по ключу. Если лимит превышен — 429.
    Возвращает текущее число обращений в окне.
    """
    redis = await get_redis()
    if redis is None:
        # Без Redis приложение всё равно не работает (OTP, токены),
        # но лимитер не должен ронять запрос с непонятной ошибкой.
        logger.warning("rate limiter: redis is not initialised")
        return 0

    full_key = f"rl:{key}"
    count = await redis.incr(full_key)
    if count == 1:
        await redis.expire(full_key, window_seconds)
    if count > limit:
        ttl = await redis.ttl(full_key)
        retry_after = ttl if ttl and ttl > 0 else window_seconds
        raise HTTPException(
            status_code=429,
            detail="Слишком много запросов. Попробуйте позже.",
            headers={"Retry-After": str(retry_after)},
        )
    return count
