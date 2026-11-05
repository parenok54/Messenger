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
[![tests](https://img.shields.io/badge/tests-121%20passed-brightgreen)](#-testing)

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
- Three chat types — private, group and channel — with role-based permissions (`owner` / `admin` / `member`), **custom roles** with granular permissions (manage roles / members, delete & pin messages, edit chat info, post) and muting. In channels only admins can post.
- Group / channel management: rename, description, avatar, ownership transfer, deletion by the owner.
- Text messages with **replies**, **reactions**, **pinning**, in-place **editing** and soft **deletion** (moderators can delete others' messages).
- Media &amp; file attachments (image, video, audio, document) with server-side MIME validation and size limits.
- Stable cursor-based **history pagination** via `before_id` (keyset on `created_at, id`); chat list ordered by latest activity.

**Real-time**
- Live message delivery, typing indicators and read receipts; membership, role and chat-info changes are reflected instantly for everyone.
- Resilient connection: one-time WebSocket tickets, automatic reconnect with exponential backoff, catch-up of events missed while offline, and REST fallback when sending during a reconnect.
- **Presence**: online/offline status that correctly handles multiple tabs and multiple server processes.
- A single WebSocket connection per app instance, with automatic reconnect and keep-alive ping.

**Calls**
- 1-to-1 audio and video calls using **WebRTC**, with the full `offer` / `answer` / `ice_candidate` handshake tunneled through the same WebSocket as chat events.
- Incoming-call banner, and signalling restricted to users who actually share a chat.

**Auth**
- Sign-in with a **one-time code** sent to e-mail (by e-mail or by phone number), or with **username / password**; one-click **demo accounts**.
- Short-lived (1 h) JWT access tokens with **rotating refresh tokens** stored in Redis, revocable on logout; one-time **WebSocket tickets**.
- Single-flight token refresh on `401` (concurrent requests share one refresh, so token rotation never logs you out).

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
| **Backend** | FastAPI 0.115 · SQLAlchemy 2 (async) · Alembic · asyncpg · Redis 7 · python-jose · phonenumbers |
| **Frontend** | Next.js 14 (App Router) · React 18 · TypeScript · Zustand · Axios · Tailwind CSS |
| **Infrastructure** | Docker Compose · PostgreSQL 16 · Redis 7 · Adminer |
| **Testing** | pytest · pytest-asyncio (121 tests) · GitHub Actions |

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

The schema is managed by **Alembic** and migrations are applied automatically on startup
(guarded by a PostgreSQL advisory lock, so several workers can start at once). Databases
created by older versions (via `create_all`) are detected, brought up to date and stamped.

```bash
alembic revision --autogenerate -m "add something"   # after changing models
alembic upgrade head                                 # apply manually (optional)
```

**Docker image settings** (`backend/docker-entrypoint.sh`): the container runs as an
unprivileged user; `UVICORN_RELOAD=true` enables auto-reload (default in Compose, since the
source is mounted), `UVICORN_WORKERS=N` runs several processes in production, and
`FORWARDED_ALLOW_IPS` lists the reverse proxies trusted for `X-Forwarded-For`
(needed for per-IP rate limits behind nginx/traefik). `GET /health` is liveness,
`GET /health/ready` checks PostgreSQL and Redis.

</details>

<details>
<summary><b>Frontend</b></summary>

```bash
cd frontend
npm ci
npm run dev        # http://localhost:3000
```

Checks (the same ones CI runs, `.github/workflows/frontend.yml`):

```bash
npx tsc --noEmit && npx next lint --max-warnings 0 && npm run build
```

`NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_WS_URL` and the optional `NEXT_PUBLIC_TURN_*` variables are
baked into the client bundle **at build time** — in Docker they are build args
(see `docker-compose.yml`), so rebuild the image after changing them.

</details>


---

## 📡 API surface

REST (all under `/api/v1`, JWT bearer except where noted) plus one WebSocket.

<details>
<summary><b>REST</b></summary>

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/auth/send-code` | Send a one-time code (no auth) |
| `POST` | `/auth/verify` | Exchange the code for access + refresh tokens (no auth) |
| `POST` | `/auth/login-password` | Sign in with username / e-mail / phone + password (no auth) |
| `POST` | `/auth/register-password` | Register with username + password (no auth) |
| `POST` | `/auth/demo-login` | Sign in as a demo user: `alex`, `anna`, `guest` (no auth) |
| `POST` | `/auth/refresh` | Rotate tokens (no auth) |
| `POST` | `/auth/logout` | Revoke all tokens and open WebSockets |
| `POST` | `/auth/ws-ticket` | One-time 60-second WebSocket ticket |
| `GET` | `/users/me` | Current user profile |
| `PATCH` | `/users/me` | Update profile (username, display name, bio) |
| `POST` | `/users/me/email/send-code` | Send a code to a new e-mail |
| `POST` | `/users/me/email/verify` | Confirm the code and attach the e-mail |
| `POST` | `/users/me/avatar` | Upload an avatar |
| `GET` | `/users/search?q=` | Search users by name / username |
| `GET` | `/users/{user_id}` | Public profile |
| `GET` | `/chats` | My chats (last message, unread count), latest activity first |
| `POST` | `/chats` | Create a private / group / channel chat |
| `GET` | `/chats/{chat_id}` | Fetch a single chat |
| `PATCH` | `/chats/{chat_id}` | Rename / change description (`can_change_info`) |
| `DELETE` | `/chats/{chat_id}` | Delete a group / channel (owner) |
| `POST` / `DELETE` | `/chats/{chat_id}/avatar` | Set / remove the chat avatar (`can_change_info`) |
| `POST` | `/chats/{chat_id}/members/{user_id}` | Add a member (`can_manage_members`) |
| `DELETE` | `/chats/{chat_id}/members/{user_id}` | Remove a member, or leave |
| `PATCH` | `/chats/{chat_id}/members/{user_id}/role` | Change role, custom role, permissions; transfer ownership |
| `GET` / `POST` | `/chats/{chat_id}/roles` | List / create custom roles |
| `PATCH` / `DELETE` | `/chats/{chat_id}/roles/{role_id}` | Edit / delete a custom role |
| `POST` | `/chats/{chat_id}/read` | Mark the chat as read |
| `POST` / `DELETE` | `/chats/{chat_id}/pin[/{message_id}]` | Pin / unpin a message (`can_pin_messages`) |
| `GET` | `/chats/{chat_id}/messages?before_id=&limit=` | Cursor-paginated history |
| `POST` | `/chats/{chat_id}/messages` | Send a text message |
| `POST` | `/chats/{chat_id}/messages/upload` | Send an attachment |
| `PATCH` | `/chats/{chat_id}/messages/{id}` | Edit my message |
| `DELETE` | `/chats/{chat_id}/messages/{id}` | Delete a message (mine, or any with `can_delete_messages`) |
| `POST` | `/chats/{chat_id}/messages/{id}/reactions` | Toggle a reaction |

</details>

<details>
<summary><b>WebSocket</b> — <code>/ws?ticket=...</code></summary>

**Client → server:** `send_message`, `typing_start`, `typing_stop`, `read`, `reaction`,
`pin_message`, `call_offer`, `call_answer`, `ice_candidate`, `call_end`, `media_state`, `ping`.

**Server → client:** `new_message`, `message_edited`, `message_deleted`, `message_reaction`,
`chat_pinned_message`, `typing`, `read_receipt`, `member_added`, `member_removed`,
`member_role_changed`, `chat_roles_updated`, `chat_updated`, `chat_deleted`, `user_online`,
`call_offer`, `call_answer`, `ice_candidate`, `call_end`, `media_state`, `pong`, `error`.

The full protocol is documented in [`backend/app/ws/gateway.py`](backend/app/ws/gateway.py).

</details>

---

## 🗂 Project structure

<details>
<summary><b>Backend</b></summary>

```
backend/
├── alembic/             # migrations (baseline 0001 + future revisions)
├── docker-entrypoint.sh # non-root start, reload / workers / proxy settings
├── tests/               # unit tests + tests/integration (real server, Postgres, Redis)
└── app/
    ├── main.py          # app wiring, logging, security headers, health checks, /ws
    ├── core/
    │   ├── config.py      # pydantic settings + startup safety checks
    │   ├── database.py    # async engine, sessions, migrations on startup
    │   ├── redis.py       # async Redis client
    │   ├── security.py    # JWT issue/verify, password hashing
    │   ├── sessions.py    # session versions (token revocation)
    │   ├── rate_limit.py  # Redis fixed-window rate limiter
    │   └── storage.py     # uploads: safe extensions, size limits, image sniffing
    ├── models/          # SQLAlchemy: User, Chat, ChatMember, ChatRole, Message, MessageReaction
    ├── schemas/         # Pydantic request/response models with input limits
    ├── services/        # business logic (auth, chat, message), events fan-out, deps
    ├── api/             # REST routers
    └── ws/gateway.py    # WebSocket: delivery, presence, call signalling
```

</details>

<details>
<summary><b>Frontend</b></summary>

```
frontend/
├── app/
│   ├── (auth)/login/      # code / password / demo sign-in
│   └── (main)/page.tsx    # chat shell, search, modals
├── components/chat/       # ChatList, ChatWindow, ChatInfoModal, CallModal, ProfileModal, …
├── context/               # WebSocketContext
├── hooks/useWebSocket.ts  # single socket: tickets, backoff reconnect, catch-up, event → store
├── lib/api.ts             # Axios + single-flight 401 refresh
├── lib/permissions.ts     # chat permission rules mirrored from the backend (UI only)
├── store/useStore.ts      # Zustand (auth + chat state), cleared on logout
└── types/                 # shared TS types & WS event union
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
- **Input safety** — length limits on every user-supplied string, `ilike` search escapes `%` / `_` / `\`, malformed UUIDs and bad payloads return 4xx instead of 500.
- **Secrets & deployment** — the backend refuses to start with `DEBUG=False` and a default or short (< 32 chars) `SECRET_KEY`; `DEBUG` is off unless set explicitly. Compose doesn't publish Redis at all and binds Postgres / Adminer to `127.0.0.1`.
- **Demo login** (`alex` / `anna` / `guest`) is intentionally open so the app can be shown without signing up.

**Known trade-offs** (left intentionally, listed honestly):
- `/uploads` is served unauthenticated — safe here only because filenames are unguessable UUIDs. In production I'd front it with signed URLs / a CDN.
- `?token=` on the WebSocket is still accepted for backward compatibility until the frontend switches to tickets.

---

## 🧪 Testing

```bash
cd backend
pytest                       # unit tests — no database needed
```

**Integration tests** start a real server against PostgreSQL and Redis and exercise the API and
WebSocket end-to-end — auth flows, rate limits, permissions and role hierarchy, uploads,
pagination, real-time events, presence and call signalling:

```bash
createdb messenger_test
TEST_DATABASE_URL=postgresql+asyncpg://postgres:password@localhost:5432/messenger_test \
TEST_REDIS_URL=redis://localhost:6379/15 \
pytest
```

> The Redis database from `TEST_REDIS_URL` is flushed before every test — never point it at real data.

121 tests in total (80 unit + 41 integration). CI (`.github/workflows/backend.yml`) runs them all
on every push, plus `alembic check` to make sure every model change ships with a migration.

---

## 🗺 Roadmap / known limitations

- **Phone numbers at registration** aren't verified (that needs an SMS provider).
- **End-to-end encryption** — messages are stored server-side; true E2E would be a major next step.
- **Push notifications** for offline users (the FCM slot was anticipated in the original design).
- **Calls through strict NAT** need a TURN server — set `NEXT_PUBLIC_TURN_URLS` / `_USERNAME` / `_CREDENTIAL` (e.g. coturn); only public STUN is configured by default.

---

## 📄 License

Released under the [MIT License](LICENSE).

