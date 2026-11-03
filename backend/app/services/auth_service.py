import asyncio
import hmac
import json
import logging
import re
import secrets
import smtplib
import string
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import httpx
import phonenumbers
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rate_limit
from app.core.config import settings
from app.core.redis import get_redis
from app.core.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    verify_password,
    verify_token,
)
from app.core.sessions import bump_token_version, get_token_version
from app.models.user import User
from app.schemas.auth import (
    LoginPasswordRequest,
    RegisterPasswordRequest,
    SendCodeRequest,
    TokenResponse,
    VerifyCodeRequest,
    WsTicketResponse,
)

logger = logging.getLogger(__name__)

OTP_TTL_SECONDS = 300  # 5 минут
OTP_MAX_ATTEMPTS = 5
OTP_ATTEMPTS_WINDOW = 600

# Лимиты на отправку кодов и вход (окно, сек → максимум запросов)
SEND_CODE_PER_TARGET = (5, 900)      # 5 писем на один адрес / номер за 15 минут
SEND_CODE_PER_IP = (30, 3600)
VERIFY_PER_IP = (60, 600)
LOGIN_PER_ACCOUNT = (10, 900)        # 10 попыток пароля на аккаунт за 15 минут
LOGIN_PER_IP = (50, 900)
REGISTER_PER_IP = (20, 3600)
DEMO_PER_IP = (60, 600)
REFRESH_PER_IP = (120, 600)

WS_TICKET_TTL_SECONDS = 60
MIN_PASSWORD_LENGTH = 8

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USERNAME_REGEX = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{2,31}$")

# Хеш-заглушка: проверяем пароль даже для несуществующего пользователя,
# чтобы по времени ответа нельзя было узнать, существует ли логин.
_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


# ─── Нормализация и валидация ────────────────────────────────────────────────

def _normalize_phone(phone: str) -> str:
    try:
        parsed = phonenumbers.parse(phone, None)
        if not phonenumbers.is_valid_number(parsed):
            raise ValueError
        return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except Exception:
        raise HTTPException(status_code=400, detail="Неверный формат номера телефона")


def _normalize_email(email: str) -> str:
    val = (email or "").strip().lower()
    if not EMAIL_REGEX.match(val):
        raise HTTPException(status_code=400, detail="Неверный формат адреса электронной почты")
    return val


def normalize_username(raw: str) -> str:
    """Проверить и нормализовать username (хранится в нижнем регистре)."""
    username = (raw or "").strip().lstrip("@")
    if not USERNAME_REGEX.match(username):
        raise HTTPException(
            status_code=400,
            detail="Имя пользователя: 3–32 символа, латиница, цифры и «_», начинается с буквы",
        )
    return username.lower()


def _resolve_identifier(raw: str | None) -> tuple[str, str]:
    """Определяет, является ли входной идентификатор email или номером телефона.
    Возвращает кортеж: (нормализованное_значение, 'email' | 'phone')
    """
    if not raw or not raw.strip():
        raise HTTPException(status_code=400, detail="Укажите номер телефона или адрес электронной почты")
    val = raw.strip()
    if "@" in val:
        return _normalize_email(val), "email"
    return _normalize_phone(val), "phone"


def _generate_otp() -> str:
    # secrets вместо random: код подвергается перебору, нужен CSPRNG
    return "".join(secrets.choice(string.digits) for _ in range(6))


def _log_code_for_dev(channel: str, target: str, code: str) -> None:
    # Код пишется в лог ТОЛЬКО в режиме разработки: в продакшене логи
    # читают многие, и код из лога позволил бы войти в чужой аккаунт.
    if settings.DEBUG:
        logger.warning("[DEV] Проверочный код для %s %s: %s", channel, target, code)


# ─── Доставка кодов ──────────────────────────────────────────────────────────

def sms_delivery_configured() -> bool:
    return bool(
        settings.TELEGRAM_BOT_TOKEN
        or settings.SMSRU_API_KEY
        or (settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN)
    )


async def _send_sms(phone: str, code: str) -> bool:
    """Отправить проверочный код: Telegram-бот -> SMS.RU -> Twilio. True, если доставлено."""
    # 1. Приоритет: Бесплатная доставка через официального Telegram-бота
    if settings.TELEGRAM_BOT_TOKEN:
        from app.services.tg_bot_service import send_telegram_otp
        if await send_telegram_otp(phone, code):
            return True

    # 2. SMS.RU
    if settings.SMSRU_API_KEY:
        try:
            clean_phone = re.sub(r"[^\d]", "", phone)
            params = {
                "api_id": settings.SMSRU_API_KEY,
                "to": clean_phone,
                "msg": f"Ваш проверочный код в Messenger: {code}",
                "json": 1,
            }
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.get("https://sms.ru/sms/send", params=params)
                data = res.json()
            if data.get("status") == "OK" and data.get("status_code") == 100:
                logger.info("SMS через SMS.RU отправлено")
                return True
            logger.error("SMS.RU вернул ошибку: status=%s code=%s", data.get("status"), data.get("status_code"))
        except Exception:
            logger.exception("Ошибка запроса к SMS.RU")

    # 3. Twilio (резерв)
    if settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN:
        try:
            from twilio.rest import Client

            def _send() -> None:
                Client(settings.TWILIO_ACCOUNT_SID, settings.TWILIO_AUTH_TOKEN).messages.create(
                    body=f"Ваш проверочный код в Messenger: {code}",
                    from_=settings.TWILIO_PHONE_NUMBER,
                    to=phone,
                )

            await asyncio.to_thread(_send)
            logger.info("SMS через Twilio отправлено")
            return True
        except Exception:
            logger.exception("Ошибка отправки SMS через Twilio")

    _log_code_for_dev("phone", phone, code)
    return False


def _send_email_smtp_sync(to_email: str, code: str) -> bool:
    if not settings.SMTP_USER or not settings.SMTP_PASSWORD:
        logger.warning("SMTP не настроен (SMTP_USER / SMTP_PASSWORD) — письмо с кодом не отправлено")
        _log_code_for_dev("email", to_email, code)
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"{code} — Ваш проверочный код Messenger"
    from_addr = settings.SMTP_FROM_EMAIL or settings.SMTP_USER
    msg["From"] = f"Messenger <{from_addr}>"
    msg["To"] = to_email

    text_content = f"Ваш проверочный код для входа в Messenger: {code}\nКод действителен 5 минут."
    html_content = f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #0e1621; color: #ffffff; padding: 40px 20px; border-radius: 16px; max-width: 480px; margin: 0 auto; text-align: center;">
      <h2 style="color: #2AABEE; margin-bottom: 6px; font-size: 26px;">Messenger</h2>
      <p style="color: #9eabb8; font-size: 14px; margin-top: 0;">Код подтверждения для авторизации</p>
      <div style="background-color: #17212b; border: 1px solid rgba(42, 171, 238, 0.4); border-radius: 12px; padding: 22px; margin: 24px 0;">
        <span style="font-size: 38px; font-weight: bold; letter-spacing: 10px; color: #2AABEE; font-family: monospace;">{code}</span>
      </div>
      <p style="color: #6c7883; font-size: 12px; margin-bottom: 0;">Никому не передавайте этот код. Срок действия: 5 минут.</p>
    </div>
    """
    msg.attach(MIMEText(text_content, "plain"))
    msg.attach(MIMEText(html_content, "html"))

    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=12) as server:
            if settings.SMTP_USE_TLS:
                server.starttls()
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(msg)
        logger.info("Письмо с кодом отправлено")
        return True
    except Exception:
        logger.exception("Ошибка отправки письма через SMTP (%s)", settings.SMTP_HOST)
        _log_code_for_dev("email", to_email, code)
        return False


async def _send_email(email: str, code: str) -> bool:
    """Отправить код на Email через SMTP."""
    return await asyncio.to_thread(_send_email_smtp_sync, email, code)


# ─── OTP: хранение и проверка ────────────────────────────────────────────────

async def _store_otp(key: str, code: str) -> None:
    redis = await get_redis()
    await redis.setex(f"otp:{key}", OTP_TTL_SECONDS, code)
    # Новый код — новый счётчик попыток
    await redis.delete(f"otp_attempts:{key}")


async def _check_otp(key: str, code: str) -> None:
    """
    Проверить код. Неверная попытка не сжигает код (можно исправить опечатку),
    но после OTP_MAX_ATTEMPTS ошибок код удаляется и нужен новый.
    Верный код одноразовый.
    """
    redis = await get_redis()
    attempts_key = f"otp_attempts:{key}"

    attempts = int(await redis.get(attempts_key) or 0)
    if attempts >= OTP_MAX_ATTEMPTS:
        await redis.delete(f"otp:{key}")
        raise HTTPException(status_code=429, detail="Слишком много попыток. Запросите новый код.")

    stored_code = await redis.get(f"otp:{key}")
    candidate = (code or "").strip()
    if not stored_code or not hmac.compare_digest(stored_code.encode(), candidate.encode()):
        attempts = await redis.incr(attempts_key)
        if attempts == 1:
            await redis.expire(attempts_key, OTP_ATTEMPTS_WINDOW)
        if attempts >= OTP_MAX_ATTEMPTS:
            await redis.delete(f"otp:{key}")
            raise HTTPException(status_code=429, detail="Слишком много попыток. Запросите новый код.")
        raise HTTPException(status_code=400, detail="Неверный или устаревший проверочный код")

    # GETDEL: если два запроса пришли одновременно, код примет только один
    if await redis.getdel(f"otp:{key}") is None:
        raise HTTPException(status_code=400, detail="Неверный или устаревший проверочный код")
    await redis.delete(attempts_key)


# ─── Токены ──────────────────────────────────────────────────────────────────

async def _issue_tokens_for_user(user_id: str) -> TokenResponse:
    ver = await get_token_version(str(user_id))
    access_token = create_access_token({"sub": str(user_id), "ver": ver})
    refresh_token = create_refresh_token({"sub": str(user_id), "ver": ver})

    redis = await get_redis()
    await redis.setex(
        f"refresh:{user_id}",
        settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        refresh_token,
    )
    return TokenResponse(access_token=access_token, refresh_token=refresh_token)


def _mask_email(email: str) -> str:
    if "@" not in email:
        return email
    user_part, domain = email.split("@", 1)
    if len(user_part) <= 2:
        masked_user = user_part[0] + "*"
    else:
        masked_user = user_part[0] + "***" + user_part[-1]
    return f"{masked_user}@{domain}"


def _mask_phone(phone: str) -> str:
    if len(phone) <= 5:
        return phone
    return phone[:3] + "*" * (len(phone) - 5) + phone[-2:]


async def _limit_send_code(target: str, ip: str) -> None:
    await rate_limit.hit(f"send_code:ip:{ip}", *SEND_CODE_PER_IP)
    await rate_limit.hit(f"send_code:target:{target}", *SEND_CODE_PER_TARGET)


# ─── Отправка кода ───────────────────────────────────────────────────────────

async def send_code(request: SendCodeRequest, db: AsyncSession, ip: str = "unknown"):
    purpose = request.purpose or "login"
    raw_val = request.identifier or request.email or request.phone
    identifier, channel = _resolve_identifier(raw_val)

    if purpose == "register":
        # ─── РЕГИСТРАЦИЯ: ТОЛЬКО ПОЧТА С ОБЯЗАТЕЛЬНЫМ ТЕЛЕФОНОМ ───
        if channel != "email":
            raise HTTPException(
                status_code=400,
                detail="Регистрация выполняется через Email с обязательным указанием номера телефона.",
            )

        if not request.reg_phone:
            raise HTTPException(
                status_code=400,
                detail="Укажите номер телефона. Номер телефона обязателен для регистрации.",
            )

        clean_reg_phone, reg_ch = _resolve_identifier(request.reg_phone)
        if reg_ch != "phone":
            raise HTTPException(
                status_code=400,
                detail="Укажите корректный номер телефона (например: +79991234567).",
            )

        email_res = await db.execute(select(User.id).where(User.email == identifier))
        if email_res.scalar_one_or_none():
            raise HTTPException(
                status_code=400,
                detail="Аккаунт с такой почтой уже существует. Пожалуйста, выполните вход.",
            )

        phone_res = await db.execute(select(User.id).where(User.phone == clean_reg_phone))
        if phone_res.scalar_one_or_none():
            raise HTTPException(
                status_code=400,
                detail="Аккаунт с таким номером телефона уже существует. Пожалуйста, выполните вход.",
            )

        await _limit_send_code(identifier, ip)

        code = _generate_otp()
        await _store_otp(identifier, code)

        # Данные регистрации фиксируются здесь, на шаге отправки кода,
        # и при верификации берутся только отсюда.
        display_name = (request.display_name or "").strip() or identifier.split("@")[0]
        reg_payload = {"phone": clean_reg_phone, "display_name": display_name[:64]}
        redis = await get_redis()
        await redis.setex(f"reg_data:{identifier}", OTP_TTL_SECONDS + 300, json.dumps(reg_payload))

        await _send_email(identifier, code)

        return {
            "detail": f"Код подтверждения отправлен на вашу почту {identifier}",
            "identifier": identifier,
            "channel": "email",
            "is_new": True,
            "display_name": request.display_name,
        }

    # ─── ВХОД: ПО ТЕЛЕФОНУ ИЛИ ПОЧТЕ ───
    if channel == "email":
        result = await db.execute(select(User).where(User.email == identifier))
        user = result.scalar_one_or_none()
        if not user:
            raise HTTPException(
                status_code=404,
                detail="Пользователь с такой почтой не найден. Пожалуйста, зарегистрируйтесь.",
            )
        await _limit_send_code(identifier, ip)
        code = _generate_otp()
        await _store_otp(identifier, code)
        await _send_email(identifier, code)
        return {
            "status": "code_sent",
            "detail": f"Код подтверждения отправлен на почту {_mask_email(identifier)}",
            "identifier": identifier,
            "channel": "email",
            "target_email": _mask_email(identifier),
            "full_email": None,
            "is_new": False,
            "display_name": user.display_name,
            "needs_email": False,
        }

    result = await db.execute(select(User).where(User.phone == identifier))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(
            status_code=404,
            detail="Пользователь с таким номером телефона не найден. Пожалуйста, зарегистрируйтесь.",
        )

    if user.email:
        # Код уходит на привязанную почту — владение почтой подтверждает вход
        await _limit_send_code(identifier, ip)
        code = _generate_otp()
        await _store_otp(identifier, code)
        await _send_email(user.email, code)
        masked = _mask_email(user.email)
        return {
            "status": "code_sent",
            "detail": f"Код подтверждения отправлен на привязанную почту {masked}",
            "identifier": identifier,
            "channel": "email",
            "target_email": masked,
            "full_email": None,
            "is_new": False,
            "display_name": user.display_name,
            "needs_email": False,
        }

    # ─── Старый аккаунт без почты: привязка почты ───
    # ВАЖНО: код нельзя отправлять на почту, которую указал сам запрашивающий, —
    # иначе любой, кто знает чужой номер, получил бы код и вошёл в чужой аккаунт.
    # Владение аккаунтом подтверждается кодом на сам номер телефона.
    provided_email = request.link_email or request.email
    if provided_email and "@" not in provided_email:
        provided_email = None
    if not provided_email:
        return {
            "status": "needs_email",
            "needs_email": True,
            "identifier": identifier,
            "detail": "Вы ранее регистрировались по номеру телефона. Укажите адрес электронной почты — "
                      "после подтверждения кодом из SMS она будет привязана к аккаунту.",
            "display_name": user.display_name,
        }

    link_email = _normalize_email(provided_email)
    dup_email_res = await db.execute(
        select(User.id).where(User.email == link_email, User.id != user.id)
    )
    if dup_email_res.scalar_one_or_none():
        raise HTTPException(
            status_code=400,
            detail="Этот адрес электронной почты уже используется другим аккаунтом. Пожалуйста, укажите другую почту.",
        )

    if not sms_delivery_configured() and not settings.DEBUG:
        raise HTTPException(
            status_code=503,
            detail="Подтверждение по SMS сейчас недоступно. Войдите по логину и паролю, "
                   "если он задан, или обратитесь в поддержку.",
        )

    await _limit_send_code(identifier, ip)
    code = _generate_otp()
    await _store_otp(identifier, code)
    redis = await get_redis()
    await redis.setex(f"pending_email:{identifier}", OTP_TTL_SECONDS + 300, link_email)
    await _send_sms(identifier, code)

    return {
        "status": "code_sent",
        "detail": f"Код подтверждения отправлен по SMS на номер {_mask_phone(identifier)}. "
                  f"После ввода кода почта {_mask_email(link_email)} будет привязана к аккаунту.",
        "identifier": identifier,
        "channel": "phone",
        "target_email": _mask_email(link_email),
        "full_email": None,
        "is_new": False,
        "display_name": user.display_name,
        "needs_email": False,
    }


# ─── Проверка кода ───────────────────────────────────────────────────────────

async def verify_code(request: VerifyCodeRequest, db: AsyncSession, ip: str = "unknown") -> TokenResponse:
    await rate_limit.hit(f"verify:ip:{ip}", *VERIFY_PER_IP)

    raw_val = request.identifier or request.email or request.phone
    identifier, channel = _resolve_identifier(raw_val)

    await _check_otp(identifier, request.code)

    redis = await get_redis()
    if channel == "email":
        result = await db.execute(select(User).where(User.email == identifier))
    else:
        result = await db.execute(select(User).where(User.phone == identifier))
    user = result.scalar_one_or_none()

    if user:
        # Привязка почты к старому аккаунту: только почта, сохранённая на шаге
        # send-code (код при этом подтвердил владение номером телефона).
        pending_email = await redis.getdel(f"pending_email:{identifier}")
        if pending_email and not user.email and channel == "phone":
            dup_check = await db.execute(
                select(User.id).where(User.email == pending_email, User.id != user.id)
            )
            if not dup_check.scalar_one_or_none():
                user.email = pending_email
                try:
                    await db.commit()
                except IntegrityError:
                    await db.rollback()
        return await _issue_tokens_for_user(str(user.id))

    # ─── Регистрация нового пользователя ───
    # Создать аккаунт можно только после send-code с purpose=register.
    reg_data_raw = await redis.getdel(f"reg_data:{identifier}")
    if channel != "email" or not reg_data_raw:
        raise HTTPException(status_code=400, detail="Сессия регистрации истекла. Запросите код заново.")
    reg_data = json.loads(reg_data_raw)

    phone_to_save = reg_data.get("phone")
    display_name = (request.display_name or "").strip() or reg_data.get("display_name") or identifier.split("@")[0]

    chosen_username = None
    if request.username and request.username.strip():
        chosen_username = normalize_username(request.username)
        u_res = await db.execute(select(User.id).where(func.lower(User.username) == chosen_username))
        if u_res.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Это имя пользователя уже занято")

    if phone_to_save:
        p_res = await db.execute(select(User.id).where(User.phone == phone_to_save))
        if p_res.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Аккаунт с таким номером телефона уже существует")

    user = User(
        phone=phone_to_save,
        email=identifier,
        username=chosen_username,
        display_name=display_name[:64],
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Аккаунт с такими данными уже существует")
    await db.refresh(user)

    return await _issue_tokens_for_user(str(user.id))


# ─── Вход и регистрация по паролю ────────────────────────────────────────────

async def _find_user_by_login(login_val: str, db: AsyncSession) -> User | None:
    """Найти пользователя по почте, телефону или username — строго по одному полю."""
    if "@" in login_val and EMAIL_REGEX.match(login_val.lower()):
        result = await db.execute(select(User).where(User.email == login_val.lower()))
        return result.scalar_one_or_none()

    try:
        parsed = phonenumbers.parse(login_val, None)
        if phonenumbers.is_valid_number(parsed):
            phone = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
            result = await db.execute(select(User).where(User.phone == phone))
            return result.scalar_one_or_none()
    except Exception:
        pass

    username = login_val.lstrip("@").lower()
    result = await db.execute(select(User).where(func.lower(User.username) == username).limit(1))
    return result.scalar_one_or_none()


async def login_with_password(request: LoginPasswordRequest, db: AsyncSession, ip: str = "unknown") -> TokenResponse:
    login_val = request.login.strip()

    await rate_limit.hit(f"login:ip:{ip}", *LOGIN_PER_IP)
    await rate_limit.hit(f"login:account:{login_val.lower()}", *LOGIN_PER_ACCOUNT)

    user = await _find_user_by_login(login_val, db)

    if not user or not user.password_hash:
        verify_password(request.password, _DUMMY_PASSWORD_HASH)
        raise HTTPException(status_code=400, detail="Неверный логин или пароль")

    if not verify_password(request.password, user.password_hash):
        raise HTTPException(status_code=400, detail="Неверный логин или пароль")

    return await _issue_tokens_for_user(str(user.id))


async def register_with_password(request: RegisterPasswordRequest, db: AsyncSession, ip: str = "unknown") -> TokenResponse:
    await rate_limit.hit(f"register:ip:{ip}", *REGISTER_PER_IP)

    username = normalize_username(request.username)
    display_name = request.display_name.strip()
    if not display_name:
        raise HTTPException(status_code=400, detail="Укажите имя")
    if len(request.password) < MIN_PASSWORD_LENGTH:
        raise HTTPException(status_code=400, detail=f"Пароль должен быть не короче {MIN_PASSWORD_LENGTH} символов")

    res = await db.execute(select(User.id).where(func.lower(User.username) == username))
    if res.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Это имя пользователя уже занято")

    # Почта и телефон при регистрации по паролю не подтверждаются, поэтому
    # не сохраняем их: иначе можно было бы «занять» чужую почту или номер,
    # а вход по коду для них уходил бы владельцу этого аккаунта.
    # Почту можно привязать позже с подтверждением: /users/me/email/*.
    user = User(
        username=username,
        display_name=display_name[:64],
        password_hash=hash_password(request.password),
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Это имя пользователя уже занято")
    await db.refresh(user)

    return await _issue_tokens_for_user(str(user.id))


# ─── Демо-вход ───────────────────────────────────────────────────────────────
# Намеренно открыт: позволяет показать приложение без регистрации.

DEMO_USERS = {
    "alex": {
        "phone": "+79990000001",
        "username": "alex_lead",
        "display_name": "Алексей Смирнов",
        "bio": "Lead Fullstack Dev 🚀",
    },
    "anna": {
        "phone": "+79990000002",
        "username": "anna_design",
        "display_name": "Анна Ковалёва",
        "bio": "Product & UI/UX Designer ✨",
    },
    "guest": {
        "phone": "+79990000003",
        "username": "guest_tester",
        "display_name": "Тестовый Пользователь",
        "bio": "Новый участник Messenger",
    },
}


async def demo_login(user_type: str, db: AsyncSession, ip: str = "unknown") -> TokenResponse:
    await rate_limit.hit(f"demo:ip:{ip}", *DEMO_PER_IP)

    demo_info = DEMO_USERS.get(user_type.lower())
    if not demo_info:
        raise HTTPException(status_code=400, detail="Неизвестный демо-пользователь")

    result = await db.execute(select(User).where(User.username == demo_info["username"]))
    user = result.scalar_one_or_none()

    if not user:
        result = await db.execute(select(User).where(User.phone == demo_info["phone"]))
        user = result.scalar_one_or_none()

    if not user:
        user = User(
            phone=demo_info["phone"],
            username=demo_info["username"],
            display_name=demo_info["display_name"],
            bio=demo_info["bio"],
        )
        db.add(user)
        try:
            await db.commit()
        except IntegrityError:
            # Параллельный запрос уже создал пользователя
            await db.rollback()
            result = await db.execute(select(User).where(User.username == demo_info["username"]))
            user = result.scalar_one()
        await db.refresh(user)
    elif not user.display_name:
        user.display_name = demo_info["display_name"]
        await db.commit()

    return await _issue_tokens_for_user(str(user.id))


# ─── Сессии ──────────────────────────────────────────────────────────────────

async def refresh_tokens(refresh_token: str, ip: str = "unknown") -> TokenResponse:
    await rate_limit.hit(f"refresh:ip:{ip}", *REFRESH_PER_IP)

    payload = verify_token(refresh_token, token_type="refresh")
    if not payload:
        raise HTTPException(status_code=401, detail="Токен недействителен")

    user_id = payload.get("sub")
    redis = await get_redis()
    stored = await redis.get(f"refresh:{user_id}")

    if not stored or not hmac.compare_digest(stored.encode(), refresh_token.encode()):
        raise HTTPException(status_code=401, detail="Токен отозван")

    return await _issue_tokens_for_user(str(user_id))


async def logout_user(user_id: str):
    redis = await get_redis()
    await redis.delete(f"refresh:{user_id}")
    # Инвалидирует и все выданные access-токены (включая открытые WebSocket)
    await bump_token_version(str(user_id))


async def issue_ws_ticket(user_id: str) -> WsTicketResponse:
    """
    Одноразовый короткоживущий билет для подключения к WebSocket.
    Позволяет не передавать долгоживущий access-токен в URL (он попадает в логи прокси).
    """
    ticket = secrets.token_urlsafe(32)
    ver = await get_token_version(str(user_id))
    redis = await get_redis()
    await redis.setex(
        f"ws_ticket:{ticket}",
        WS_TICKET_TTL_SECONDS,
        json.dumps({"sub": str(user_id), "ver": ver}),
    )
    return WsTicketResponse(ticket=ticket, expires_in=WS_TICKET_TTL_SECONDS)


async def redeem_ws_ticket(ticket: str) -> dict | None:
    redis = await get_redis()
    raw = await redis.getdel(f"ws_ticket:{ticket}")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


# ─── Смена / привязка почты для авторизованного пользователя ────────────────

async def send_email_change_code(user: User, new_email: str, db: AsyncSession, ip: str = "unknown") -> dict:
    email = _normalize_email(new_email)
    if user.email == email:
        raise HTTPException(status_code=400, detail="Эта почта уже привязана к аккаунту")

    dup = await db.execute(select(User.id).where(User.email == email, User.id != user.id))
    if dup.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Этот email уже используется другим пользователем")

    await _limit_send_code(email, ip)
    code = _generate_otp()
    await _store_otp(f"email_change:{user.id}:{email}", code)
    await _send_email(email, code)
    return {"detail": f"Код подтверждения отправлен на {_mask_email(email)}", "email": email}


async def confirm_email_change(user: User, new_email: str, code: str, db: AsyncSession) -> User:
    email = _normalize_email(new_email)
    await _check_otp(f"email_change:{user.id}:{email}", code)

    dup = await db.execute(select(User.id).where(User.email == email, User.id != user.id))
    if dup.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Этот email уже используется другим пользователем")

    user.email = email
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=400, detail="Этот email уже используется другим пользователем")
    await db.refresh(user)
    return user
