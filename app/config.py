from __future__ import annotations

from dataclasses import dataclass
import os


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    return int(value)


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    return float(value)


def _csv_set(value: str | None, fallback: set[str]) -> set[str]:
    if not value:
        return fallback
    parsed = {item.strip() for item in value.split(",") if item.strip()}
    return parsed or fallback


@dataclass(frozen=True)
class Settings:
    api_host: str
    api_port: int
    postgres_dsn: str
    redis_url: str
    redis_event_queue: str
    redis_dispatch_queue: str
    selenium_remote_url: str | None
    chrome_profile_dir: str
    wait_timeout_seconds: int
    poll_interval_seconds: float
    cooldown_seconds: int
    call_cooldown_seconds: int
    watch_probe_interval_seconds: int
    open_retry_backoff_seconds: int
    open_stick_seconds: int
    max_dispatch_per_tick: int
    dispatch_retry_seconds: int
    dispatch_max_attempts: int
    use_search_fallback: bool
    always_scan_watched_contacts: bool
    keep_browser_open: bool
    webdriver_start_retries: int
    webdriver_start_retry_delay_seconds: int
    watch_contacts: set[str]
    admin_contacts: set[str]
    default_reply: str
    call_auto_reply: str
    enable_call_auto_reply: bool
    call_match_terms: tuple[str, ...]
    keyword_replies: dict[str, str]


def load_settings() -> Settings:
    default_contact = {"My Jio Number"}
    return Settings(
        api_host=os.getenv("API_HOST", "0.0.0.0"),
        api_port=_env_int("API_PORT", 8000),
        postgres_dsn=os.getenv(
            "POSTGRES_DSN",
            "postgresql://postgres:postgres@localhost:5432/whatsapp_bot",
        ),
        redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        redis_event_queue=os.getenv("REDIS_EVENT_QUEUE", "wa:events"),
        redis_dispatch_queue=os.getenv("REDIS_DISPATCH_QUEUE", "wa:dispatch"),
        selenium_remote_url=os.getenv("SELENIUM_REMOTE_URL"),
        chrome_profile_dir=os.getenv("CHROME_PROFILE_DIR", "./chrome_profile"),
        wait_timeout_seconds=_env_int("WAIT_TIMEOUT_SECONDS", 120),
        poll_interval_seconds=_env_float("POLL_INTERVAL_SECONDS", 1.0),
        cooldown_seconds=_env_int("COOLDOWN_SECONDS", 30),
        call_cooldown_seconds=_env_int("CALL_COOLDOWN_SECONDS", 180),
        watch_probe_interval_seconds=_env_int("WATCH_PROBE_INTERVAL_SECONDS", 10),
        open_retry_backoff_seconds=_env_int("OPEN_RETRY_BACKOFF_SECONDS", 20),
        open_stick_seconds=_env_int("OPEN_STICK_SECONDS", 15),
        max_dispatch_per_tick=_env_int("MAX_DISPATCH_PER_TICK", 25),
        dispatch_retry_seconds=_env_int("DISPATCH_RETRY_SECONDS", 5),
        dispatch_max_attempts=_env_int("DISPATCH_MAX_ATTEMPTS", 3),
        use_search_fallback=_env_bool("USE_SEARCH_FALLBACK", True),
        always_scan_watched_contacts=_env_bool("ALWAYS_SCAN_WATCHED_CONTACTS", True),
        keep_browser_open=_env_bool("KEEP_BROWSER_OPEN", False),
        webdriver_start_retries=_env_int("WEBDRIVER_START_RETRIES", 3),
        webdriver_start_retry_delay_seconds=_env_int(
            "WEBDRIVER_START_RETRY_DELAY_SECONDS", 4
        ),
        watch_contacts=_csv_set(os.getenv("WATCH_CONTACTS"), default_contact),
        admin_contacts=_csv_set(os.getenv("ADMIN_CONTACTS"), default_contact),
        default_reply=os.getenv(
            "DEFAULT_REPLY", "I am away right now. I will reply as soon as possible."
        ),
        call_auto_reply=os.getenv(
            "CALL_AUTO_REPLY",
            "I noticed your call. I am unavailable right now and will call or text you soon.",
        ),
        enable_call_auto_reply=_env_bool("ENABLE_CALL_AUTO_REPLY", True),
        call_match_terms=(
            "incoming voice call",
            "incoming video call",
            "missed voice call",
            "missed video call",
            "missed call",
            "voice call",
            "video call",
            "is calling",
        ),
        keyword_replies={
            "urgent": "I saw your urgent message. I am away from phone but will check soon.",
            "call": "I am away at the moment. If this is urgent, please call again in 5 minutes.",
            "emergency": "I am currently unavailable. If this is an emergency, please contact family directly.",
            "where": "I am currently away and may reply late.",
        },
    )
