# WhatsApp Bot (Selenium + FastAPI + Redis + PostgreSQL + Docker)

## Architecture

`WhatsAppListener -> Redis event queue -> MessageProcessor -> AIResponseService -> Redis dispatch queue -> ReplyDispatcher`

- `automation` service runs `WhatsAppListener` and `ReplyDispatcher` with Selenium.
- `processor` service consumes events and creates reply jobs.
- `api` service exposes control endpoints (`pause`, `resume`, `status`).
- `redis` is the queue bus.
- `postgres` stores bot/chat state.

## Quick Start

1. Copy `.env.example` to `.env`.
2. Set `WATCH_CONTACTS` and `ADMIN_CONTACTS` with exact WhatsApp chat titles.
3. Start stack:

```bash
docker compose up --build
```

4. Open Selenium UI (optional) at `http://localhost:4444`.
   For remote browser view, use noVNC at `http://localhost:7900`.
5. Check API health (default host port is `8001`):

```bash
curl http://localhost:8001/health
```

## API

- `GET /health`
- `GET /bot/status`
- `POST /bot/pause`
- `POST /bot/resume`

## Notes

- First run requires QR login on WhatsApp Web.
- Call auto-reply is supported with dedicated settings: `ENABLE_CALL_AUTO_REPLY`, `CALL_COOLDOWN_SECONDS`, `CALL_AUTO_REPLY`.
- AI response is currently rule-based (keyword + default reply).
