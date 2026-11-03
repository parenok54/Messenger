"""
Интеграционные тесты: настоящий сервер (uvicorn), PostgreSQL и Redis.

Запуск (нужны пустая тестовая БД и Redis):
    TEST_DATABASE_URL=postgresql+asyncpg://postgres:password@localhost:5432/messenger_test \\
    TEST_REDIS_URL=redis://localhost:6379/15 \\
    python -m pytest tests/integration -v

Без TEST_DATABASE_URL тесты пропускаются. Redis-база из TEST_REDIS_URL
очищается перед каждым тестом — не указывайте рабочую!
"""
import os
import secrets
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import redis.asyncio as aioredis

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
TEST_REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15")
BACKEND_DIR = Path(__file__).resolve().parents[2]

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL не задан")

    port = _free_port()
    upload_dir = tmp_path_factory.mktemp("uploads")
    env = {
        **os.environ,
        "DATABASE_URL": TEST_DATABASE_URL,
        "REDIS_URL": TEST_REDIS_URL,
        "DEBUG": "True",
        # Случайный ключ на каждый прогон — в репозитории нет даже тестовых секретов
        "SECRET_KEY": secrets.token_urlsafe(48),
        "UPLOAD_DIR": str(upload_dir),
        "SERVER_HOST": f"http://127.0.0.1:{port}",
        # Почта/SMS не настроены: коды читаются тестами прямо из Redis
        "SMTP_USER": "",
        "SMTP_PASSWORD": "",
    }
    log_path = tmp_path_factory.mktemp("logs") / "server.log"
    log = open(log_path, "w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=BACKEND_DIR,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 30
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("Сервер не запустился:\n" + log_path.read_text())
        try:
            if httpx.get(f"{base}/health/ready", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    else:
        proc.terminate()
        raise RuntimeError("Сервер не ответил за 30 с:\n" + log_path.read_text())

    yield SimpleServer(base=base, log_path=log_path)

    proc.terminate()
    proc.wait(timeout=10)
    log.close()
    server_log = log_path.read_text()
    assert "Traceback" not in server_log, "В логе сервера есть необработанные исключения:\n" + server_log


class SimpleServer:
    def __init__(self, base: str, log_path: Path):
        self.base = base
        self.api = f"{base}/api/v1"
        self.ws = base.replace("http://", "ws://") + "/ws"
        self.log_path = log_path


@pytest_asyncio.fixture
async def redis_client():
    client = aioredis.from_url(TEST_REDIS_URL, decode_responses=True)
    await client.flushdb()
    yield client
    await client.aclose()


@pytest_asyncio.fixture
async def http():
    async with httpx.AsyncClient(timeout=20) as client:
        yield client


class Api:
    """Тонкие помощники над HTTP API для читаемых тестов."""

    def __init__(self, server: SimpleServer, http: httpx.AsyncClient, redis):
        self.s = server
        self.http = http
        self.redis = redis

    def url(self, path: str) -> str:
        return f"{self.s.api}{path}"

    async def code_for(self, key: str) -> str:
        code = await self.redis.get(f"otp:{key}")
        assert code, f"нет кода для {key}"
        return code

    async def register(self, name: str = "User") -> "Account":
        sfx = uuid.uuid4().hex[:8]
        email = f"{name.lower()}{sfx}@example.com"
        phone = f"+7916{int(sfx, 16) % 10_000_000:07d}"
        r = await self.http.post(self.url("/auth/send-code"), json={
            "identifier": email, "purpose": "register", "reg_phone": phone, "display_name": name,
        })
        assert r.status_code == 200, r.text
        r = await self.http.post(self.url("/auth/verify"), json={"identifier": email, "code": await self.code_for(email)})
        assert r.status_code == 200, r.text
        tokens = r.json()
        me = (await self.http.get(self.url("/users/me"), headers=_h(tokens["access_token"]))).json()
        return Account(tokens=tokens, me=me, email=email, phone=phone)


class Account:
    def __init__(self, tokens: dict, me: dict, email: str, phone: str):
        self.tokens = tokens
        self.me = me
        self.email = email
        self.phone = phone

    @property
    def id(self) -> str:
        return self.me["id"]

    @property
    def h(self) -> dict:
        return _h(self.tokens["access_token"])


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def api(server, http, redis_client):
    return Api(server, http, redis_client)
