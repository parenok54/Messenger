import logging
import mimetypes
import os
import uuid

from fastapi import FastAPI, WebSocket, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager

from app.core.config import settings
from app.core.database import AsyncSessionLocal, engine, run_migrations
from app.models.user import User
from fastapi.responses import JSONResponse
from sqlalchemy import text, update
from app.core.redis import init_redis, close_redis, get_redis
from app.api import auth, users, chats, messages
from app.ws.gateway import websocket_endpoint


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# Подробные логи — только для кода приложения, не для библиотек
logging.getLogger("app").setLevel(logging.DEBUG if settings.DEBUG else logging.INFO)
logger = logging.getLogger("app")


async def _reset_stale_presence() -> None:
    """
    Сбросить «зависшие» онлайн-статусы после рестарта.
    Сбрасываем только тех, у кого в Redis нет живых соединений: при нескольких
    воркерах старт одного из них не должен выкидывать в офлайн пользователей,
    подключённых к остальным.
    """
    redis = await get_redis()
    online_ids: list[uuid.UUID] = []
    async for key in redis.scan_iter(match="user_connections:*", count=500):
        try:
            if int(await redis.get(key) or 0) > 0:
                online_ids.append(uuid.UUID(key.split(":", 1)[1]))
        except (ValueError, TypeError):
            continue

    async with AsyncSessionLocal() as db:
        stmt = update(User).where(User.is_online.is_(True))
        if online_ids:
            stmt = stmt.where(User.id.not_in(online_ids))
        await db.execute(stmt.values(is_online=False))
        await db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Запуск
    await init_redis()
    await run_migrations()
    await _reset_stale_presence()
    logger.info("Messenger API запущен (DEBUG=%s)", settings.DEBUG)

    # Telegram-бот (поллинг) отключён: при нескольких воркерах getUpdates
    # конфликтует. Доставка кодов через бота (send_telegram_otp) работает,
    # если задан TELEGRAM_BOT_TOKEN и номер был привязан к боту ранее.
    yield
    # Завершение
    await close_redis()
    await engine.dispose()


app = FastAPI(
    title=settings.APP_NAME,
    description="Мессенджер API — похожий на Telegram",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Типы, которые браузер может безопасно показать inline (не исполняются).
_INLINE_UPLOAD_PREFIXES = ("image/", "video/", "audio/")
_INLINE_UPLOAD_TYPES = {"application/pdf"}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")

    if request.url.path.startswith("/uploads/"):
        # Пользовательский контент: никаких скриптов, даже если браузер
        # сочтёт файл документом. sandbox изолирует его от origin API.
        response.headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'; sandbox"
        response.headers["X-Frame-Options"] = "DENY"
        content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        if not (content_type.startswith(_INLINE_UPLOAD_PREFIXES) or content_type in _INLINE_UPLOAD_TYPES) \
                or content_type == "image/svg+xml":
            response.headers["Content-Disposition"] = "attachment"
    else:
        response.headers.setdefault("X-Frame-Options", "DENY")
    return response


# REST роутеры
app.include_router(auth.router, prefix="/api/v1")
app.include_router(users.router, prefix="/api/v1")
app.include_router(chats.router, prefix="/api/v1")
app.include_router(messages.router, prefix="/api/v1")

# Static files (uploads)
# Файлы раздаются без авторизации, но имена генерируются на сервере (UUID),
# поэтому угадать ссылку невозможно.

mimetypes.init()
mimetypes.add_type("audio/webm", ".webm")
mimetypes.add_type("audio/webm", ".weba")
mimetypes.add_type("audio/ogg", ".ogg")
mimetypes.add_type("audio/ogg", ".opus")
mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("audio/mpeg", ".mp3")
mimetypes.add_type("audio/wav", ".wav")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("image/webp", ".webp")

UPLOAD_DIR = settings.UPLOAD_DIR
os.makedirs(UPLOAD_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")


# WebSocket
@app.websocket("/ws")
async def ws_endpoint(
    websocket: WebSocket,
    token: str | None = Query(None),
    ticket: str | None = Query(None),
):
    await websocket_endpoint(websocket, token=token, ticket=ticket)


@app.get("/health")
async def health():
    """Liveness: процесс жив и отвечает."""
    return {"status": "ok", "version": "1.0.0"}


@app.get("/health/ready")
async def readiness():
    """Readiness: доступны PostgreSQL и Redis (для балансировщика / оркестратора)."""
    checks = {"database": "ok", "redis": "ok"}
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(text("SELECT 1"))
    except Exception:
        logger.exception("readiness: database unavailable")
        checks["database"] = "error"
    try:
        redis = await get_redis()
        await redis.ping()
    except Exception:
        logger.exception("readiness: redis unavailable")
        checks["redis"] = "error"

    ok = all(v == "ok" for v in checks.values())
    return JSONResponse(status_code=200 if ok else 503, content={"status": "ok" if ok else "degraded", **checks})
