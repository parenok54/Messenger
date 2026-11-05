from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List

# .env лежит в backend/, поэтому путь привязываем к расположению этого файла,
# а не к текущей рабочей директории — иначе настройки не находятся,
# если приложение запущено из другого каталога.
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    # Приложение
    APP_NAME: str = "Messenger"
    SECRET_KEY: str = "change-me"
    # Короткоживущий access-токен: фронтенд сам обновляет его по refresh-токену
    # (REST — через интерцептор, WebSocket — переподключением по новому билету)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    REFRESH_TOKEN_EXPIRE_DAYS: int = 90
    # По умолчанию — продакшен-режим. Для локальной разработки DEBUG=True
    # задаётся явно в backend/.env или в .env для docker-compose.
    DEBUG: bool = False

    # База данных
    DATABASE_URL: str = "postgresql+asyncpg://postgres:password@localhost:5432/messenger"

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # Telegram Bot (Бесплатная доставка кодов в Telegram)
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_BOT_USERNAME: str = ""

    # SMS.RU (Рекомендуемый SMS-шлюз для РФ и СНГ)
    SMSRU_API_KEY: str = ""

    # Twilio (SMS-коды подтверждения)
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_PHONE_NUMBER: str = ""

    # SMTP (Email-коды подтверждения)
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = ""
    SMTP_USE_TLS: bool = True

    # Загрузки файлов
    UPLOAD_DIR: str = "uploads"
    SERVER_HOST: str = "http://localhost:8000"
    MAX_AVATAR_SIZE: int = 5 * 1024 * 1024      # 5 МБ
    MAX_MESSAGE_FILE_SIZE: int = 25 * 1024 * 1024  # 25 МБ
    ALLOWED_MESSAGE_CONTENT_TYPES: str = (
        "image/,video/,audio/,application/pdf,text/,"
        "application/zip,application/x-zip-compressed,application/x-rar-compressed,"
        "application/vnd.rar,application/x-7z-compressed,application/x-tar,application/gzip,"
        "application/msword,application/vnd.openxmlformats-officedocument.,"
        "application/vnd.ms-excel,application/vnd.ms-powerpoint,application/rtf,application/json"
    )
    # Типы, которые формально матчатся белым списком, но опасны:
    # SVG/HTML/JS может содержать <script> → XSS при открытии в браузере.
    BLOCKED_MESSAGE_CONTENT_TYPES: str = (
        "image/svg+xml,image/svg,text/html,application/xhtml+xml,text/xml,application/xml,"
        "text/xsl,application/javascript,text/javascript,application/x-javascript,text/ecmascript"
    )
    BLOCKED_EXTENSIONS: str = (
        "exe,bat,cmd,sh,php,py,js,mjs,html,htm,xhtml,shtml,xht,xml,xsl,svg,svgz,"
        "vbs,msi,com,scr,pif,jar,hta,ps1,lnk"
    )

    # CORS
    ALLOWED_ORIGINS: str = "http://localhost:3000,http://localhost:8081"

    @property
    def allowed_origins_list(self) -> List[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",")]

    @property
    def allowed_message_content_prefixes(self) -> List[str]:
        return [p.strip() for p in self.ALLOWED_MESSAGE_CONTENT_TYPES.split(",") if p.strip()]

    @property
    def blocked_message_content_types(self) -> List[str]:
        return [p.strip().lower() for p in self.BLOCKED_MESSAGE_CONTENT_TYPES.split(",") if p.strip()]

    def is_allowed_message_content_type(self, content_type: str | None, filename: str | None = None) -> bool:
        """
        Проверить MIME-тип вложения.
        1. Отбрасываются параметры вида "; charset=utf-8".
        2. Сначала проверяется блок-лист (svg, html, js и т.п.) — он приоритетнее белого списка.
        3. Если передан filename — проверяется расширение на запрещённые исполняемые файлы.
        4. Если octet-stream — разрешается только при наличии безопасного расширения у filename.
        5. Затем сопоставление с разрешёнными префиксами.
        """
        if not content_type:
            return False

        normalized = content_type.split(";", 1)[0].strip().lower()
        if normalized in self.blocked_message_content_types:
            return False

        if filename and "." in filename:
            ext = filename.rsplit(".", 1)[-1].lower().strip()
            blocked_exts = {e.strip().lower() for e in self.BLOCKED_EXTENSIONS.split(",") if e.strip()}
            if ext in blocked_exts:
                return False

        if normalized == "application/octet-stream":
            if not filename or "." not in filename:
                return False
            ext = filename.rsplit(".", 1)[-1].lower().strip()
            return ext in SAFE_FILE_EXTENSIONS

        return any(
            normalized.startswith(prefix.strip().lower())
            for prefix in self.allowed_message_content_prefixes
        )

    model_config = SettingsConfigDict(env_file=_ENV_FILE, extra="ignore")


# Расширения, которые безопасно отдавать браузеру: ни одно из них не
# интерпретируется как HTML/SVG/XML со скриптами. Только они могут попасть
# в имя сохранённого файла — всё остальное сохраняется как .bin.
SAFE_FILE_EXTENSIONS = frozenset({
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "rtf", "txt", "csv", "json",
    "zip", "rar", "7z", "tar", "gz",
    "mp3", "ogg", "oga", "opus", "wav", "m4a", "aac", "flac", "weba",
    "mp4", "webm", "mov", "avi", "mkv",
    "jpg", "jpeg", "png", "gif", "webp", "heic", "bmp",
})


settings = Settings()

# Небезопасные значения SECRET_KEY, при которых подпись JWT скомпрометирована.
UNSAFE_SECRET_KEYS = {"change-me", "your-super-secret-key-change-me-in-production", ""}


MIN_SECRET_KEY_LENGTH = 32


def ensure_secret_key_is_safe(secret_key: str, debug: bool) -> None:
    """
    В продакшене (DEBUG=False) SECRET_KEY не должен быть значением по умолчанию
    и не должен быть коротким — иначе любой сможет подписать свой JWT
    (или подобрать ключ) и войти под чужим id.
    """
    if debug:
        if secret_key in UNSAFE_SECRET_KEYS:
            import warnings

            warnings.warn(
                "SECRET_KEY имеет небезопасное значение по умолчанию. "
                "Это допустимо только для локальной разработки (DEBUG=True).",
                stacklevel=2,
            )
        return

    if secret_key in UNSAFE_SECRET_KEYS or len(secret_key) < MIN_SECRET_KEY_LENGTH:
        raise RuntimeError(
            "SECRET_KEY не задан, слишком короткий (меньше 32 символов) или имеет "
            "небезопасное значение по умолчанию. "
            "Сгенерируй надёжный ключ: python -c \"import secrets; print(secrets.token_urlsafe(48))\" "
            "и укажи его в переменной окружения SECRET_KEY."
        )


ensure_secret_key_is_safe(settings.SECRET_KEY, settings.DEBUG)
