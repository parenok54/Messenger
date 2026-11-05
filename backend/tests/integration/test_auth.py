"""Авторизация: коды, лимиты, пароли, сессии, привязка почты."""
import uuid

from .conftest import _h


async def test_otp_typo_does_not_burn_code_and_code_is_single_use(api):
    acc = await api.register("Typo")
    await api.http.post(api.url("/auth/send-code"), json={"identifier": acc.email})
    code = await api.code_for(acc.email)
    wrong = "000000" if code != "000000" else "111111"

    r = await api.http.post(api.url("/auth/verify"), json={"identifier": acc.email, "code": wrong})
    assert r.status_code == 400
    r = await api.http.post(api.url("/auth/verify"), json={"identifier": acc.email, "code": code})
    assert r.status_code == 200
    r = await api.http.post(api.url("/auth/verify"), json={"identifier": acc.email, "code": code})
    assert r.status_code == 400


async def test_otp_invalidated_after_max_attempts(api):
    acc = await api.register("Brute")
    await api.http.post(api.url("/auth/send-code"), json={"identifier": acc.email})
    code = await api.code_for(acc.email)
    wrong = "999999" if code != "999999" else "888888"
    statuses = [
        (await api.http.post(api.url("/auth/verify"), json={"identifier": acc.email, "code": wrong})).status_code
        for _ in range(5)
    ]
    assert statuses[-1] == 429
    r = await api.http.post(api.url("/auth/verify"), json={"identifier": acc.email, "code": code})
    assert r.status_code in (400, 429)


async def test_send_code_rate_limited_per_target(api):
    acc = await api.register("Spam")
    statuses = [
        (await api.http.post(api.url("/auth/send-code"), json={"identifier": acc.email})).status_code
        for _ in range(7)
    ]
    # 1 письмо ушло при регистрации, лимит — 5 за 15 минут
    assert statuses[:4] == [200] * 4
    assert 429 in statuses


async def test_cannot_take_over_phone_only_account_via_link_email(api):
    r = await api.http.post(api.url("/auth/demo-login"), json={"user_type": "guest"})
    assert r.status_code == 200
    attacker_email = f"attacker{uuid.uuid4().hex[:6]}@evil.example"

    r = await api.http.post(api.url("/auth/send-code"), json={"identifier": "+79990000003", "link_email": attacker_email})
    assert r.status_code == 200
    assert r.json()["channel"] == "phone"            # код ушёл по SMS на сам номер
    assert await api.redis.get(f"otp:{attacker_email}") is None

    r = await api.http.post(api.url("/auth/verify"), json={"identifier": attacker_email, "code": "123456"})
    assert r.status_code in (400, 429)


async def test_legacy_account_links_email_after_phone_confirmation(api):
    await api.http.post(api.url("/auth/demo-login"), json={"user_type": "alex"})
    r = await api.http.post(api.url("/auth/send-code"), json={"identifier": "+79990000001"})
    body = r.json()
    if not body.get("needs_email"):
        return  # почта уже привязана в предыдущем прогоне на этой БД

    email = f"alex{uuid.uuid4().hex[:6]}@example.com"
    r = await api.http.post(api.url("/auth/send-code"), json={"identifier": "+79990000001", "link_email": email})
    assert r.status_code == 200
    code = await api.code_for("+79990000001")
    r = await api.http.post(api.url("/auth/verify"), json={
        "identifier": "+79990000001", "code": code, "link_email": "ignored@evil.example",
    })
    me = (await api.http.get(api.url("/users/me"), headers=_h(r.json()["access_token"]))).json()
    assert me["email"] == email


async def test_registration_phone_cannot_be_swapped_at_verify(api):
    email = f"swap{uuid.uuid4().hex[:6]}@example.com"
    phone = f"+7916{uuid.uuid4().int % 10_000_000:07d}"
    await api.http.post(api.url("/auth/send-code"), json={"identifier": email, "purpose": "register", "reg_phone": phone})
    r = await api.http.post(api.url("/auth/verify"), json={
        "identifier": email, "code": await api.code_for(email), "reg_phone": "+79990000001",
    })
    me = (await api.http.get(api.url("/users/me"), headers=_h(r.json()["access_token"]))).json()
    assert me["phone"] == phone


async def test_logout_revokes_access_and_refresh_tokens(api):
    acc = await api.register("Logout")
    await api.http.post(api.url("/auth/logout"), headers=acc.h)
    assert (await api.http.get(api.url("/users/me"), headers=acc.h)).status_code == 401
    r = await api.http.post(api.url("/auth/refresh"), json={"refresh_token": acc.tokens["refresh_token"]})
    assert r.status_code == 401


async def test_refresh_rotates_tokens(api):
    acc = await api.register("Refresh")
    r = await api.http.post(api.url("/auth/refresh"), json={"refresh_token": acc.tokens["refresh_token"]})
    assert r.status_code == 200
    new = r.json()
    # старый refresh больше не действует
    r = await api.http.post(api.url("/auth/refresh"), json={"refresh_token": acc.tokens["refresh_token"]})
    assert r.status_code == 401
    assert (await api.http.get(api.url("/users/me"), headers=_h(new["access_token"]))).status_code == 200


async def test_password_registration_and_login(api):
    username = f"pw{uuid.uuid4().hex[:8]}"
    r = await api.http.post(api.url("/auth/register-password"), json={"username": username, "display_name": "Pw", "password": "123"})
    assert r.status_code == 400 and "8" in r.json()["detail"]

    r = await api.http.post(api.url("/auth/register-password"), json={"username": username, "display_name": "Pw", "password": "long-password"})
    assert r.status_code == 200
    r = await api.http.post(api.url("/auth/register-password"), json={"username": username.upper(), "display_name": "Pw", "password": "long-password"})
    assert r.status_code == 400  # username регистронезависимо уникален

    r = await api.http.post(api.url("/auth/login-password"), json={"login": username.upper(), "password": "long-password"})
    assert r.status_code == 200
    r = await api.http.post(api.url("/auth/login-password"), json={"login": username, "password": "wrong"})
    assert r.status_code == 400


async def test_password_bruteforce_limited(api):
    username = f"bf{uuid.uuid4().hex[:8]}"
    await api.http.post(api.url("/auth/register-password"), json={"username": username, "display_name": "B", "password": "long-password"})
    statuses = [
        (await api.http.post(api.url("/auth/login-password"), json={"login": username, "password": "wrong"})).status_code
        for _ in range(12)
    ]
    assert 429 in statuses


async def test_email_change_requires_code(api):
    acc = await api.register("Mail")
    new_email = f"new{uuid.uuid4().hex[:6]}@example.com"

    r = await api.http.patch(api.url("/users/me"), headers=acc.h, json={"email": new_email, "display_name": "Mail"})
    assert r.status_code == 400
    r = await api.http.patch(api.url("/users/me"), headers=acc.h, json={"email": acc.email, "display_name": "Mail 2"})
    assert r.status_code == 200 and r.json()["display_name"] == "Mail 2"

    await api.http.post(api.url("/users/me/email/send-code"), headers=acc.h, json={"email": new_email})
    code = await api.code_for(f"email_change:{acc.id}:{new_email}")
    r = await api.http.post(api.url("/users/me/email/verify"), headers=acc.h, json={"email": new_email, "code": code})
    assert r.status_code == 200 and r.json()["email"] == new_email


async def test_profile_validation(api):
    acc = await api.register("Prof")
    assert (await api.http.patch(api.url("/users/me"), headers=acc.h, json={"display_name": "x" * 100})).status_code == 422
    assert (await api.http.patch(api.url("/users/me"), headers=acc.h, json={"username": "bad name"})).status_code == 400
    assert (await api.http.patch(api.url("/users/me"), headers=acc.h, json={"display_name": "   "})).status_code == 400


async def test_health_endpoints(api):
    assert (await api.http.get(f"{api.s.base}/health")).status_code == 200
    r = await api.http.get(f"{api.s.base}/health/ready")
    assert r.status_code == 200 and r.json()["database"] == "ok" and r.json()["redis"] == "ok"
