from pydantic import BaseModel, Field
from datetime import datetime
from typing import Optional
import uuid


class UserBase(BaseModel):
    username: Optional[str] = None
    display_name: str
    bio: Optional[str] = None


class UserCreate(BaseModel):
    phone: str
    display_name: str = ""


class UserUpdate(BaseModel):
    username: Optional[str] = Field(None, max_length=33)
    display_name: Optional[str] = Field(None, max_length=64)
    bio: Optional[str] = Field(None, max_length=255)
    # Смена почты — только через подтверждение кодом
    # (POST /users/me/email/send-code + /users/me/email/verify).
    # Здесь допускается лишь текущее значение (фронтенд отправляет его при сохранении профиля).
    email: Optional[str] = Field(None, max_length=128)


class EmailChangeRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=128)


class EmailVerifyRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=128)
    code: str = Field(..., max_length=16)


class UserOut(BaseModel):
    id: uuid.UUID
    phone: Optional[str] = None
    email: Optional[str] = None
    username: Optional[str]
    display_name: str
    bio: Optional[str]
    avatar_url: Optional[str]
    is_online: bool
    last_seen: datetime
    created_at: datetime

    model_config = {"from_attributes": True}


class UserPublic(BaseModel):
    """Публичный профиль пользователя (без телефона)."""
    id: uuid.UUID
    username: Optional[str]
    display_name: str
    bio: Optional[str]
    avatar_url: Optional[str]
    is_online: bool
    last_seen: datetime

    model_config = {"from_attributes": True}
