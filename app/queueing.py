from __future__ import annotations

from redis import Redis

from app.contracts import DispatchRequest, MessageEvent


class RedisBus:
    def __init__(self, redis_url: str, event_queue: str, dispatch_queue: str):
        self.client = Redis.from_url(redis_url, decode_responses=True)
        self.event_queue = event_queue
        self.dispatch_queue = dispatch_queue

    def ping(self) -> bool:
        return bool(self.client.ping())

    def push_event(self, event: MessageEvent) -> None:
        self.client.lpush(self.event_queue, event.to_json())

    def pop_event(self, timeout_seconds: int = 1) -> MessageEvent | None:
        item = self.client.brpop(self.event_queue, timeout=timeout_seconds)
        if not item:
            return None
        return MessageEvent.from_json(item[1])

    def push_dispatch(self, request: DispatchRequest) -> None:
        self.client.lpush(self.dispatch_queue, request.to_json())

    def pop_dispatch(self, timeout_seconds: int = 1) -> DispatchRequest | None:
        item = self.client.brpop(self.dispatch_queue, timeout=timeout_seconds)
        if not item:
            return None
        return DispatchRequest.from_json(item[1])

    def queue_depths(self) -> dict[str, int]:
        return {
            "events": int(self.client.llen(self.event_queue)),
            "dispatch": int(self.client.llen(self.dispatch_queue)),
        }

