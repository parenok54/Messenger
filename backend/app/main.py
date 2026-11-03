import os
import asyncio
from fastapi import FastAPI, WebSocket, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager

from app.core.config import settings
from app.core.database import create_tables, AsyncSessionLocal
from app.models.user import User
from sqlalchemy import update
from app.core.redis import init_redis, close_redis
from app.api import auth, users, chats, messages
from app.ws.gateway import websocket_endpoint


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Запуск
    await init_redis()
    await create_tables()
    # Сбросить зависшие онлайн-статусы после возможного рестарта сервера
    async with AsyncSessionLocal() as db:
        await db.execute(update(User).values(is_online=False))
        await db.commit()

    # Telegram бот временно отключен по запросу
    yield
    # Завершение
    await close_redis()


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
import mimetypes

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
    return {"status": "ok", "version": "1.0.0"}
