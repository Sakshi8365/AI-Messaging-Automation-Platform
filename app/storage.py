from __future__ import annotations

from dataclasses import dataclass

from psycopg_pool import ConnectionPool


@dataclass
class ChatState:
    last_seen_signature: str | None
    last_reply_ts: float
    last_call_reply_ts: float


class StateStore:
    def __init__(self, postgres_dsn: str):
        self.pool = ConnectionPool(conninfo=postgres_dsn, min_size=1, max_size=8)

    def close(self) -> None:
        self.pool.close()

    def ping(self) -> bool:
        with self.pool.connection() as conn:
            conn.execute("SELECT 1")
            return True

    def init_schema(self) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_state (
                    chat_name TEXT PRIMARY KEY,
                    last_seen_signature TEXT,
                    last_reply_ts DOUBLE PRECISION NOT NULL DEFAULT 0,
                    last_call_reply_ts DOUBLE PRECISION NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                ALTER TABLE chat_state
                ADD COLUMN IF NOT EXISTS last_call_reply_ts DOUBLE PRECISION NOT NULL DEFAULT 0
                """
            )

    def get_bot_paused(self) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute(
                "SELECT value FROM bot_state WHERE key = 'paused'"
            ).fetchone()
        return bool(row and row[0] == "1")

    def set_bot_paused(self, paused: bool) -> None:
        value = "1" if paused else "0"
        with self.pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO bot_state(key, value) VALUES ('paused', %s)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """,
                (value,),
            )

    def ensure_chat_row(self, chat_name: str) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                """
                INSERT INTO chat_state(chat_name, last_seen_signature, last_reply_ts, last_call_reply_ts)
                VALUES (%s, NULL, 0, 0)
                ON CONFLICT (chat_name) DO NOTHING
                """,
                (chat_name,),
            )

    def get_chat_state(self, chat_name: str) -> ChatState:
        self.ensure_chat_row(chat_name)
        with self.pool.connection() as conn:
            row = conn.execute(
                """
                SELECT last_seen_signature, last_reply_ts, last_call_reply_ts
                FROM chat_state
                WHERE chat_name = %s
                """,
                (chat_name,),
            ).fetchone()
        return ChatState(
            last_seen_signature=row[0] if row else None,
            last_reply_ts=float(row[1]) if row else 0.0,
            last_call_reply_ts=float(row[2]) if row else 0.0,
        )

    def set_last_seen(self, chat_name: str, signature: str) -> None:
        self.ensure_chat_row(chat_name)
        with self.pool.connection() as conn:
            conn.execute(
                """
                UPDATE chat_state
                SET last_seen_signature = %s
                WHERE chat_name = %s
                """,
                (signature, chat_name),
            )

    def set_last_reply(self, chat_name: str, timestamp: float) -> None:
        self.ensure_chat_row(chat_name)
        with self.pool.connection() as conn:
            conn.execute(
                """
                UPDATE chat_state
                SET last_reply_ts = %s
                WHERE chat_name = %s
                """,
                (timestamp, chat_name),
            )

    def set_last_call_reply(self, chat_name: str, timestamp: float) -> None:
        self.ensure_chat_row(chat_name)
        with self.pool.connection() as conn:
            conn.execute(
                """
                UPDATE chat_state
                SET last_call_reply_ts = %s
                WHERE chat_name = %s
                """,
                (timestamp, chat_name),
            )

    def tracked_chat_count(self) -> int:
        with self.pool.connection() as conn:
            row = conn.execute("SELECT COUNT(*) FROM chat_state").fetchone()
        return int(row[0] if row else 0)
