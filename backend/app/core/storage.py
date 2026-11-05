import os
import re
import unicodedata
import uuid

import aiofiles
from fastapi import HTTPException, UploadFile

from app.core.config import settings, SAFE_FILE_EXTENSIONS

# Расширение определяется по MIME-типу, а не по имени файла,
# чтобы загрузчик не мог прислать например "evil.php".

_EXTENSION_BY_TYPE = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/heic": "heic",
    "image/bmp": "bmp",
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/quicktime": "mov",
    "video/x-msvideo": "avi",
    "video/x-matroska": "mkv",
    "audio/mpeg": "mp3",
    "audio/ogg": "ogg",
    "audio/webm": "webm",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "aac",
    "audio/wav": "wav",
    "audio/flac": "flac",
    "application/pdf": "pdf",
    "text/plain": "txt",
    "text/csv": "csv",
    "application/json": "json",
    "application/zip": "zip",
    "application/x-zip-compressed": "zip",
    "application/x-rar-compressed": "rar",
    "application/vnd.rar": "rar",
    "application/x-7z-compressed": "7z",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
}


def _extension_for(content_type: str | None, filename: str | None = None) -> str:
    if content_type:
        clean_ct = content_type.split(";")[0].strip().lower()
        if clean_ct in _EXTENSION_BY_TYPE:
            return _EXTENSION_BY_TYPE[clean_ct]

    # Расширение из имени файла допускается только из белого списка:
    # иначе "x.xhtml" / "x.xml" / "x.svgz" отдавались бы браузеру как
    # исполняемые документы (stored XSS).
    if filename and "." in filename:
        ext = filename.rsplit(".", 1)[-1].lower().strip()
        if ext in SAFE_FILE_EXTENSIONS:
            return ext

    return "bin"


_CHUNK_SIZE = 1024 * 1024


async def read_upload_limited(file: UploadFile, max_size: int) -> bytes:
    """
    Прочитать загруженный файл частями, не больше max_size байт.
    Не загружает в память гигабайтный файл целиком перед проверкой размера.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_size:
            raise HTTPException(
                status_code=413,
                detail=f"Файл слишком большой (макс. {max_size // (1024 * 1024)} МБ)",
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(status_code=400, detail="Пустой файл")
    return data


_MAX_FILENAME_LENGTH = 255


def sanitize_filename(filename: str | None) -> str:
    """
    Отображаемое имя файла: без путей и управляющих символов, разумной длины.
    На диск файл всё равно сохраняется под UUID-именем.
    """
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C").strip()
    if not name or name in {".", ".."}:
        name = "file"
    if len(name) > _MAX_FILENAME_LENGTH:
        if "." in name:
            stem, ext = name.rsplit(".", 1)
            ext = ext[:16]
            name = f"{stem[: _MAX_FILENAME_LENGTH - len(ext) - 1]}.{ext}"
        else:
            name = name[:_MAX_FILENAME_LENGTH]
    return name


# Сигнатуры растровых форматов, допустимых для аватаров.
_IMAGE_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/bmp": (b"BM",),
}

AVATAR_CONTENT_TYPES = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp", "image/bmp", "image/heic"})


def detect_image_type(data: bytes) -> str | None:
    """Определить формат изображения по содержимому (а не по заявленному MIME)."""
    for mime, sigs in _IMAGE_SIGNATURES.items():
        if any(data.startswith(sig) for sig in sigs):
            return mime
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"heim", b"heis"):
        return "image/heic"
    return None


async def upload_file(file_bytes: bytes, filename: str, content_type: str) -> str:
    """Сохранить файл локально и вернуть публичный URL."""
    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    ext = _extension_for(content_type, filename)
    key = f"{uuid.uuid4()}.{ext}"
    file_path = os.path.join(settings.UPLOAD_DIR, key)

    async with aiofiles.open(file_path, "wb") as f:
        await f.write(file_bytes)

    return f"{settings.SERVER_HOST.rstrip('/')}/uploads/{key}"


async def delete_file(url: str):
    """Удалить локальный файл по URL."""
    prefix = "/uploads/"
    if prefix not in url:
        return

    filename = url.split(prefix)[-1]
    # Защита от path traversal: берём только basename
    filename = os.path.basename(filename)
    if not filename:
        return

    file_path = os.path.join(settings.UPLOAD_DIR, filename)
    # Убеждаемся, что путь остаётся внутри UPLOAD_DIR
    upload_root = os.path.abspath(settings.UPLOAD_DIR)
    target = os.path.abspath(file_path)
    if os.path.commonpath([upload_root, target]) != upload_root:
        return

    if os.path.exists(target):
        os.remove(target)
