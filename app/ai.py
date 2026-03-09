from __future__ import annotations

from app.contracts import MessageEvent


class AIResponseService:
    def generate_reply(self, event: MessageEvent) -> str:
        raise NotImplementedError()


class RuleBasedAIResponseService(AIResponseService):
    def __init__(self, default_reply: str, keyword_replies: dict[str, str]):
        self.default_reply = default_reply
        self.keyword_replies = keyword_replies

    def generate_reply(self, event: MessageEvent) -> str:
        lowered = event.text.lower()
        for keyword, reply in self.keyword_replies.items():
            if keyword in lowered:
                return reply
        return self.default_reply

