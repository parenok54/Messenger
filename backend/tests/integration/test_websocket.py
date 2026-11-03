"""WebSocket: доставка, сигналинг, права, устойчивость соединения."""
import asyncio
import json
import uuid
from contextlib import asynccontextmanager

import websockets


async def _ticket(api, acc) -> str:
    r = await api.http.post(api.url("/auth/ws-ticket"), headers=acc.h)
    assert r.status_code == 200
    return r.json()["ticket"]


@asynccontextmanager
async def _connect(api, acc):
    ticket = await _ticket(api, acc)
    async with websockets.connect(f"{api.s.ws}?ticket={ticket}") as ws:
        yield ws


async def _recv_until(ws, event_type: str, timeout: float = 5.0) -> dict:
    async def _loop():
        while True:
            msg = json.loads(await ws.recv())
            if msg.get("type") == event_type:
                return msg
    return await asyncio.wait_for(_loop(), timeout)


async def _closed_with(url: str) -> int | None:
    try:
        async with websockets.connect(url) as ws:
            await asyncio.wait_for(ws.recv(), 5)
    except websockets.ConnectionClosed as exc:
        return exc.rcvd.code if exc.rcvd else None
    return None


async def test_realtime_delivery_and_call_signalling(api):
    a, b = await api.register("A"), await api.register("B")
    chat = (await api.http.post(api.url("/chats"), headers=a.h, json={"type": "private", "member_ids": [b.id]})).json()

    async with _connect(api, b) as ws_b, _connect(api, a) as ws_a:
        await asyncio.sleep(0.3)
        await ws_a.send(json.dumps({"type": "send_message", "chat_id": chat["id"], "content": "привет"}))
        msg = await _recv_until(ws_b, "new_message")
        assert msg["message"]["content"] == "привет"

        await ws_a.send(json.dumps({"type": "typing_start", "chat_id": chat["id"]}))
        assert (await _recv_until(ws_b, "typing"))["action"] == "start"

        await ws_a.send(json.dumps({"type": "call_offer", "target_user_id": b.id, "chat_id": chat["id"], "offer": {"sdp": "x"}, "is_video": True}))
        offer = await _recv_until(ws_b, "call_offer")
        assert offer["from_user_id"] == a.id and offer["is_video"] is True


async def test_call_signalling_requires_shared_chat(api):
    a, stranger = await api.register("A"), await api.register("Stranger")
    async with _connect(api, a) as ws:
        await ws.send(json.dumps({"type": "call_offer", "target_user_id": stranger.id, "offer": {}}))
        err = await _recv_until(ws, "error")
        assert "общего чата" in err["detail"]


async def test_new_chat_appears_for_invited_members(api):
    a, b = await api.register("A"), await api.register("B")
    async with _connect(api, b) as ws_b:
        await asyncio.sleep(0.3)
        chat = (await api.http.post(api.url("/chats"), headers=a.h, json={"type": "group", "title": "G", "member_ids": [b.id]})).json()
        event = await _recv_until(ws_b, "member_added")
        assert event["chat_id"] == chat["id"]


async def test_removed_member_is_notified(api):
    a, b = await api.register("A"), await api.register("B")
    chat = (await api.http.post(api.url("/chats"), headers=a.h, json={"type": "group", "title": "G", "member_ids": [b.id]})).json()
    async with _connect(api, b) as ws_b:
        await asyncio.sleep(0.3)
        await api.http.delete(api.url(f"/chats/{chat['id']}/members/{b.id}"), headers=a.h)
        event = await _recv_until(ws_b, "member_removed")
        assert event["user_id"] == b.id


async def test_chat_updated_event(api):
    a, b = await api.register("A"), await api.register("B")
    chat = (await api.http.post(api.url("/chats"), headers=a.h, json={"type": "group", "title": "G", "member_ids": [b.id]})).json()
    async with _connect(api, b) as ws_b:
        await asyncio.sleep(0.3)
        await api.http.patch(api.url(f"/chats/{chat['id']}"), headers=a.h, json={"title": "New title"})
        event = await _recv_until(ws_b, "chat_updated")
        assert event["title"] == "New title"


async def test_permissions_and_resilience(api):
    owner, muted = await api.register("Owner"), await api.register("Muted")
    chat = (await api.http.post(api.url("/chats"), headers=owner.h, json={"type": "group", "title": "G", "member_ids": [muted.id]})).json()
    await api.http.patch(api.url(f"/chats/{chat['id']}/members/{muted.id}/role"), headers=owner.h, json={"can_post_messages": False})

    async with _connect(api, muted) as ws:
        await ws.send(json.dumps({"type": "send_message", "chat_id": chat["id"], "content": "spam"}))
        assert (await _recv_until(ws, "error"))["type"] == "error"

        await ws.send(json.dumps({"type": "read", "chat_id": chat["id"], "message_id": str(uuid.uuid4())}))
        await ws.send(json.dumps({"type": "send_message", "chat_id": chat["id"], "content": "x" * 5000}))
        await _recv_until(ws, "error")
        await ws.send("x" * 70_000)
        assert "большое" in (await _recv_until(ws, "error"))["detail"]
        await ws.send(json.dumps([1, 2]))
        await _recv_until(ws, "error")
        await ws.send(json.dumps({"type": "reaction", "chat_id": chat["id"], "message_id": str(uuid.uuid4()), "emoji": "👍"}))
        await _recv_until(ws, "error")

        await ws.send(json.dumps({"type": "ping"}))
        assert (await _recv_until(ws, "pong"))["type"] == "pong"


async def test_ticket_is_single_use_and_revoked_token_rejected(api):
    a = await api.register("A")
    ticket = await _ticket(api, a)
    async with websockets.connect(f"{api.s.ws}?ticket={ticket}") as ws:
        await ws.send(json.dumps({"type": "ping"}))
        await _recv_until(ws, "pong")
    assert await _closed_with(f"{api.s.ws}?ticket={ticket}") == 4001

    # совместимость: подключение по токену
    async with websockets.connect(f"{api.s.ws}?token={a.tokens['access_token']}") as ws:
        await ws.send(json.dumps({"type": "ping"}))
        await _recv_until(ws, "pong")

    await api.http.post(api.url("/auth/logout"), headers=a.h)
    assert await _closed_with(f"{api.s.ws}?token={a.tokens['access_token']}") == 4001


async def test_presence(api):
    a, b = await api.register("A"), await api.register("B")
    await api.http.post(api.url("/chats"), headers=a.h, json={"type": "private", "member_ids": [b.id]})
    async with _connect(api, a) as ws_a:
        await asyncio.sleep(0.2)
        async with _connect(api, b):
            event = await _recv_until(ws_a, "user_online")
            assert event["user_id"] == b.id and event["is_online"] is True
        event = await _recv_until(ws_a, "user_online")
        assert event["is_online"] is False
