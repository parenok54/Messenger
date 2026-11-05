"""
Версии сессий пользователя.

В каждый токен (access и refresh) записывается поле "ver" — текущая версия
сессий пользователя из Redis. При выходе (logout) версия увеличивается,
и все ранее выданные токены — включая ещё не истёкшие access-токены —
перестают приниматься. Без этого access-токен продолжал бы работать
до 30 дней после выхода.
"""
from app.core.redis import get_redis


def _key(user_id: str) -> str:
    return f"token_ver:{user_id}"


async def get_token_version(user_id: str) -> int:
    redis = await get_redis()
    raw = await redis.get(_key(user_id))
    try:
        return int(raw) if raw is not None else 0
    except (TypeError, ValueError):
        return 0


async def bump_token_version(user_id: str) -> int:
    redis = await get_redis()
    return int(await redis.incr(_key(user_id)))


async def is_token_current(payload: dict) -> bool:
    """Токен выдан для актуальной версии сессий пользователя."""
    user_id = payload.get("sub")
    if not user_id:
        return False
    try:
        token_ver = int(payload.get("ver", 0))
    except (TypeError, ValueError):
        return False
    return token_ver == await get_token_version(str(user_id))
