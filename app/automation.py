from __future__ import annotations

import logging
import time

from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from app.config import Settings
from app.queueing import RedisBus
from app.storage import StateStore
from app.whatsapp_web import ReplyDispatcher, WhatsAppListener, start_driver

logger = logging.getLogger(__name__)


def run_automation_worker(settings: Settings) -> None:
    store = StateStore(settings.postgres_dsn)
    bus = RedisBus(
        redis_url=settings.redis_url,
        event_queue=settings.redis_event_queue,
        dispatch_queue=settings.redis_dispatch_queue,
    )
    store.init_schema()

    driver = None
    try:
        driver = start_driver(settings)
        driver.get("https://web.whatsapp.com")
        logger.info("Scan QR code if this is the first run for this browser profile.")

        wait = WebDriverWait(driver, settings.wait_timeout_seconds)
        wait.until(
            EC.element_to_be_clickable(
                (By.XPATH, '//div[@id="side"]//div[@role="textbox"][@contenteditable="true"]')
            )
        )
        logger.info("WhatsApp loaded and ready.")
        logger.info(
            "Automation worker started. Poll=%ss cooldown=%ss watched=%s",
            settings.poll_interval_seconds,
            settings.cooldown_seconds,
            ", ".join(sorted(settings.watch_contacts)),
        )

        listener = WhatsAppListener(
            driver=driver,
            wait=wait,
            store=store,
            bus=bus,
            settings=settings,
        )
        dispatcher = ReplyDispatcher(
            driver=driver,
            wait=wait,
            store=store,
            bus=bus,
            settings=settings,
        )

        tick = 0
        while True:
            listener.poll_once()
            dispatcher.dispatch_available(max_items=settings.max_dispatch_per_tick)
            tick += 1
            if tick % 30 == 0:
                logger.info(
                    "Queue health | events=%s dispatch=%s delayed_retries=%s",
                    bus.queue_depths()["events"],
                    bus.queue_depths()["dispatch"],
                    len(dispatcher.delayed_retries),
                )
            time.sleep(settings.poll_interval_seconds)
    finally:
        store.close()
        if driver is not None and not settings.keep_browser_open:
            driver.quit()
            logger.info("Browser closed.")

