from pydantic import BaseModel, Field
from typing import Literal, Optional


class SendCodeRequest(BaseModel):
    identifier: Optional[str] = Field(None, max_length=128)  # Номер телефона или Email
    phone: Optional[str] = Field(None, max_length=32)        # Для обратной совместимости
    email: Optional[str] = Field(None, max_length=128)
    purpose: Literal["login", "register"] = "login"
    reg_phone: Optional[str] = Field(None, max_length=32)    # Обязательный телефон при регистрации по email
    display_name: Optional[str] = Field(None, max_length=64)
    link_email: Optional[str] = Field(None, max_length=128)  # Почта для привязки к аккаунту без email


class VerifyCodeRequest(BaseModel):
    identifier: Optional[str] = Field(None, max_length=128)
    phone: Optional[str] = Field(None, max_length=32)
    email: Optional[str] = Field(None, max_length=128)
    code: str = Field(..., max_length=16)
    display_name: Optional[str] = Field(None, max_length=64)  # При регистрации
    username: Optional[str] = Field(None, max_length=33)      # При регистрации
    # Устаревшие поля: сервер их игнорирует и берёт данные, сохранённые
    # на шаге send-code (иначе можно было подменить телефон/почту после проверки).
    reg_phone: Optional[str] = Field(None, max_length=32)
    link_email: Optional[str] = Field(None, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., max_length=2048)


class LoginPasswordRequest(BaseModel):
    login: str = Field(..., min_length=1, max_length=128, description="Телефон, имя пользователя или email")
    password: str = Field(..., min_length=1, max_length=128, description="Пароль пользователя")


class RegisterPasswordRequest(BaseModel):
    # Детальная проверка (формат username, длина пароля) — в сервисе,
    # чтобы фронтенд получал понятное сообщение об ошибке.
    username: str = Field(..., min_length=1, max_length=33)
    display_name: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)
    phone: Optional[str] = Field(None, max_length=32)
    email: Optional[str] = Field(None, max_length=128)


class DemoLoginRequest(BaseModel):
    user_type: str = Field(..., max_length=32, description="Идентификатор демо-пользователя: alex, anna, guest")


class WsTicketResponse(BaseModel):
    ticket: str
    expires_in: int
