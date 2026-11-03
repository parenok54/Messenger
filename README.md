<div align="center">

<img src="docs/logo.png" alt="Messenger Logo" width="128" />

# Messenger

**A Telegram-style real-time messenger** — 1-to-1 chats, groups & channels, media, and peer-to-peer audio/video calls.

*Built to explore real-time architecture: async FastAPI, Redis pub/sub fan-out across processes, and WebRTC signalling over a single WebSocket channel.*

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Next.js](https://img.shields.io/badge/Next.js-14-000000?logo=next.js&logoColor=white)](https://nextjs.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1&logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Redis](https://img.shields.io/badge/Redis-7-DC382D&logo=redis&logoColor=white)](https://redis.io/)
[![tests](https://img.shields.io/badge/tests-80%20passed-brightgreen)](#-testing)

</div>

---

## 🎬 Demo

<table>
  <tr>
    <td align="center" width="50%">
      <b>Real-time messaging</b><br/>
      <sub>delivery, typing indicators, read receipts</sub><br/><br/>
      <img src="docs/screenshots/chat.gif" alt="Real-time messaging" width="100%"/>
    </td>
    <td align="center" width="50%">
      <b>Audio &amp; video calls</b><br/>
      <sub>WebRTC signalled over WebSocket</sub><br/><br/>
      <img src="docs/screenshots/call.gif" alt="Video call" width="100%"/>
    </td>
  </tr>
  <tr>
    <td align="center">
      <b>Chat list &amp; unread counts</b><br/><br/>
      <img src="docs/screenshots/chat-list.png" alt="Chat list" width="100%"/>
    </td>
    <td align="center">
      <b>Phone-number auth (OTP)</b><br/><br/>
      <img src="docs/screenshots/login.png" alt="Login flow" width="100%"/>
    </td>
  </tr>
</table>

---

## ✨ Features

**Conversations**
- Three chat types — private, group and channel — with role-based permissions (`owner` / `admin` / `member`). In channels only admins can post.
- Text messages with **replies**, in-place **editing** and soft **deletion**.
- Media &amp; file attachments (image, video, audio, document) with server-side MIME validation and size limits.
- Cursor-based **history pagination** via `before_id`.

**Real-time**
- Live message delivery, typing indicators and read receipts.
- **Presence**: online/offline status that correctly handles multiple tabs and multiple server processes.
- A single WebSocket connection per app instance, with automatic reconnect and keep-alive ping.

**Calls**
- 1-to-1 audio and video calls using **WebRTC**, with the full `offer` / `answer` / `ice_candidate` handshake tunneled through the same WebSocket as chat events.
- Incoming-call banner, and signalling restricted to users who actually share a private chat.

**Auth**
- Passwordless **phone-number + OTP** sign-in — the flow Telegram made standard.
- JWT access tokens with **rotating refresh tokens**, stored in Redis.
- Automatic token refresh on `401` via an Axios interceptor, with the refreshed token propagated to the WebSocket layer.

---

## 🏗 Architecture

```
┌──────────────────┐         ┌──────────────────────────────────────────┐
│  Next.js 14      │  HTTP   │  FastAPI                                 │
│  (App Router)    │────────▶│  /api/v1/…                               │
│                  │         │                                          │
│  zustand store   │◀────────│  JWT · Pydantic schemas · services layer │
│  axios           │  WS     │                                          │
│                  │────────▶│  /ws  ──────────────┐                    │
└──────────────────┘         └───────────┬──────────┼───────────────────┘
                                          │          │
                              ┌───────────▼───┐  ┌───▼──────────────┐
                              │  PostgreSQL   │  │  Redis           │
                              │  (asyncpg)    │  │  • JWT refresh   │
                              │               │  │  • OTP codes     │
                              └───────────────┘  │  • pub/sub bus   │
                                                 └──────────────────┘
```

### Why Redis pub/sub instead of an in-memory connection map?

This was the interesting design problem. A naive gateway holds sockets in a process-local
`dict` — which breaks the moment you run more than one worker, because the sender and the
recipient land on different processes.

Instead, every event is **published to a Redis channel** (`user:{id}`), and each connection
runs its own listener that forwards messages arriving for that user. Delivery therefore works
across processes and can be scaled horizontally without sticky sessions:

```
sender ──▶ publish_to_user(bob) ──▶ Redis channel "user:{bob}"
                                          │
                        ┌─────────────────┴─────────────────┐
                     worker 1                           worker 2
                  (bob tab 1)                        (bob tab 2)
```

---

## 🧱 Tech stack

| Layer | Choices |
|---|---|
| **Backend** | FastAPI 0.115 · SQLAlchemy 2 (async) · asyncpg · Redis 7 · python-jose · phonenumbers |
| **Frontend** | Next.js 14 (App Router) · React 18 · TypeScript · Zustand · Axios · Tailwind CSS |
| **Infrastructure** | Docker Compose · PostgreSQL 16 · Redis 7 · Adminer |
| **Testing** | pytest · pytest-asyncio (80 tests) |

---

## 🚀 Quick start

The fastest way to see everything running is Docker Compose.

### 1. Configure secrets

```bash
cp .env.example .env
```

Then edit `.env` and set **`SECRET_KEY`** and **`POSTGRES_PASSWORD`** to your own values:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

> Compose refuses to start if these are unset, and the backend refuses to boot in production
> (`DEBUG=False`) with a default `SECRET_KEY`.

### 2. Launch

```bash
docker compose up --build
```

| Service | URL |
|---|---|
| Frontend | http://localhost:3000 |
| API docs (Swagger) | http://localhost:8000/docs |
| Adminer (DB UI) | http://localhost:8080 |

### 3. Sign in

The quickest way in is the **demo login** buttons (`alex`, `anna`, `guest`) on the login screen.
For code-based sign-in without SMTP configured, `DEBUG=True` prints the code to the backend log.
Open **two browser windows** (one incognito) with different accounts to watch real-time delivery
and calls work.

---

## 🧑‍💻 Running without Docker

<details>
<summary><b>Backend</b></summary>

Requires Python 3.12, a running PostgreSQL and Redis.

```bash
cd backend
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env           # then fill in DATABASE_URL, REDIS_URL, SECRET_KEY
uvicorn app.main:app --reload
```

Tables are created automatically on startup.

</details>

<details>
<summary><b>Frontend</b></summary>

```bash
cd frontend
npm install
npm run dev
```

</details>


---

## 📡 API surface

REST (all under `/api/v1`, JWT bearer except where noted) plus one WebSocket.

<details>
<summary><b>REST</b></summary>

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/auth/send-code` | Send an OTP to a phone number (no auth) |
| `POST` | `/auth/verify` | Exchange OTP for access + refresh tokens (no auth) |
| `POST` | `/auth/refresh` | Rotate tokens (no auth) |
| `GET` | `/users/me` | Current user profile |
| `PATCH` | `/users/me` | Update profile (username, display name, bio) |
| `POST` | `/users/me/avatar` | Upload an avatar |
| `GET` | `/users/search?q=` | Search users by name / username |
| `GET` | `/users/{user_id}` | Public profile |
| `GET` | `/chats` | List my chats (with last message + unread count) |
| `POST` | `/chats` | Create a private / group / channel chat |
| `GET` | `/chats/{chat_id}` | Fetch a single chat |
| `POST` | `/chats/{chat_id}/members/{user_id}` | Add a member (admin/owner only) |
| `POST` | `/chats/{chat_id}/read` | Mark the chat as read |
| `GET` | `/chats/{chat_id}/messages?before_id=` | Cursor-paginated history |
| `POST` | `/chats/{chat_id}/messages` | Send a text message |
| `POST` | `/chats/{chat_id}/messages/upload` | Send an attachment |
| `PATCH` | `/chats/{chat_id}/messages/{id}` | Edit my message |
| `DELETE` | `/chats/{chat_id}/messages/{id}` | Soft-delete my message |

</details>

<details>
<summary><b>WebSocket</b> — <code>/ws?token=...</code></summary>

**Client → server:** `send_message`, `typing_start`, `typing_stop`, `read`,
`call_offer`, `call_answer`, `ice_candidate`, `call_end`, `ping`.

**Server → client:** `new_message`, `message_edited`, `message_deleted`, `typing`,
`read_receipt`, `member_added`, `user_online`, `call_offer`, `call_answer`,
`ice_candidate`, `call_end`, `pong`, `error`.

The full handshake is documented in [`backend/app/ws/gateway.py`](backend/app/ws/gateway.py).

</details>

---

## 🗂 Project structure

<details>
<summary><b>Backend</b></summary>

```
backend/app/
├── main.py              # app wiring, CORS, routers, /uploads mount, /ws
├── core/
│   ├── config.py        # pydantic settings + startup safety checks
│   ├── database.py      # async engine + session factory
│   ├── redis.py         # async Redis client
│   ├── security.py      # JWT issue/verify
│   └── storage.py       # local file upload with MIME-based extensions
├── models/              # SQLAlchemy: User, Chat, ChatMember, Message
├── schemas/             # Pydantic request/response models
├── services/            # business logic (auth, chat, message) + deps
├── api/                 # REST routers
└── ws/gateway.py        # WebSocket: delivery, presence, call signalling
```

</details>

<details>
<summary><b>Frontend</b></summary>

```
frontend/
├── app/
│   ├── (auth)/login/    # phone + OTP flow
│   └── (main)/page.tsx  # chat shell, search, modals
├── components/chat/     # ChatList, ChatWindow, CallModal, IncomingCallBanner, …
├── context/             # WebSocketContext
├── hooks/useWebSocket.ts# single socket, reconnect, event → store
├── lib/api.ts           # Axios + 401 refresh interceptor
├── store/useStore.ts    # Zustand (auth + chat state)
└── types/               # shared TS types & WS event union
```

</details>

---

## 🔐 Security notes

Built with real-world concerns in mind, even as a portfolio piece:

- **Code-based sign-in** — one-time 6-digit codes (CSPRNG) live in Redis for 5 minutes, are compared in constant time, and are burned after 5 wrong attempts. A typo doesn't burn the code. Codes are logged **only** in `DEBUG` (when SMTP/SMS isn't configured).
- **No account takeover via e-mail linking** — a legacy phone-only account can attach an e-mail only after confirming a code sent **to that phone**, never to the e-mail the requester typed. Changing e-mail on a signed-in account also requires a code (`/users/me/email/*`). Registration data is fixed at the `send-code` step and can't be swapped at `verify`.
- **Rate limiting** (Redis, shared across workers) on sending codes, verifying, password login, registration, demo login and token refresh. Password checks run against a dummy hash for unknown logins, so response time doesn't reveal which logins exist.
- **Revocable sessions** — every token carries a session version; `logout` bumps it, invalidating refresh *and* still-valid access tokens, and closes open WebSockets.
- **WebSocket** — connect with a one-time 60-second ticket (`POST /auth/ws-ticket` → `/ws?ticket=…`) instead of putting the JWT into the URL. Frames are size- and rate-limited; one failing handler can't drop the connection; the same validation and permission checks as REST apply.
- **Upload hardening** — server-side MIME allow-list with a block-list for markup (SVG/HTML/XML/XHTML/JS), file extensions taken only from a safe list, streamed size limits, sanitized display names. Avatars are verified by magic bytes. `/uploads` is served with `nosniff`, a sandboxing CSP and `Content-Disposition: attachment` for anything that isn't media. Deleting a message deletes its attachment.
- **Authorization on every write** — chat membership is checked before posting / reading / typing; muted members can't post; pinning and deleting others' messages require the matching permission; role management follows a hierarchy (only the owner can grant role management — directly or via a custom role — or touch members who hold it; ownership transfer leaves exactly one owner); call signalling requires the two users to share a chat.
- **Input safety** — length limits on every user-supplied string, `ilike` search escapes `%` / `_` / `\\`, malformed UUIDs and bad payloads return 4xx instead of 500.
- **Secrets & deployment** — the backend refuses to start with `DEBUG=False` and a default or short (< 32 chars) `SECRET_KEY`; `DEBUG` is off unless set explicitly. Compose doesn't publish Redis at all and binds Postgres / Adminer to `127.0.0.1`.
- **Demo login** (`alex` / `anna` / `guest`) is intentionally open so the app can be shown without signing up.

**Known trade-offs** (left intentionally, listed honestly):
- `/uploads` is served unauthenticated — safe here only because filenames are unguessable UUIDs. In production I'd front it with signed URLs / a CDN.
- `?token=` on the WebSocket is still accepted for backward compatibility until the frontend switches to tickets.

---

## 🧪 Testing

```bash
cd backend
pytest
```

80 unit tests covering `SECRET_KEY` handling, the upload MIME allow-list / block-list,
extension mapping, file-name sanitizing, image signature checks, schema limits,
chat permission rules, JWT round-trips and UUID parsing. They caught real bugs while being
written — e.g. the SVG gap in the allow-list.

---

## 🗺 Roadmap / known limitations

- **Migrations** — the schema is currently created with `create_all()` on startup. Alembic is a dependency but not wired up; real schema evolution needs it.
- **Rich group/channel UI** — the WS + backend fully support groups & channels; the front-end leans toward the 1-to-1 experience.
- **End-to-end encryption** — messages are stored server-side; true E2E would be a major next step.
- **Push notifications** for offline users (the FCM slot was anticipated in the original design).

---

## 📄 License

Released under the [MIT License](LICENSE).

