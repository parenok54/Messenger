import uuid
from fastapi import APIRouter, Depends, UploadFile, File, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, func

from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import client_ip
from app.core.storage import (
    AVATAR_CONTENT_TYPES,
    delete_file,
    detect_image_type,
    read_upload_limited,
    upload_file,
)
from app.models.user import User
from app.schemas.user import EmailChangeRequest, EmailVerifyRequest, UserOut, UserPublic, UserUpdate
from app.services import auth_service
from app.services.deps import get_current_user


def _escape_like(value: str) -> str:
    """Экранировать % _ \\ чтобы пользователь не сломал LIKE-шаблон."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

router = APIRouter(prefix="/users", tags=["Пользователи"])


@router.get("/me", response_model=UserOut)
async def get_me(current_user: User = Depends(get_current_user)):
    """Получить свой профиль."""
    return current_user


@router.patch("/me", response_model=UserOut)
async def update_me(
    data: UserUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Обновить свой профиль. Почта меняется только через /users/me/email/*."""
    update_data = data.model_dump(exclude_unset=True)

    if "email" in update_data:
        email_value = (update_data.pop("email") or "").strip().lower()
        # Фронтенд присылает текущую почту при каждом сохранении — это не ошибка.
        if email_value and email_value != (current_user.email or ""):
            raise HTTPException(
                400,
                "Чтобы привязать или сменить почту, подтвердите её кодом: "
                "POST /users/me/email/send-code, затем /users/me/email/verify",
            )

    if "username" in update_data:
        raw_username = update_data["username"]
        if raw_username is None or not raw_username.strip():
            update_data["username"] = None
        elif current_user.username and raw_username.strip().lstrip("@").lower() == current_user.username.lower():
            # Не менялся — не валидируем заново (старые username могли создаваться по другим правилам)
            update_data.pop("username")
        else:
            username = auth_service.normalize_username(raw_username)
            existing = await db.execute(
                select(User.id).where(func.lower(User.username) == username, User.id != current_user.id)
            )
            if existing.scalar_one_or_none():
                raise HTTPException(400, "Такой username уже занят")
            update_data["username"] = username

    if "display_name" in update_data:
        display_name = (update_data["display_name"] or "").strip()
        if not display_name:
            raise HTTPException(400, "Имя не может быть пустым")
        update_data["display_name"] = display_name

    if "bio" in update_data and update_data["bio"] is not None:
        update_data["bio"] = update_data["bio"].strip() or None

    for field, value in update_data.items():
        setattr(current_user, field, value)

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(400, "Такой username уже занят")
    await db.refresh(current_user)
    return current_user


@router.post("/me/email/send-code")
async def send_email_change_code(
    data: EmailChangeRequest,
    http_request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Отправить код подтверждения на новую почту."""
    return await auth_service.send_email_change_code(current_user, data.email, db, client_ip(http_request))


@router.post("/me/email/verify", response_model=UserOut)
async def verify_email_change(
    data: EmailVerifyRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Подтвердить код и привязать новую почту."""
    return await auth_service.confirm_email_change(current_user, data.email, data.code, db)


@router.post("/me/avatar", response_model=UserOut)
async def upload_avatar(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Загрузить аватар (JPEG, PNG, GIF, WebP, BMP, HEIC)."""
    declared = (file.content_type or "").split(";", 1)[0].strip().lower()
    if declared not in AVATAR_CONTENT_TYPES:
        raise HTTPException(400, "Только изображения (JPEG, PNG, GIF, WebP)")
    data = await read_upload_limited(file, settings.MAX_AVATAR_SIZE)

    # Формат определяем по содержимому: заявленный клиентом MIME можно подделать
    real_type = detect_image_type(data)
    if not real_type:
        raise HTTPException(400, "Файл не является изображением")

    old_url = current_user.avatar_url
    url = await upload_file(data, "avatar", real_type)
    current_user.avatar_url = url
    await db.commit()
    await db.refresh(current_user)

    if old_url and old_url != url:
        try:
            await delete_file(old_url)
        except OSError:
            pass
    return current_user


@router.get("/search", response_model=list[UserPublic])
async def search_users(
    q: str = Query(..., max_length=64),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Поиск пользователей по username или имени."""
    q = q.strip()
    if len(q) < 2:
        raise HTTPException(400, "Минимум 2 символа")

    pattern = f"%{_escape_like(q)}%"
    result = await db.execute(
        select(User).where(
            or_(
                User.username.ilike(pattern, escape="\\"),
                User.display_name.ilike(pattern, escape="\\"),
            ),
            User.id != current_user.id,
        ).limit(20)
    )
    return result.scalars().all()


@router.get("/{user_id}", response_model=UserPublic)
async def get_user(
    user_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Получить публичный профиль пользователя."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(404, "Пользователь не найден")
    return user
