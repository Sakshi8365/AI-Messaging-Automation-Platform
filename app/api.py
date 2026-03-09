from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.config import load_settings
from app.queueing import RedisBus
from app.storage import StateStore

settings = load_settings()
app = FastAPI(title="WhatsApp Bot Control API", version="1.0.0")

store: StateStore | None = None
bus: RedisBus | None = None


def _store() -> StateStore:
    if store is None:
        raise RuntimeError("StateStore is not initialized")
    return store


def _bus() -> RedisBus:
    if bus is None:
        raise RuntimeError("RedisBus is not initialized")
    return bus


@app.on_event("startup")
def on_startup() -> None:
    global store
    global bus
    store = StateStore(settings.postgres_dsn)
    store.init_schema()
    bus = RedisBus(
        redis_url=settings.redis_url,
        event_queue=settings.redis_event_queue,
        dispatch_queue=settings.redis_dispatch_queue,
    )


@app.on_event("shutdown")
def on_shutdown() -> None:
    if store is not None:
        store.close()


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "postgres": _store().ping(),
        "redis": _bus().ping(),
    }


@app.get("/bot/status")
def bot_status() -> dict[str, object]:
    paused = _store().get_bot_paused()
    return {
        "paused": paused,
        "cooldown_seconds": settings.cooldown_seconds,
        "call_cooldown_seconds": settings.call_cooldown_seconds,
        "call_auto_reply_enabled": settings.enable_call_auto_reply,
        "tracked_chats": _store().tracked_chat_count(),
        "queue_depths": _bus().queue_depths(),
    }


@app.post("/bot/pause")
def pause_bot() -> JSONResponse:
    _store().set_bot_paused(True)
    return JSONResponse({"message": "Auto-reply is now paused."})


@app.post("/bot/resume")
def resume_bot() -> JSONResponse:
    _store().set_bot_paused(False)
    return JSONResponse({"message": "Auto-reply is now active."})
