from __future__ import annotations

import argparse
import logging

from app.config import Settings, load_settings


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


def run_api(settings: Settings) -> None:
    import uvicorn

    uvicorn.run("app.api:app", host=settings.api_host, port=settings.api_port, reload=False)


def run_processor(settings: Settings) -> None:
    from app.ai import RuleBasedAIResponseService
    from app.processor import MessageProcessor
    from app.queueing import RedisBus
    from app.storage import StateStore

    store = StateStore(settings.postgres_dsn)
    bus = RedisBus(
        redis_url=settings.redis_url,
        event_queue=settings.redis_event_queue,
        dispatch_queue=settings.redis_dispatch_queue,
    )
    store.init_schema()
    ai_service = RuleBasedAIResponseService(
        default_reply=settings.default_reply,
        keyword_replies=settings.keyword_replies,
    )
    processor = MessageProcessor(
        store=store,
        bus=bus,
        ai_service=ai_service,
        settings=settings,
    )
    try:
        processor.run_forever()
    finally:
        store.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="WhatsApp bot runtime")
    parser.add_argument(
        "mode",
        choices=["api", "processor", "automation"],
        help="Process mode to run",
    )
    args = parser.parse_args()
    settings = load_settings()

    if args.mode == "api":
        run_api(settings)
        return 0
    if args.mode == "processor":
        run_processor(settings)
        return 0
    if args.mode == "automation":
        from app.automation import run_automation_worker

        run_automation_worker(settings)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
