from pathlib import Path
from dataclasses import dataclass
import logging
import platform
from queue import Empty, Full, Queue
import sqlite3
import subprocess
import tempfile
import time

from selenium import webdriver
from selenium.common.exceptions import SessionNotCreatedException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.chrome.options import Options

# config
WAIT_TIMEOUT_SECONDS = 120
POLL_INTERVAL_SECONDS = 1
COOLDOWN_SECONDS = 30
OPEN_RETRY_BACKOFF_SECONDS = 20
OPEN_STICK_SECONDS = 15
USE_SEARCH_FALLBACK = True
ALWAYS_SCAN_WATCHED_CONTACTS = True
WATCH_PROBE_INTERVAL_SECONDS = 10
KEEP_BROWSER_OPEN = False
CHROME_START_RETRIES = 3
CHROME_START_RETRY_DELAY_SECONDS = 4
EVENT_QUEUE_MAXSIZE = 256
DISPATCH_QUEUE_MAXSIZE = 256
MAX_EVENTS_PER_TICK = 25
MAX_DISPATCH_PER_TICK = 25
DISPATCH_RETRY_SECONDS = 5
DISPATCH_MAX_ATTEMPTS = 3
AUTO_KILL_STALE_CHROMEDRIVER = True
AUTO_CLOSE_CHROME_BEFORE_START = True
ALLOW_FALLBACK_PROFILE = False
ALLOW_TEMP_PROFILE = False
SESSION_DIR = Path(__file__).parent / "chrome_profile"
FALLBACK_SESSION_DIR = Path(__file__).parent / "selenium_profile"
DB_PATH = Path(__file__).parent / "bot_state.db"
WATCH_CONTACTS = {
    "My Jio Number",
}

# Contacts allowed to send bot commands.
# Commands: #pause, #resume, #status
ADMIN_CONTACTS = {
    "My Jio Number",
}

DEFAULT_REPLY = "I am away right now. I will reply as soon as possible."
KEYWORD_REPLIES = {
    "urgent": "I saw your urgent message. I am away from phone but will check soon.",
    "call": "I am away at the moment. If this is urgent, please call again in 5 minutes.",
    "emergency": "I am currently unavailable. If this is an emergency, please contact family directly.",
    "where": "I am currently away and may reply late.",
}

# logging setup
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger(__name__)


def init_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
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
            last_reply_ts REAL NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()
    return conn


def get_bot_paused(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM bot_state WHERE key = 'paused'").fetchone()
    return bool(row and row["value"] == "1")


def set_bot_paused(conn: sqlite3.Connection, paused: bool) -> None:
    conn.execute(
        """
        INSERT INTO bot_state(key, value) VALUES('paused', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        ("1" if paused else "0",),
    )
    conn.commit()


def ensure_chat_row(conn: sqlite3.Connection, chat_name: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO chat_state(chat_name, last_seen_signature, last_reply_ts) VALUES(?, NULL, 0)",
        (chat_name,),
    )
    conn.commit()


def get_chat_state(conn: sqlite3.Connection, chat_name: str):
    ensure_chat_row(conn, chat_name)
    return conn.execute(
        "SELECT last_seen_signature, last_reply_ts FROM chat_state WHERE chat_name = ?",
        (chat_name,),
    ).fetchone()


def set_last_seen(conn: sqlite3.Connection, chat_name: str, signature: str) -> None:
    ensure_chat_row(conn, chat_name)
    conn.execute(
        "UPDATE chat_state SET last_seen_signature = ? WHERE chat_name = ?",
        (signature, chat_name),
    )
    conn.commit()


def set_last_reply(conn: sqlite3.Connection, chat_name: str, timestamp: float) -> None:
    ensure_chat_row(conn, chat_name)
    conn.execute(
        "UPDATE chat_state SET last_reply_ts = ? WHERE chat_name = ?",
        (timestamp, chat_name),
    )
    conn.commit()


def tracked_chat_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS count FROM chat_state").fetchone()
    return int(row["count"])


def remove_stale_profile_locks(profile_dir: Path) -> None:
    for filename in ("SingletonLock", "SingletonCookie", "SingletonSocket", "DevToolsActivePort"):
        file_path = profile_dir / filename
        if file_path.exists():
            try:
                file_path.unlink()
                logger.info("Removed stale profile file: %s", filename)
            except OSError:
                logger.warning("Could not remove profile file: %s", filename)


def build_chrome_options(profile_dir: Path) -> Options:
    options = Options()
    if KEEP_BROWSER_OPEN:
        options.add_experimental_option("detach", True)
    options.add_argument(f"--user-data-dir={profile_dir}")
    options.add_argument("--no-first-run")
    options.add_argument("--no-default-browser-check")
    # Keep startup args minimal for better compatibility with persistent profiles.
    options.add_argument("--remote-debugging-port=0")
    return options


def cleanup_stale_chromedriver_processes() -> None:
    if not AUTO_KILL_STALE_CHROMEDRIVER:
        return
    if platform.system().lower() != "windows":
        return

    # Kill only chromedriver leftovers, not user Chrome windows.
    result = subprocess.run(
        ["taskkill", "/F", "/IM", "chromedriver.exe", "/T"],
        capture_output=True,
        text=True,
    )
    combined = f"{result.stdout}\n{result.stderr}".lower()
    if result.returncode == 0:
        logger.info("Stopped stale chromedriver.exe processes before startup.")
        return
    if "not found" in combined or "no running instance" in combined:
        return
    logger.warning("Could not cleanup chromedriver.exe: %s", combined.strip())


def cleanup_running_chrome_processes() -> None:
    if not AUTO_CLOSE_CHROME_BEFORE_START:
        return
    if platform.system().lower() != "windows":
        return

    # If regular Chrome is already running with this profile, Selenium may fail to start.
    result = subprocess.run(
        ["taskkill", "/F", "/IM", "chrome.exe", "/T"],
        capture_output=True,
        text=True,
    )
    combined = f"{result.stdout}\n{result.stderr}".lower()
    if result.returncode == 0:
        logger.info("Closed running chrome.exe processes before bot startup.")
        return
    if "not found" in combined or "no running instance" in combined:
        return
    logger.warning("Could not cleanup chrome.exe: %s", combined.strip())


def start_driver_with_profile(profile_dir: Path):
    last_error = None
    for attempt in range(1, CHROME_START_RETRIES + 1):
        remove_stale_profile_locks(profile_dir)
        options = build_chrome_options(profile_dir)
        try:
            return webdriver.Chrome(options=options)
        except SessionNotCreatedException as exc:
            last_error = exc
            if attempt < CHROME_START_RETRIES:
                logger.warning(
                    "Chrome start failed for profile %s (attempt %s/%s). Retrying in %ss.",
                    profile_dir,
                    attempt,
                    CHROME_START_RETRIES,
                    CHROME_START_RETRY_DELAY_SECONDS,
                )
                time.sleep(CHROME_START_RETRY_DELAY_SECONDS)
    raise last_error


def choose_reply(incoming_text: str) -> str:
    lowered = incoming_text.lower()
    for keyword, reply in KEYWORD_REPLIES.items():
        if keyword in lowered:
            return reply
    return DEFAULT_REPLY


def parse_command(text: str):
    value = text.strip().lower()
    if value.startswith("#pause"):
        return "pause"
    if value.startswith("#resume"):
        return "resume"
    if value.startswith("#status"):
        return "status"
    return None


def run_command(command: str, conn: sqlite3.Connection) -> str:
    if command == "pause":
        set_bot_paused(conn, True)
        return "Auto-reply is now paused."
    if command == "resume":
        set_bot_paused(conn, False)
        return "Auto-reply is now active."
    if command == "status":
        paused = get_bot_paused(conn)
        status = "paused" if paused else "active"
        return (
            f"Bot status: {status}. "
            f"Cooldown: {COOLDOWN_SECONDS}s. "
            f"Tracked chats: {tracked_chat_count(conn)}."
        )
    return "Unknown command. Use #pause, #resume, #status."


def send_message(wait: WebDriverWait, text: str) -> None:
    message_box = wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, '//footer//div[@role="textbox"][@contenteditable="true"]')
        )
    )
    message_box.click()
    message_box.send_keys(text)
    message_box.send_keys(Keys.ENTER)


def get_latest_incoming(driver: webdriver.Chrome):
    script = """
        const incoming = Array.from(document.querySelectorAll('div.message-in'));
        for (let i = incoming.length - 1; i >= 0; i--) {
            const msg = incoming[i];
            const copyable = msg.querySelector('[data-pre-plain-text]');
            let text = '';

            const selectable = msg.querySelector('span.selectable-text');
            if (selectable) {
                text = (selectable.innerText || selectable.textContent || '').trim();
            }

            if (!text) {
                const spans = Array.from(msg.querySelectorAll('span'))
                    .map((node) => (node.innerText || node.textContent || '').trim())
                    .filter(Boolean);
                if (spans.length) text = spans[spans.length - 1];
            }

            if (!text) continue;

            const dataId =
                msg.getAttribute('data-id') ||
                (copyable ? copyable.getAttribute('data-id') : '') ||
                '';
            const plain =
                msg.getAttribute('data-pre-plain-text') ||
                (copyable ? copyable.getAttribute('data-pre-plain-text') : '') ||
                '';
            const signature = `${dataId}|${plain}|${text}`;
            return { text, signature };
        }
        return null;
    """
    return driver.execute_script(script)


def get_unread_chat_titles(driver: webdriver.Chrome):
    script = """
        const rows = Array.from(document.querySelectorAll('#pane-side div[role="listitem"]'));
        const titles = [];

        for (const row of rows) {
            const titleNode = row.querySelector('span[title]');
            if (!titleNode) continue;
            const title = titleNode.getAttribute('title');
            if (!title) continue;

            let unread = false;
            if (row.querySelector('span[aria-label*=" unread message"]')) unread = true;
            if (row.querySelector('span[aria-label*=" unread messages"]')) unread = true;
            if (row.querySelector('div[aria-label*=" unread message"]')) unread = true;
            if (row.querySelector('div[aria-label*=" unread messages"]')) unread = true;
            if (row.querySelector('span[data-testid="icon-unread-count"]')) unread = true;

            if (unread) titles.push(title);
        }

        return [...new Set(titles)];
    """
    return driver.execute_script(script) or []


def get_visible_sidebar_titles(driver: webdriver.Chrome):
    script = """
        const rows = Array.from(document.querySelectorAll('#pane-side div[role="listitem"]'));
        const titles = rows
            .map((row) => {
                const titleNode = row.querySelector('span[title]');
                return titleNode ? titleNode.getAttribute('title') : '';
            })
            .filter(Boolean);
        return [...new Set(titles)].slice(0, 8);
    """
    return driver.execute_script(script) or []


def unique_in_order(values):
    seen = set()
    ordered = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def click_chat_in_sidebar(driver: webdriver.Chrome, chat_title: str) -> bool:
    script = """
        const target = arguments[0];
        const norm = (s) => (s || '').trim().replace(/\\s+/g, ' ').toLowerCase();
        const targetNorm = norm(target);
        const rows = Array.from(document.querySelectorAll('#pane-side div[role="listitem"]'));
        for (const row of rows) {
            const titleNode = row.querySelector('span[title]');
            if (!titleNode) continue;
            const title = titleNode.getAttribute('title') || '';
            const titleNorm = norm(title);
            if (
                title === target ||
                titleNorm === targetNorm ||
                titleNorm.includes(targetNorm) ||
                targetNorm.includes(titleNorm)
            ) {
                row.click();
                return true;
            }
        }
        return false;
    """
    return bool(driver.execute_script(script, chat_title))


def click_first_sidebar_chat(driver: webdriver.Chrome) -> bool:
    script = """
        const firstRow = document.querySelector('#pane-side div[role="listitem"]');
        if (!firstRow) return false;
        firstRow.click();
        return true;
    """
    return bool(driver.execute_script(script))


def get_active_chat_title(driver: webdriver.Chrome):
    script = """
        const selectedRow = document.querySelector(
            '#pane-side div[role="listitem"][aria-selected="true"] span[title]'
        );
        if (selectedRow) {
            const t = selectedRow.getAttribute('title');
            if (t) return t;
        }

        const withTitle =
            document.querySelector('header span[title]') ||
            document.querySelector('header div[title]');
        if (withTitle) {
            const t = withTitle.getAttribute('title');
            if (t) return t;
        }

        const textNodes = Array.from(document.querySelectorAll('header span[dir="auto"]'));
        for (const node of textNodes) {
            const t = (node.textContent || '').trim();
            if (t) return t;
        }
        return null;
    """
    return driver.execute_script(script)


def same_chat_title(left: str, right: str) -> bool:
    if not left or not right:
        return False
    left_norm = " ".join(left.strip().lower().split())
    right_norm = " ".join(right.strip().lower().split())
    return (
        left_norm == right_norm
        or left_norm in right_norm
        or right_norm in left_norm
    )


def clear_search_box(wait: WebDriverWait) -> None:
    try:
        search_box = wait.until(
            EC.element_to_be_clickable(
                (By.XPATH, '//div[@id="side"]//div[@role="textbox"][@contenteditable="true"]')
            )
        )
        search_box.click()
        search_box.send_keys(Keys.CONTROL, "a")
        search_box.send_keys(Keys.BACKSPACE)
    except TimeoutException:
        return


def open_chat(wait: WebDriverWait, driver: webdriver.Chrome, chat_title: str) -> bool:
    active_title = get_active_chat_title(driver)
    if same_chat_title(active_title, chat_title):
        return True

    if click_chat_in_sidebar(driver, chat_title):
        return True

    if not USE_SEARCH_FALLBACK:
        return False

    try:
        search_box = wait.until(
            EC.element_to_be_clickable(
                (By.XPATH, '//div[@id="side"]//div[@role="textbox"][@contenteditable="true"]')
            )
        )
        search_box.click()
        search_box.send_keys(Keys.CONTROL, "a")
        search_box.send_keys(Keys.BACKSPACE)
        time.sleep(0.3)
        search_box.send_keys(chat_title)
        time.sleep(0.8)
        for _ in range(10):
            if click_chat_in_sidebar(driver, chat_title):
                clear_search_box(wait)
                return True
            time.sleep(0.2)

        # Fallback 1: keyboard open first matched result.
        search_box.send_keys(Keys.ARROW_DOWN)
        time.sleep(0.2)
        search_box.send_keys(Keys.ENTER)
        time.sleep(0.8)
        active_title = get_active_chat_title(driver)
        if active_title:
            clear_search_box(wait)
            return True

        # Fallback 2: direct click first visible row from search result list.
        if click_first_sidebar_chat(driver):
            time.sleep(0.8)
            active_title = get_active_chat_title(driver)
            if active_title:
                clear_search_box(wait)
                return True
        return False
    except TimeoutException:
        return False


def build_candidates(
    unread_titles,
    current_active_title: str,
    watch_contacts,
    admin_contacts,
    always_scan_watched_contacts: bool,
    watch_probe_after,
    now: float,
    watch_probe_interval_seconds: float,
):
    candidates = unique_in_order(
        [*unread_titles, *([current_active_title] if current_active_title else [])]
    )
    if not always_scan_watched_contacts:
        return candidates

    watched_and_admin = sorted(watch_contacts | admin_contacts)
    for chat_title in watched_and_admin:
        if current_active_title and same_chat_title(current_active_title, chat_title):
            candidates.append(chat_title)
            continue
        probe_at = watch_probe_after.get(chat_title, 0.0)
        if now >= probe_at:
            candidates.append(chat_title)
            watch_probe_after[chat_title] = now + watch_probe_interval_seconds

    return unique_in_order(candidates)


@dataclass
class MessageEvent:
    chat_title: str
    text: str
    signature: str
    received_ts: float


@dataclass
class DispatchRequest:
    chat_title: str
    reply_text: str
    reason: str
    attempt: int = 1


class AIResponseService:
    def generate_reply(self, event: MessageEvent) -> str:
        raise NotImplementedError()


class RuleBasedAIResponseService(AIResponseService):
    def generate_reply(self, event: MessageEvent) -> str:
        return choose_reply(event.text)


class WhatsAppListener:
    def __init__(self, driver, wait, conn: sqlite3.Connection, event_queue: Queue):
        self.driver = driver
        self.wait = wait
        self.conn = conn
        self.event_queue = event_queue
        self.idle_counter = 0
        self.open_retry_after = {}
        self.open_stick_until = {}
        self.watch_probe_after = {}

    def poll_once(self) -> None:
        unread_titles = get_unread_chat_titles(self.driver)
        current_active_title = get_active_chat_title(self.driver) or ""
        now = time.time()
        candidates = build_candidates(
            unread_titles=unread_titles,
            current_active_title=current_active_title,
            watch_contacts=WATCH_CONTACTS,
            admin_contacts=ADMIN_CONTACTS,
            always_scan_watched_contacts=ALWAYS_SCAN_WATCHED_CONTACTS,
            watch_probe_after=self.watch_probe_after,
            now=now,
            watch_probe_interval_seconds=WATCH_PROBE_INTERVAL_SECONDS,
        )

        if unread_titles:
            logger.info("Unread chats found: %s", ", ".join(unread_titles))
        elif self.idle_counter % 15 == 0:
            logger.info("No unread badges detected.")
        self.idle_counter += 1

        for chat_title in candidates:
            now = time.time()
            retry_at = self.open_retry_after.get(chat_title, 0.0)
            if now < retry_at:
                continue

            is_active = same_chat_title(current_active_title, chat_title)
            sticky_until = self.open_stick_until.get(chat_title, 0.0)
            if (not is_active) and (chat_title not in unread_titles) and (now < sticky_until):
                continue

            if not is_active and not open_chat(self.wait, self.driver, chat_title):
                nearby_titles = get_visible_sidebar_titles(self.driver)
                logger.warning(
                    "Could not open chat: %s (check exact contact/group name in WATCH_CONTACTS/ADMIN_CONTACTS). Visible titles: %s",
                    chat_title,
                    ", ".join(nearby_titles) if nearby_titles else "<none>",
                )
                self.open_retry_after[chat_title] = now + OPEN_RETRY_BACKOFF_SECONDS
                continue

            if not is_active:
                current_active_title = get_active_chat_title(self.driver) or chat_title
            self.open_stick_until[chat_title] = now + OPEN_STICK_SECONDS
            self.open_retry_after[chat_title] = 0.0

            time.sleep(0.8)
            incoming = get_latest_incoming(self.driver)
            if not incoming:
                continue

            text = incoming["text"]
            signature = incoming["signature"]
            state = get_chat_state(self.conn, chat_title)
            if signature == state["last_seen_signature"]:
                continue

            event = MessageEvent(
                chat_title=chat_title,
                text=text,
                signature=signature,
                received_ts=time.time(),
            )
            try:
                self.event_queue.put_nowait(event)
            except Full:
                logger.warning("Event queue full; dropping event from %s", chat_title)
                continue

            # Mark message after enqueue so listener retries if queue is saturated.
            set_last_seen(self.conn, chat_title, signature)


class MessageProcessor:
    def __init__(
        self,
        conn: sqlite3.Connection,
        event_queue: Queue,
        dispatch_queue: Queue,
        ai_service: AIResponseService,
    ):
        self.conn = conn
        self.event_queue = event_queue
        self.dispatch_queue = dispatch_queue
        self.ai_service = ai_service

    def _enqueue_dispatch(self, chat_title: str, reply_text: str, reason: str) -> None:
        request = DispatchRequest(chat_title=chat_title, reply_text=reply_text, reason=reason)
        try:
            self.dispatch_queue.put_nowait(request)
        except Full:
            logger.warning("Dispatch queue full; dropping reply for %s", chat_title)

    def _process_event(self, event: MessageEvent) -> None:
        command = parse_command(event.text)
        if command:
            if event.chat_title in ADMIN_CONTACTS:
                response = run_command(command, self.conn)
                self._enqueue_dispatch(event.chat_title, response, f"command:{command}")
                logger.info("Command '%s' accepted from %s", command, event.chat_title)
            else:
                logger.info("Ignoring command from non-admin chat: %s", event.chat_title)
            return

        if get_bot_paused(self.conn):
            logger.info("Bot paused; skipped message from %s", event.chat_title)
            return

        state = get_chat_state(self.conn, event.chat_title)
        now = time.time()
        if now - state["last_reply_ts"] < COOLDOWN_SECONDS:
            logger.info("Cooldown active for %s; skipped auto-reply.", event.chat_title)
            return

        reply = self.ai_service.generate_reply(event)
        self._enqueue_dispatch(event.chat_title, reply, "auto-reply")

    def process_available(self, max_items: int) -> int:
        processed = 0
        while processed < max_items:
            try:
                event = self.event_queue.get_nowait()
            except Empty:
                break

            try:
                self._process_event(event)
            finally:
                self.event_queue.task_done()
            processed += 1
        return processed


class ReplyDispatcher:
    def __init__(self, driver, wait, conn: sqlite3.Connection, dispatch_queue: Queue):
        self.driver = driver
        self.wait = wait
        self.conn = conn
        self.dispatch_queue = dispatch_queue
        self.delayed_retries = []

    def _flush_due_retries(self) -> None:
        if not self.delayed_retries:
            return

        now = time.time()
        remaining = []
        for retry_at, request in self.delayed_retries:
            if now < retry_at:
                remaining.append((retry_at, request))
                continue
            try:
                self.dispatch_queue.put_nowait(request)
            except Full:
                remaining.append((retry_at, request))
        self.delayed_retries = remaining

    def _schedule_retry(self, request: DispatchRequest, reason: str) -> None:
        if request.attempt >= DISPATCH_MAX_ATTEMPTS:
            logger.error(
                "Dispatcher dropped message for %s after %s attempts (%s)",
                request.chat_title,
                request.attempt,
                reason,
            )
            return

        retry_request = DispatchRequest(
            chat_title=request.chat_title,
            reply_text=request.reply_text,
            reason=request.reason,
            attempt=request.attempt + 1,
        )
        retry_at = time.time() + DISPATCH_RETRY_SECONDS
        self.delayed_retries.append((retry_at, retry_request))
        logger.warning(
            "Dispatcher scheduled retry %s/%s for %s (%s)",
            retry_request.attempt,
            DISPATCH_MAX_ATTEMPTS,
            retry_request.chat_title,
            reason,
        )

    def dispatch_available(self, max_items: int) -> int:
        self._flush_due_retries()
        dispatched = 0
        while dispatched < max_items:
            try:
                request = self.dispatch_queue.get_nowait()
            except Empty:
                break

            try:
                if not open_chat(self.wait, self.driver, request.chat_title):
                    self._schedule_retry(request, "open-chat-failed")
                    continue

                send_message(self.wait, request.reply_text)
                set_last_reply(self.conn, request.chat_title, time.time())
                logger.info(
                    "Dispatched reply to %s (%s, attempt=%s)",
                    request.chat_title,
                    request.reason,
                    request.attempt,
                )
                dispatched += 1
            finally:
                self.dispatch_queue.task_done()
        return dispatched


def main() -> int:
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    FALLBACK_SESSION_DIR.mkdir(parents=True, exist_ok=True)

    driver = None
    db_conn = None
    temp_profile_dir = None
    try:
        db_conn = init_db(DB_PATH)
        cleanup_stale_chromedriver_processes()
        cleanup_running_chrome_processes()

        try:
            driver = start_driver_with_profile(SESSION_DIR)
            logger.info("Using Chrome profile: %s", SESSION_DIR)
        except SessionNotCreatedException:
            if not ALLOW_FALLBACK_PROFILE:
                raise
            logger.warning(
                "Primary profile failed to start (%s). Retrying with fallback profile: %s",
                SESSION_DIR,
                FALLBACK_SESSION_DIR,
            )
            try:
                driver = start_driver_with_profile(FALLBACK_SESSION_DIR)
                logger.info("Using fallback Chrome profile: %s", FALLBACK_SESSION_DIR)
            except SessionNotCreatedException:
                if not ALLOW_TEMP_PROFILE:
                    raise
                temp_profile_dir = Path(tempfile.mkdtemp(prefix="wa_bot_profile_"))
                logger.warning(
                    "Fallback profile also failed. Retrying with temporary profile: %s",
                    temp_profile_dir,
                )
                driver = start_driver_with_profile(temp_profile_dir)
                logger.info("Using temporary Chrome profile: %s", temp_profile_dir)

        driver.get("https://web.whatsapp.com")
        logger.info("Scan QR code if this is your first run with this profile.")

        wait = WebDriverWait(driver, WAIT_TIMEOUT_SECONDS)
        wait.until(
            EC.element_to_be_clickable(
                (By.XPATH, '//div[@id="side"]//div[@role="textbox"][@contenteditable="true"]')
            )
        )
        logger.info("WhatsApp loaded. DB=%s", DB_PATH)

        logger.info(
            "Watcher running across unread chats. Poll=%ss, cooldown=%ss. Press Ctrl+C to stop.",
            POLL_INTERVAL_SECONDS,
            COOLDOWN_SECONDS,
        )
        logger.info("Search fallback enabled: %s", USE_SEARCH_FALLBACK)
        logger.info("Always-watched contacts: %s", ", ".join(sorted(WATCH_CONTACTS)))
        logger.info(
            "Profile fallback enabled: %s | Temporary profile enabled: %s",
            ALLOW_FALLBACK_PROFILE,
            ALLOW_TEMP_PROFILE,
        )
        logger.info(
            "Always scan watched contacts: %s (probe interval=%ss)",
            ALWAYS_SCAN_WATCHED_CONTACTS,
            WATCH_PROBE_INTERVAL_SECONDS,
        )

        event_queue = Queue(maxsize=EVENT_QUEUE_MAXSIZE)
        dispatch_queue = Queue(maxsize=DISPATCH_QUEUE_MAXSIZE)

        ai_service = RuleBasedAIResponseService()
        listener = WhatsAppListener(driver=driver, wait=wait, conn=db_conn, event_queue=event_queue)
        processor = MessageProcessor(
            conn=db_conn,
            event_queue=event_queue,
            dispatch_queue=dispatch_queue,
            ai_service=ai_service,
        )
        dispatcher = ReplyDispatcher(
            driver=driver,
            wait=wait,
            conn=db_conn,
            dispatch_queue=dispatch_queue,
        )

        tick = 0
        while True:
            listener.poll_once()
            processor.process_available(max_items=MAX_EVENTS_PER_TICK)
            dispatcher.dispatch_available(max_items=MAX_DISPATCH_PER_TICK)

            tick += 1
            if tick % 30 == 0:
                logger.info(
                    "Queue health | events=%s dispatch=%s delayed-retries=%s",
                    event_queue.qsize(),
                    dispatch_queue.qsize(),
                    len(dispatcher.delayed_retries),
                )

            time.sleep(POLL_INTERVAL_SECONDS)

    except SessionNotCreatedException:
        logger.exception(
            "Chrome session could not start. Close all Chrome windows opened by this bot and retry."
        )
        logger.error("If issue persists, delete profile folder and re-login: %s", SESSION_DIR)
        return 1
    except KeyboardInterrupt:
        logger.info("Stopping bot.")
        return 0
    except Exception:
        logger.exception("Bot failed. Check WhatsApp Web state and selector validity.")
        return 1
    finally:
        if db_conn:
            db_conn.close()
        if driver and not KEEP_BROWSER_OPEN:
            driver.quit()
            logger.info("Browser closed.")
        if temp_profile_dir:
            logger.info("Temporary profile location: %s", temp_profile_dir)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
