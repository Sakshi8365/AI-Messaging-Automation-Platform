from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import time


@dataclass
class MessageEvent:
    chat_title: str
    text: str
    signature: str
    received_ts: float
    event_type: str = "message"

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=True)

    @classmethod
    def from_json(cls, payload: str) -> "MessageEvent":
        data = json.loads(payload)
        return cls(
            chat_title=str(data["chat_title"]),
            text=str(data["text"]),
            signature=str(data["signature"]),
            received_ts=float(data.get("received_ts", time.time())),
            event_type=str(data.get("event_type", "message")),
        )


@dataclass
class DispatchRequest:
    chat_title: str
    reply_text: str
    reason: str
    attempt: int = 1

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=True)

    @classmethod
    def from_json(cls, payload: str) -> "DispatchRequest":
        data = json.loads(payload)
        return cls(
            chat_title=str(data["chat_title"]),
            reply_text=str(data["reply_text"]),
            reason=str(data["reason"]),
            attempt=int(data.get("attempt", 1)),
        )
