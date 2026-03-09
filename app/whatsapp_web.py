from __future__ import annotations

from dataclasses import dataclass
import logging
import time

from selenium import webdriver
from selenium.common.exceptions import SessionNotCreatedException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.chrome.options import Options

from app.config import Settings
from app.contracts import DispatchRequest, MessageEvent
from app.queueing import RedisBus
from app.storage import StateStore

logger = logging.getLogger(__name__)

NON_CHAT_TITLES = {
    "profile details",
    "settings",
    "new chat",
    "archived",
    "status",
    "channels",
    "communities",
    "linked devices",
}


def unique_in_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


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


def is_valid_chat_title(title: str) -> bool:
    normalized = " ".join((title or "").strip().lower().split())
    return bool(normalized) and normalized not in NON_CHAT_TITLES


def build_chrome_options(settings: Settings) -> Options:
    options = Options()
    options.add_argument(f"--user-data-dir={settings.chrome_profile_dir}")
    options.add_argument("--no-first-run")
    options.add_argument("--no-default-browser-check")
    options.add_argument("--remote-debugging-port=0")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--no-sandbox")
    if settings.keep_browser_open:
        options.add_experimental_option("detach", True)
    return options


def start_driver(settings: Settings):
    options = build_chrome_options(settings)
    last_error = None
    for attempt in range(1, settings.webdriver_start_retries + 1):
        try:
            if settings.selenium_remote_url:
                return webdriver.Remote(
                    command_executor=settings.selenium_remote_url,
                    options=options,
                )
            return webdriver.Chrome(options=options)
        except SessionNotCreatedException as exc:
            last_error = exc
            if attempt < settings.webdriver_start_retries:
                logger.warning(
                    "WebDriver start failed (attempt=%s/%s), retrying in %ss.",
                    attempt,
                    settings.webdriver_start_retries,
                    settings.webdriver_start_retry_delay_seconds,
                )
                time.sleep(settings.webdriver_start_retry_delay_seconds)
    raise last_error


def send_message(wait: WebDriverWait, text: str) -> None:
    message_box = wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, '//footer//div[@role="textbox"][@contenteditable="true"]')
        )
    )
    message_box.click()
    message_box.send_keys(text)
    message_box.send_keys(Keys.ENTER)


def get_latest_incoming(driver):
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


def is_call_like_text(text: str, call_match_terms: tuple[str, ...]) -> bool:
    lowered = text.strip().lower()
    if not lowered:
        return False
    return any(term in lowered for term in call_match_terms)


def get_call_ui_hint(driver):
    script = """
        const phrases = [
            'incoming voice call',
            'incoming video call',
            'is calling',
            'missed voice call',
            'missed video call',
            'missed call',
        ];

        const values = [];
        const nodes = Array.from(document.querySelectorAll('[aria-label],[title]'));
        for (const node of nodes) {
            const aria = (node.getAttribute('aria-label') || '').trim();
            const title = (node.getAttribute('title') || '').trim();
            const content = `${aria} ${title}`.trim().toLowerCase();
            if (!content) continue;
            if (phrases.some((phrase) => content.includes(phrase))) {
                values.push(aria || title);
            }
        }

        if (!values.length) return null;

        const selectedRow = document.querySelector(
            '#pane-side div[role="listitem"][aria-selected="true"] span[title]'
        );
        const headerTitleNode =
            document.querySelector('header span[title]') ||
            document.querySelector('header div[title]');
        const activeChat =
            (selectedRow && selectedRow.getAttribute('title')) ||
            (headerTitleNode && headerTitleNode.getAttribute('title')) ||
            '';

        return { label: values[0], chatTitle: activeChat };
    """
    return driver.execute_script(script)


def get_unread_chat_titles(driver) -> list[str]:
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


def get_visible_sidebar_titles(driver) -> list[str]:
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


def click_chat_in_sidebar(driver, chat_title: str) -> bool:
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


def click_first_sidebar_chat(driver) -> bool:
    script = """
        const firstRow = document.querySelector('#pane-side div[role="listitem"]');
        if (!firstRow) return false;
        firstRow.click();
        return true;
    """
    return bool(driver.execute_script(script))


def get_active_chat_title(driver) -> str:
    script = """
        const selectedRow = document.querySelector(
            '#pane-side div[role="listitem"][aria-selected="true"] span[title]'
        );
        if (selectedRow) {
            const t = selectedRow.getAttribute('title');
            if (t) return t.trim();
        }
        const withTitle =
            document.querySelector('header span[title]') ||
            document.querySelector('header div[title]');
        if (withTitle) {
            const t = withTitle.getAttribute('title');
            if (t) return t.trim();
        }
        const textNodes = Array.from(document.querySelectorAll('header span[dir="auto"]'));
        for (const node of textNodes) {
            const t = (node.textContent || '').trim();
            if (t) return t;
        }
        return '';
    """
    title = driver.execute_script(script) or ""
    return title if is_valid_chat_title(title) else ""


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


def open_chat(wait: WebDriverWait, driver, chat_title: str, use_search_fallback: bool) -> bool:
    active_title = get_active_chat_title(driver)
    if same_chat_title(active_title, chat_title):
        return True
    if click_chat_in_sidebar(driver, chat_title):
        return True
    if not use_search_fallback:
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

        search_box.send_keys(Keys.ARROW_DOWN)
        time.sleep(0.2)
        search_box.send_keys(Keys.ENTER)
        time.sleep(0.8)
        if get_active_chat_title(driver):
            clear_search_box(wait)
            return True

        if click_first_sidebar_chat(driver):
            time.sleep(0.8)
            if get_active_chat_title(driver):
                clear_search_box(wait)
                return True
        return False
    except TimeoutException:
        return False


def build_candidates(
    unread_titles: list[str],
    current_active_title: str,
    watch_contacts: set[str],
    admin_contacts: set[str],
    always_scan_watched_contacts: bool,
    watch_probe_after: dict[str, float],
    now: float,
    watch_probe_interval_seconds: int,
) -> list[str]:
    candidates = unique_in_order(
        [*unread_titles, *([current_active_title] if current_active_title else [])]
    )
    if not always_scan_watched_contacts:
        return candidates

    for chat_title in sorted(watch_contacts | admin_contacts):
        if current_active_title and same_chat_title(current_active_title, chat_title):
            candidates.append(chat_title)
            continue
        probe_at = watch_probe_after.get(chat_title, 0.0)
        if now >= probe_at:
            candidates.append(chat_title)
            watch_probe_after[chat_title] = now + watch_probe_interval_seconds
    return unique_in_order(candidates)


class WhatsAppListener:
    def __init__(
        self,
        driver,
        wait: WebDriverWait,
        store: StateStore,
        bus: RedisBus,
        settings: Settings,
    ):
        self.driver = driver
        self.wait = wait
        self.store = store
        self.bus = bus
        self.settings = settings
        self.idle_counter = 0
        self.open_retry_after: dict[str, float] = {}
        self.open_stick_until: dict[str, float] = {}
        self.watch_probe_after: dict[str, float] = {}

    def poll_once(self) -> None:
        unread_titles = get_unread_chat_titles(self.driver)
        current_active_title = get_active_chat_title(self.driver) or ""
        now = time.time()

        if self.settings.enable_call_auto_reply:
            call_ui = get_call_ui_hint(self.driver)
            if call_ui:
                call_chat_title = str(call_ui.get("chatTitle") or current_active_title or "").strip()
                call_label = str(call_ui.get("label") or "incoming call").strip()
                if call_chat_title and is_valid_chat_title(call_chat_title):
                    call_signature = f"call-ui|{call_chat_title}|{call_label}"
                    call_state = self.store.get_chat_state(call_chat_title)
                    if call_signature != call_state.last_seen_signature:
                        event = MessageEvent(
                            chat_title=call_chat_title,
                            text=call_label,
                            signature=call_signature,
                            received_ts=time.time(),
                            event_type="call",
                        )
                        self.bus.push_event(event)
                        self.store.set_last_seen(call_chat_title, call_signature)
                        logger.info("Detected call UI event for %s", call_chat_title)

        candidates = build_candidates(
            unread_titles=unread_titles,
            current_active_title=current_active_title,
            watch_contacts=self.settings.watch_contacts,
            admin_contacts=self.settings.admin_contacts,
            always_scan_watched_contacts=self.settings.always_scan_watched_contacts,
            watch_probe_after=self.watch_probe_after,
            now=now,
            watch_probe_interval_seconds=self.settings.watch_probe_interval_seconds,
        )

        if unread_titles:
            logger.info("Unread chats found: %s", ", ".join(unread_titles))
        elif self.idle_counter % 15 == 0:
            logger.info("No unread badges detected.")
        self.idle_counter += 1

        for chat_title in candidates:
            if not is_valid_chat_title(chat_title):
                continue
            now = time.time()
            retry_at = self.open_retry_after.get(chat_title, 0.0)
            if now < retry_at:
                continue

            is_active = same_chat_title(current_active_title, chat_title)
            sticky_until = self.open_stick_until.get(chat_title, 0.0)
            if (not is_active) and (chat_title not in unread_titles) and (now < sticky_until):
                continue

            if not is_active and not open_chat(
                self.wait,
                self.driver,
                chat_title,
                use_search_fallback=self.settings.use_search_fallback,
            ):
                nearby_titles = get_visible_sidebar_titles(self.driver)
                logger.warning(
                    "Could not open chat: %s. Visible titles: %s",
                    chat_title,
                    ", ".join(nearby_titles) if nearby_titles else "<none>",
                )
                self.open_retry_after[chat_title] = (
                    now + self.settings.open_retry_backoff_seconds
                )
                continue

            if not is_active:
                current_active_title = get_active_chat_title(self.driver) or chat_title
            self.open_stick_until[chat_title] = now + self.settings.open_stick_seconds
            self.open_retry_after[chat_title] = 0.0

            time.sleep(0.8)
            incoming = get_latest_incoming(self.driver)
            if not incoming:
                continue

            text = str(incoming["text"])
            signature = str(incoming["signature"])
            state = self.store.get_chat_state(chat_title)
            if signature == state.last_seen_signature:
                continue

            event_type = (
                "call"
                if is_call_like_text(text, self.settings.call_match_terms)
                else "message"
            )
            event = MessageEvent(
                chat_title=chat_title,
                text=text,
                signature=signature,
                received_ts=time.time(),
                event_type=event_type,
            )
            self.bus.push_event(event)
            self.store.set_last_seen(chat_title, signature)
            logger.info("Enqueued %s event from %s", event_type, chat_title)


@dataclass
class _DelayedRetry:
    retry_at: float
    request: DispatchRequest


class ReplyDispatcher:
    def __init__(
        self,
        driver,
        wait: WebDriverWait,
        store: StateStore,
        bus: RedisBus,
        settings: Settings,
    ):
        self.driver = driver
        self.wait = wait
        self.store = store
        self.bus = bus
        self.settings = settings
        self.delayed_retries: list[_DelayedRetry] = []

    def _flush_due_retries(self) -> None:
        if not self.delayed_retries:
            return

        now = time.time()
        remaining: list[_DelayedRetry] = []
        for item in self.delayed_retries:
            if now < item.retry_at:
                remaining.append(item)
                continue
            self.bus.push_dispatch(item.request)
        self.delayed_retries = remaining

    def _schedule_retry(self, request: DispatchRequest, reason: str) -> None:
        if request.attempt >= self.settings.dispatch_max_attempts:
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
        self.delayed_retries.append(
            _DelayedRetry(
                retry_at=time.time() + self.settings.dispatch_retry_seconds,
                request=retry_request,
            )
        )
        logger.warning(
            "Dispatcher scheduled retry %s/%s for %s (%s)",
            retry_request.attempt,
            self.settings.dispatch_max_attempts,
            retry_request.chat_title,
            reason,
        )

    def dispatch_available(self, max_items: int) -> int:
        self._flush_due_retries()
        dispatched = 0
        while dispatched < max_items:
            request = self.bus.pop_dispatch(timeout_seconds=1 if dispatched == 0 else 0)
            if request is None:
                break
            if not open_chat(
                self.wait,
                self.driver,
                request.chat_title,
                use_search_fallback=self.settings.use_search_fallback,
            ):
                self._schedule_retry(request, "open-chat-failed")
                continue

            send_message(self.wait, request.reply_text)
            now = time.time()
            self.store.set_last_reply(request.chat_title, now)
            if request.reason.startswith("call-auto-reply"):
                self.store.set_last_call_reply(request.chat_title, now)
            logger.info(
                "Dispatched reply to %s (%s, attempt=%s)",
                request.chat_title,
                request.reason,
                request.attempt,
            )
            dispatched += 1
        return dispatched
