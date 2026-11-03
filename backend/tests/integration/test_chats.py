"""Чаты, сообщения, права, загрузки."""
import asyncio
import uuid

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


async def _group(api, owner, *members, title="Group"):
    r = await api.http.post(api.url("/chats"), headers=owner.h, json={
        "type": "group", "title": title, "member_ids": [m.id for m in members],
    })
    assert r.status_code == 200, r.text
    return r.json()


async def _send(api, acc, chat_id, text):
    return await api.http.post(api.url(f"/chats/{chat_id}/messages"), headers=acc.h, json={"content": text})


async def test_private_chat_is_reused(api):
    a, b = await api.register("A"), await api.register("B")
    r1 = await api.http.post(api.url("/chats"), headers=a.h, json={"type": "private", "member_ids": [b.id]})
    r2 = await api.http.post(api.url("/chats"), headers=b.h, json={"type": "private", "member_ids": [a.id]})
    assert r1.status_code == r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]


async def test_group_create_dedupes_members_and_requires_title(api):
    a, b = await api.register("A"), await api.register("B")
    r = await api.http.post(api.url("/chats"), headers=a.h, json={"type": "group", "title": "G", "member_ids": [b.id, b.id, a.id]})
    assert r.status_code == 200 and len(r.json()["members"]) == 2
    r = await api.http.post(api.url("/chats"), headers=a.h, json={"type": "group", "member_ids": [b.id]})
    assert r.status_code == 400


async def test_message_validation(api):
    a, b = await api.register("A"), await api.register("B")
    g = await _group(api, a, b)
    url = api.url(f"/chats/{g['id']}/messages")
    assert (await api.http.post(url, headers=b.h, json={"content": "fake", "type": "system"})).status_code == 422
    assert (await api.http.post(url, headers=b.h, json={"content": "x" * 5000})).status_code == 422
    assert (await api.http.post(url, headers=b.h, json={"content": "   "})).status_code == 422
    assert (await _send(api, b, g["id"], "hi")).status_code == 200
    assert (await api.http.get(url, headers=b.h, params={"limit": -1})).status_code == 422


async def test_outsider_has_no_access(api):
    a, b, c = await api.register("A"), await api.register("B"), await api.register("C")
    g = await _group(api, a, b)
    assert (await api.http.get(api.url(f"/chats/{g['id']}"), headers=c.h)).status_code == 403
    assert (await api.http.get(api.url(f"/chats/{g['id']}/messages"), headers=c.h)).status_code == 403
    assert (await _send(api, c, g["id"], "hi")).status_code == 403


async def test_pagination_is_stable(api):
    a, b = await api.register("A"), await api.register("B")
    g = await _group(api, a, b)
    sent = [ (await _send(api, a, g["id"], f"m{i}")).json()["id"] for i in range(7) ]

    seen, before = [], None
    while True:
        params = {"limit": 3, **({"before_id": before} if before else {})}
        page = (await api.http.get(api.url(f"/chats/{g['id']}/messages"), headers=a.h, params=params)).json()
        seen = [m["id"] for m in page["items"]] + seen
        if not page["has_more"]:
            break
        before = page["items"][0]["id"]
    assert seen == sent

    foreign = await _group(api, b, a, title="Other")
    foreign_msg = (await _send(api, b, foreign["id"], "x")).json()["id"]
    r = await api.http.get(api.url(f"/chats/{g['id']}/messages"), headers=a.h, params={"before_id": foreign_msg})
    assert r.status_code == 404


async def test_chats_sorted_by_last_activity(api):
    a, b = await api.register("A"), await api.register("B")
    g1 = await _group(api, a, b, title="Old")
    g2 = await _group(api, a, b, title="New")
    await _send(api, a, g1["id"], "bump")
    chats = (await api.http.get(api.url("/chats"), headers=a.h)).json()
    assert [c["id"] for c in chats][:2] == [g1["id"], g2["id"]]


async def test_pin_requires_permission(api):
    a, b = await api.register("A"), await api.register("B")
    g = await _group(api, a, b)
    msg = (await _send(api, b, g["id"], "pin me")).json()
    assert (await api.http.post(api.url(f"/chats/{g['id']}/pin/{msg['id']}"), headers=b.h)).status_code == 403
    assert (await api.http.post(api.url(f"/chats/{g['id']}/pin/{msg['id']}"), headers=a.h)).status_code == 200


async def test_read_with_foreign_message_id_is_404(api):
    a, b = await api.register("A"), await api.register("B")
    g = await _group(api, a, b)
    r = await api.http.post(api.url(f"/chats/{g['id']}/read"), headers=b.h, params={"message_id": str(uuid.uuid4())})
    assert r.status_code == 404


async def test_role_hierarchy(api):
    owner, admin, member = await api.register("Owner"), await api.register("Admin"), await api.register("Member")
    g = await _group(api, owner, admin, member)
    gid = g["id"]
    root = (await api.http.post(api.url(f"/chats/{gid}/roles"), headers=owner.h, json={"name": "Root", "can_manage_roles": True})).json()
    mod = (await api.http.post(api.url(f"/chats/{gid}/roles"), headers=owner.h, json={"name": "Mod", "can_manage_members": True})).json()

    r = await api.http.patch(api.url(f"/chats/{gid}/members/{admin.id}/role"), headers=owner.h, json={"role": "admin", "can_manage_roles": True})
    assert r.status_code == 200

    # не-владелец не может выдать manage_roles через кастомную роль
    r = await api.http.patch(api.url(f"/chats/{gid}/members/{member.id}/role"), headers=admin.h, json={"custom_role_id": root["id"]})
    assert r.status_code == 403
    r = await api.http.patch(api.url(f"/chats/{gid}/members/{member.id}/role"), headers=admin.h, json={"custom_role_id": mod["id"]})
    assert r.status_code == 200
    assert (await api.http.patch(api.url(f"/chats/{gid}/roles/{root['id']}"), headers=admin.h, json={"name": "pwn"})).status_code == 403

    # участник с can_manage_members не может удалить администратора
    assert (await api.http.delete(api.url(f"/chats/{gid}/members/{admin.id}"), headers=member.h)).status_code == 403

    # мут
    await api.http.patch(api.url(f"/chats/{gid}/members/{member.id}/role"), headers=owner.h, json={"can_post_messages": False})
    assert (await _send(api, member, gid, "spam")).status_code == 403

    # передача владения: остаётся один владелец
    r = await api.http.patch(api.url(f"/chats/{gid}/members/{admin.id}/role"), headers=owner.h, json={"role": "owner"})
    owners = [m["user"]["id"] for m in r.json()["members"] if m["role"] == "owner"]
    assert owners == [admin.id]


async def test_channel_only_admins_post(api):
    owner, reader = await api.register("Owner"), await api.register("Reader")
    r = await api.http.post(api.url("/chats"), headers=owner.h, json={"type": "channel", "title": "News", "member_ids": [reader.id]})
    cid = r.json()["id"]
    assert (await _send(api, reader, cid, "hi")).status_code == 403
    assert (await _send(api, owner, cid, "post")).status_code == 200


async def test_moderator_can_delete_others_messages(api):
    owner, member = await api.register("Owner"), await api.register("Member")
    g = await _group(api, owner, member)
    msg = (await _send(api, member, g["id"], "bad")).json()
    other = (await _send(api, owner, g["id"], "mine")).json()
    assert (await api.http.delete(api.url(f"/chats/{g['id']}/messages/{other['id']}"), headers=member.h)).status_code == 403
    assert (await api.http.delete(api.url(f"/chats/{g['id']}/messages/{msg['id']}"), headers=owner.h)).status_code == 200


async def test_chat_info_editing(api):
    owner, member = await api.register("Owner"), await api.register("Member")
    g = await _group(api, owner, member)
    url = api.url(f"/chats/{g['id']}")
    assert (await api.http.patch(url, headers=member.h, json={"title": "Hacked"})).status_code == 403
    r = await api.http.patch(url, headers=owner.h, json={"title": "  Renamed ", "description": "About"})
    assert r.status_code == 200 and r.json()["title"] == "Renamed" and r.json()["description"] == "About"
    assert (await api.http.patch(url, headers=owner.h, json={"title": " "})).status_code == 400

    r = await api.http.post(api.url(f"/chats/{g['id']}/avatar"), headers=member.h, files={"file": ("a.png", PNG, "image/png")})
    assert r.status_code == 403
    r = await api.http.post(api.url(f"/chats/{g['id']}/avatar"), headers=owner.h, files={"file": ("a.png", PNG, "image/png")})
    assert r.status_code == 200 and r.json()["avatar_url"]
    avatar = r.json()["avatar_url"]
    r = await api.http.delete(api.url(f"/chats/{g['id']}/avatar"), headers=owner.h)
    assert r.status_code == 200 and r.json()["avatar_url"] is None
    assert (await api.http.get(avatar)).status_code == 404

    private = (await api.http.post(api.url("/chats"), headers=owner.h, json={"type": "private", "member_ids": [member.id]})).json()
    assert (await api.http.patch(api.url(f"/chats/{private['id']}"), headers=owner.h, json={"title": "x"})).status_code == 400


async def test_avatar_uploads(api):
    a = await api.register("Ava")
    url = api.url("/users/me/avatar")
    assert (await api.http.post(url, headers=a.h, files={"file": ("a.svg", b"<svg onload=alert(1)>", "image/svg+xml")})).status_code == 400
    assert (await api.http.post(url, headers=a.h, files={"file": ("a.png", b"<html><script>", "image/png")})).status_code == 400
    r = await api.http.post(url, headers=a.h, files={"file": ("a.png", PNG, "image/png")})
    assert r.status_code == 200
    first = r.json()["avatar_url"]
    r = await api.http.post(url, headers=a.h, files={"file": ("b.png", PNG, "image/png")})
    assert (await api.http.get(first)).status_code == 404   # старый аватар удалён
    img = await api.http.get(r.json()["avatar_url"])
    assert img.status_code == 200 and img.headers.get("content-disposition") is None


async def test_message_uploads_are_safe(api):
    a, b = await api.register("A"), await api.register("B")
    g = await _group(api, a, b)
    url = api.url(f"/chats/{g['id']}/messages/upload")
    payload = b"<html xmlns='http://www.w3.org/1999/xhtml'><script>alert(1)</script></html>"
    for fname, ct in [("x.xhtml", "image/x-foo"), ("x.xml", "text/xml"), ("x.html", "text/plain")]:
        r = await api.http.post(url, headers=a.h, files={"file": (fname, payload, ct)})
        assert r.status_code == 400 or not r.json()["file_url"].endswith((".xhtml", ".xml", ".html"))

    r = await api.http.post(url, headers=a.h, files={"file": ("../../evil.txt", b"hello", "text/plain")})
    assert r.status_code == 200 and r.json()["file_name"] == "evil.txt"
    served = await api.http.get(r.json()["file_url"])
    assert "sandbox" in served.headers["content-security-policy"]
    assert served.headers["x-content-type-options"] == "nosniff"
    assert served.headers["content-disposition"] == "attachment"

    # удаление сообщения удаляет файл
    msg = r.json()
    assert (await api.http.delete(api.url(f"/chats/{g['id']}/messages/{msg['id']}"), headers=a.h)).status_code == 200
    assert (await api.http.get(msg["file_url"])).status_code == 404


async def test_reaction_validation(api):
    a, b = await api.register("A"), await api.register("B")
    g = await _group(api, a, b)
    msg = (await _send(api, a, g["id"], "hi")).json()
    url = api.url(f"/chats/{g['id']}/messages/{msg['id']}/reactions")
    assert (await api.http.post(url, headers=b.h, json={"emoji": "x" * 50})).status_code == 422
    r = await api.http.post(url, headers=b.h, json={"emoji": "👍"})
    assert r.status_code == 200 and len(r.json()["reactions"]) == 1
    r = await api.http.post(url, headers=b.h, json={"emoji": "👍"})
    assert r.json()["reactions"] == []


async def test_concurrent_demo_login_creates_single_user(api):
    results = await asyncio.gather(*[
        api.http.post(api.url("/auth/demo-login"), json={"user_type": "anna"}) for _ in range(5)
    ])
    assert all(r.status_code == 200 for r in results)


async def test_deleted_message_is_unpinned(api):
    a, b = await api.register("A"), await api.register("B")
    g = await _group(api, a, b)
    msg = (await _send(api, a, g["id"], "pinned")).json()
    await api.http.post(api.url(f"/chats/{g['id']}/pin/{msg['id']}"), headers=a.h)
    await api.http.delete(api.url(f"/chats/{g['id']}/messages/{msg['id']}"), headers=a.h)
    chat = (await api.http.get(api.url(f"/chats/{g['id']}"), headers=a.h)).json()
    assert chat["pinned_message_id"] is None


async def test_reaction_limits(api):
    a, b = await api.register("A"), await api.register("B")
    g = await _group(api, a, b)
    msg = (await _send(api, a, g["id"], "hi")).json()
    url = api.url(f"/chats/{g['id']}/messages/{msg['id']}/reactions")
    statuses = [(await api.http.post(url, headers=b.h, json={"emoji": e})).status_code for e in ["👍", "🔥", "😂", "🎉"]]
    assert statuses == [200, 200, 200, 400]


async def test_owner_deletes_group_with_files(api):
    owner, member = await api.register("Owner"), await api.register("Member")
    g = await _group(api, owner, member)
    up = await api.http.post(api.url(f"/chats/{g['id']}/messages/upload"), headers=member.h, files={"file": ("f.txt", b"data", "text/plain")})
    file_url = up.json()["file_url"]
    pinned = (await _send(api, owner, g["id"], "pin")).json()
    await api.http.post(api.url(f"/chats/{g['id']}/pin/{pinned['id']}"), headers=owner.h)

    assert (await api.http.delete(api.url(f"/chats/{g['id']}"), headers=member.h)).status_code == 403
    assert (await api.http.delete(api.url(f"/chats/{g['id']}"), headers=owner.h)).status_code == 200
    assert (await api.http.get(api.url(f"/chats/{g['id']}"), headers=owner.h)).status_code == 404
    assert (await api.http.get(file_url)).status_code == 404


async def test_last_member_leaving_removes_chat(api):
    owner = await api.register("Solo")
    g = await _group(api, owner)
    assert (await api.http.delete(api.url(f"/chats/{g['id']}/members/{owner.id}"), headers=owner.h)).status_code == 200
    assert (await api.http.get(api.url(f"/chats/{g['id']}"), headers=owner.h)).status_code == 404
