# AI Messaging Automation Platform

Queue-based WhatsApp Web automation with a clean pipeline:
Listener → Queue → Processor → “AI” Response → Dispatcher.

> Note: This is not an official WhatsApp integration. It automates WhatsApp Web via Selenium.

## Highlights

- **Pipeline architecture**: decoupled stages with Redis queues for reliable processing.
- **Control plane**: FastAPI service for health + bot control (`pause`/`resume`/`status`).
- **Stateful + idempotent**: PostgreSQL-backed state to avoid duplicate replies and enforce cooldowns.
- **Pluggable “AI”**: rule-based responder today, clean interface for swapping in an LLM later.
- **Docker-first**: reproducible local stack with Selenium + Redis + Postgres.

## Architecture

```mermaid
flowchart TD
   W[WhatsApp Web] -->|Selenium| L[WhatsAppListener]
   L --> EQ[(Redis: event queue)]
   EQ --> P[MessageProcessor]
   P --> AI[AIResponseService]
   P --> DQ[(Redis: dispatch queue)]
   DQ --> D[ReplyDispatcher]
   D -->|Selenium| W
   API[FastAPI Control API] --> P
   P --> DB[(PostgreSQL state)]
   D --> DB
```

Services in `docker-compose.yml`:

- `automation`: Selenium worker running Listener + Dispatcher.
- `processor`: consumes events → produces replies.
- `api`: HTTP endpoints for status/pause/resume.
- `redis`: event + dispatch queues.
- `postgres`: bot + chat state.

## Quick Start (Docker Compose)

1. Create a local env file:

```bash
copy .env.example .env
```

2. In `.env`, set these to **exact WhatsApp chat titles**:

- `WATCH_CONTACTS`
- `ADMIN_CONTACTS`

3. Start the stack:

```bash
docker compose up --build
```

4. Open Selenium (optional):

- Selenium UI: `http://localhost:4444`
- noVNC: `http://localhost:7900`

5. Verify API:

```bash
curl http://localhost:8001/health
```

## API

- `GET /health`
- `GET /bot/status`
- `POST /bot/pause`
- `POST /bot/resume`

## Standalone Mode (No Docker)

If you prefer a single-machine script using a persistent Chrome profile:

```bash
pip install -r requirements.txt
python whatsapp_bot.py
```

The script stores session/profile data locally (see `chrome_profile/`). First run may require QR login.

## Repo Layout

- `app/`: Docker/Redis/Postgres pipeline implementation.
- `whatsapp_bot.py`: standalone script version (SQLite + local Chrome profile).

## Notes & Safety

- **Don’t commit personal session data**: `.env`, `chrome_profile/`, `selenium_profile/`, and local DB files are intentionally ignored by `.gitignore`.
- **Call auto-reply** is supported (Docker mode) via: `ENABLE_CALL_AUTO_REPLY`, `CALL_COOLDOWN_SECONDS`, `CALL_AUTO_REPLY`.
- Defaults in `docker-compose.yml` are for local dev (e.g., Postgres password); change them for any real deployment.
