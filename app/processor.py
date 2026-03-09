from __future__ import annotations

import logging
import time

from app.ai import AIResponseService
from app.config import Settings
from app.contracts import DispatchRequest, MessageEvent
from app.queueing import RedisBus
from app.storage import StateStore

logger = logging.getLogger(__name__)


def parse_command(text: str) -> str | None:
    normalized = text.strip().lower()
    if normalized.startswith("#pause"):
        return "pause"
    if normalized.startswith("#resume"):
        return "resume"
    if normalized.startswith("#status"):
        return "status"
    return None


class MessageProcessor:
    def __init__(
        self,
        store: StateStore,
        bus: RedisBus,
        ai_service: AIResponseService,
        settings: Settings,
    ):
        self.store = store
        self.bus = bus
        self.ai_service = ai_service
        self.settings = settings

    def _run_command(self, command: str) -> str:
        if command == "pause":
            self.store.set_bot_paused(True)
            return "Auto-reply is now paused."
        if command == "resume":
            self.store.set_bot_paused(False)
            return "Auto-reply is now active."
        if command == "status":
            paused = self.store.get_bot_paused()
            status = "paused" if paused else "active"
            return (
                f"Bot status: {status}. "
                f"Cooldown: {self.settings.cooldown_seconds}s. "
                f"Tracked chats: {self.store.tracked_chat_count()}."
            )
        return "Unknown command. Use #pause, #resume, #status."

    def _enqueue_dispatch(self, chat_title: str, reply_text: str, reason: str) -> None:
        request = DispatchRequest(chat_title=chat_title, reply_text=reply_text, reason=reason)
        self.bus.push_dispatch(request)

    def process_event(self, event: MessageEvent) -> None:
        if event.event_type == "call":
            self._process_call_event(event)
            return

        command = parse_command(event.text)
        if command:
            if event.chat_title in self.settings.admin_contacts:
                response = self._run_command(command)
                self._enqueue_dispatch(event.chat_title, response, f"command:{command}")
                logger.info("Command '%s' accepted from %s", command, event.chat_title)
            else:
                logger.info("Ignored command from non-admin chat: %s", event.chat_title)
            return

        if self.store.get_bot_paused():
            logger.info("Bot paused; skipped message from %s", event.chat_title)
            return

        state = self.store.get_chat_state(event.chat_title)
        now = time.time()
        if now - state.last_reply_ts < self.settings.cooldown_seconds:
            logger.info("Cooldown active for %s; skipped auto-reply", event.chat_title)
            return

        reply = self.ai_service.generate_reply(event)
        self._enqueue_dispatch(event.chat_title, reply, "auto-reply")

    def _process_call_event(self, event: MessageEvent) -> None:
        if not self.settings.enable_call_auto_reply:
            return
        if self.store.get_bot_paused():
            logger.info("Bot paused; skipped call event from %s", event.chat_title)
            return
        state = self.store.get_chat_state(event.chat_title)
        now = time.time()
        if now - state.last_call_reply_ts < self.settings.call_cooldown_seconds:
            logger.info("Call cooldown active for %s; skipped call auto-reply", event.chat_title)
            return
        self._enqueue_dispatch(
            event.chat_title,
            self.settings.call_auto_reply,
            "call-auto-reply",
        )

    def run_forever(self) -> None:
        logger.info("Processor worker started.")
        while True:
            event = self.bus.pop_event(timeout_seconds=1)
            if event is None:
                continue
            self.process_event(event)
