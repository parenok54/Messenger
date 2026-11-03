from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.auth import (
    SendCodeRequest,
    VerifyCodeRequest,
    TokenResponse,
    RefreshRequest,
    LoginPasswordRequest,
    RegisterPasswordRequest,
    DemoLoginRequest,
    WsTicketResponse,
)
from app.services import auth_service
from app.services.deps import get_current_user
from app.core.database import get_db
from app.core.rate_limit import client_ip
from app.models.user import User

router = APIRouter(prefix="/auth", tags=["Авторизация"])


@router.post("/send-code")
async def send_code(request: SendCodeRequest, http_request: Request, db: AsyncSession = Depends(get_db)):
    """Отправить проверочный код (на почту, либо по SMS для привязки почты к старому аккаунту)."""
    return await auth_service.send_code(request, db, client_ip(http_request))


@router.post("/verify", response_model=TokenResponse)
async def verify_code(request: VerifyCodeRequest, http_request: Request, db: AsyncSession = Depends(get_db)):
    """Проверить код и получить токены доступа."""
    return await auth_service.verify_code(request, db, client_ip(http_request))


@router.post("/login-password", response_model=TokenResponse)
async def login_password(request: LoginPasswordRequest, http_request: Request, db: AsyncSession = Depends(get_db)):
    """Вход по имени пользователя / телефону / email и паролю."""
    return await auth_service.login_with_password(request, db, client_ip(http_request))


@router.post("/register-password", response_model=TokenResponse)
async def register_password(request: RegisterPasswordRequest, http_request: Request, db: AsyncSession = Depends(get_db)):
    """Регистрация нового пользователя с логином и паролем."""
    return await auth_service.register_with_password(request, db, client_ip(http_request))


@router.post("/demo-login", response_model=TokenResponse)
async def demo_login(request: DemoLoginRequest, http_request: Request, db: AsyncSession = Depends(get_db)):
    """Быстрый вход под тестовым аккаунтом (alex, anna, guest)."""
    return await auth_service.demo_login(request.user_type, db, client_ip(http_request))


@router.post("/refresh", response_model=TokenResponse)
async def refresh(request: RefreshRequest, http_request: Request):
    """Обновить access token по refresh token."""
    return await auth_service.refresh_tokens(request.refresh_token, client_ip(http_request))


@router.post("/logout")
async def logout(current_user: User = Depends(get_current_user)):
    """Отозвать все токены пользователя и завершить сессию."""
    await auth_service.logout_user(str(current_user.id))
    return {"detail": "Сессия успешно завершена"}


@router.post("/ws-ticket", response_model=WsTicketResponse)
async def ws_ticket(current_user: User = Depends(get_current_user)):
    """Одноразовый билет (60 с) для подключения к WebSocket: /ws?ticket=..."""
    return await auth_service.issue_ws_ticket(str(current_user.id))
