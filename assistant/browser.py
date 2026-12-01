"""Microsoft Edge session, explicit waits, and page-state helpers."""

from __future__ import annotations

import ctypes
import json
import os
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from assistant.customer import UserDeclined

HOME_URL = "https://www.tiktok.com/"
SIGNUP_URL = "https://www.tiktok.com/signup/phone-or-email/phone"
USE_PROXY = False
COOKIE_BUTTONS = (
    re.compile(r"allow all", re.IGNORECASE),
    re.compile(r"accept all", re.IGNORECASE),
    re.compile(r"^allow cookies$", re.IGNORECASE),
    re.compile(r"^accept cookies$", re.IGNORECASE),
)


@dataclass
class BrowserSession:
    playwright: Playwright
    browser: Browser
    context: BrowserContext
    page: Page
    choice: str
    using_proxy: bool

    def close(self) -> None:
        for closer in (self.context.close, self.browser.close, self.playwright.stop):
            try:
                closer()
            except Exception:
                continue

    def drop_proxy(self) -> None:
        """Close the proxied browser and open the same browser on this machine's connection."""
        for closer in (self.context.close, self.browser.close):
            try:
                closer()
            except Exception:
                continue
        self.browser = _start_browser(self.playwright, self.choice, None)
        self.context = _new_context(self.browser)
        self.page = _new_page(self.context)
        self.using_proxy = False


BROWSER_NAMES = {
    "googlechrome": "chrome",
    "google chrome": "chrome",
    "chrome": "chrome",
    "firefox": "firefox",
    "opera": "opera",
    "edge": "edge",
    "msedge": "edge",
    "microsoft edge": "edge",
}
ROTATION_BROWSERS = ("firefox", "chrome", "edge")

BROWSER_LABELS = {
    "chrome": "Google Chrome",
    "firefox": "Firefox",
    "opera": "Opera",
    "edge": "Edge",
}


def rotation_browsers_from_dim(names: list[str]) -> tuple[str, ...]:
    """Firefox, Google Chrome, then Edge, limited to names present in DimBrowser."""
    available: set[str] = set()
    for item in names:
        choice = browser_choice_from_name(str(item))
        if choice in ROTATION_BROWSERS:
            available.add(choice)
    cycle = tuple(item for item in ROTATION_BROWSERS if item in available)
    if not cycle:
        raise UserDeclined(
            "DimBrowser must include Google Chrome, Firefox, or Edge."
        )
    return cycle


def choose_browser_silently(names: list[str]) -> str:
    """Pick Firefox when DimBrowser has it; otherwise the first supported name."""
    options = [item.strip() for item in names if str(item).strip()]
    if not options:
        raise UserDeclined("No browsers were found in DimBrowser.")
    ranked = sorted(
        options,
        key=lambda item: (0 if item.lower() == "firefox" else 1, item.lower()),
    )
    for item in ranked:
        choice = browser_choice_from_name(item)
        if choice is not None:
            return choice
    raise UserDeclined("No supported browser was found in DimBrowser.")


def prompt_browser(names: list[str], input_func=input) -> str:
    options = [item.strip() for item in names if str(item).strip()]
    if not options:
        raise UserDeclined("No browsers were found in DimBrowser.")
    shown = ", ".join(options)
    value = input_func(f"Browser ({shown}): ").strip()
    matches = [item for item in options if item.lower() == value.lower()]
    if len(matches) != 1:
        raise UserDeclined(f"Choose one of: {shown}.")
    choice = browser_choice_from_name(matches[0])
    if choice is None:
        raise UserDeclined(f"{matches[0]} is not a supported browser.")
    return choice


def browser_choice_from_name(name: str) -> str | None:
    lowered = name.strip().lower()
    return BROWSER_NAMES.get(lowered) or BROWSER_NAMES.get(lowered.replace(" ", ""))


def launch_browser(choice: str, local_proxy_url: str | None = None) -> BrowserSession:
    manager = sync_playwright().start()
    if local_proxy_url:
        proxy = {"server": local_proxy_url}
        using_proxy = True
    else:
        proxy = proxy_settings() if USE_PROXY else None
        using_proxy = bool(proxy)
    browser = _start_browser(manager, choice, proxy)
    context = _new_context(browser)
    page = _new_page(context)
    return BrowserSession(manager, browser, context, page, choice, using_proxy)


def launch_edge() -> BrowserSession:
    return launch_browser("edge")


def _start_browser(manager: Playwright, choice: str, proxy: dict[str, str] | None) -> Browser:
    options: dict = {"headless": False}
    args: list[str] = []
    if proxy:
        options["proxy"] = proxy
        if choice in ("chrome", "edge"):
            args.append("--start-maximized")
    elif choice == "firefox":
        options["firefox_user_prefs"] = {"network.proxy.type": 0}
    else:
        args.append("--no-proxy-server")
    if args:
        options["args"] = args
    if choice == "chrome":
        return manager.chromium.launch(channel="chrome", **options)
    if choice == "firefox":
        return _launch_firefox(manager, options)
    if choice == "opera":
        return manager.chromium.launch(executable_path=str(opera_executable()), **options)
    if choice == "edge":
        return manager.chromium.launch(channel="msedge", **options)
    raise UserDeclined("Choose googlechrome, firefox, opera, or edge.")


def _launch_firefox(manager: Playwright, options: dict) -> Browser:
    try:
        return manager.firefox.launch(channel="firefox", **options)
    except Exception:
        return manager.firefox.launch(**options)


def _new_context(browser: Browser) -> BrowserContext:
    return browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900})


def _new_page(context: BrowserContext) -> Page:
    page = context.new_page()
    page.set_default_timeout(15000)
    return page


def is_proxy_failure(exc: BaseException) -> bool:
    text = str(exc).upper()
    return any(
        marker in text
        for marker in (
            "ERR_TUNNEL_CONNECTION_FAILED",
            "ERR_PROXY_CONNECTION_FAILED",
            "NS_ERROR_PROXY",
            "PROXY_GATEWAY",
            "ERR_PROXY",
        )
    )


def proxy_settings() -> dict[str, str]:
    path = Path(__file__).resolve().parents[1] / "proxy_config.json"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UserDeclined("Proxy configuration could not be read.") from exc
    server = str(loaded.get("server", "")).strip()
    username = str(loaded.get("username", "")).strip()
    password = str(loaded.get("password", "")).strip()
    if server and not server.startswith(("http://", "https://")):
        server = "http://" + server
    if not all((server, username, password)):
        raise UserDeclined("Proxy configuration is missing the server, username, or password.")
    return {"server": server, "username": username, "password": password}


def opera_executable() -> Path:
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local) / "Programs" / "Opera" / "opera.exe",
        Path(local) / "Programs" / "Opera GX" / "opera.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Opera" / "opera.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise UserDeclined("Opera was not found.")


def open_home(page: Page) -> None:
    page.goto(HOME_URL, wait_until="domcontentloaded", timeout=45000)


def open_signup(page: Page) -> None:
    page.goto(SIGNUP_URL, wait_until="domcontentloaded", timeout=45000)


def tiktok_ready(page: Page) -> bool:
    if "tiktok.com" in page.url.lower() or "tiktok" in page.title().lower():
        return True
    try:
        return page.get_by_role("link", name=re.compile(r"tiktok", re.IGNORECASE)).first.is_visible()
    except Exception:
        return False


def dismiss_cookies(page: Page, timeout_ms: int = 12000) -> bool:
    """Click Allow all when TikTok shows the cookie banner."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        if click_cookie_button(page):
            try:
                page.get_by_text(re.compile(r"allow cookies from tiktok", re.IGNORECASE)).first.wait_for(
                    state="hidden",
                    timeout=3000,
                )
            except Exception:
                return True
            return True
        if time.monotonic() >= deadline:
            return False
        page.wait_for_timeout(250)


_DPI_AWARE = False


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _enable_dpi_awareness() -> None:
    global _DPI_AWARE
    if _DPI_AWARE:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    _DPI_AWARE = True


def cursor_position() -> tuple[int, int]:
    point = _Point()
    try:
        ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
        return int(point.x), int(point.y)
    except Exception:
        return 0, 0


def locator_click_point(page: Page, locator) -> tuple[float, float] | None:
    """Center of a visible control in CSS viewport pixels, or None if unusable."""
    try:
        if not locator.is_visible():
            return None
    except Exception:
        return None
    box = locator.bounding_box()
    if box is None or box["width"] < 8 or box["height"] < 8:
        return None
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2
    if x < 8 and y < 8:
        return None
    viewport = page.viewport_size or {"width": 1280, "height": 900}
    if x < 0 or y < 0 or x > viewport["width"] or y > viewport["height"]:
        return None
    return x, y


def viewport_screen_origin(page: Page) -> tuple[float, float]:
    """Screen pixels of the top-left of the page viewport (Firefox mozInnerScreen*)."""
    data = page.evaluate(
        """() => {
            const side = Math.max(0, (window.outerWidth - window.innerWidth) / 2);
            const x = (typeof window.mozInnerScreenX === "number")
                ? window.mozInnerScreenX
                : window.screenX + side;
            const y = (typeof window.mozInnerScreenY === "number")
                ? window.mozInnerScreenY
                : window.screenY + Math.max(0, window.outerHeight - window.innerHeight - side);
            return {x, y};
        }"""
    )
    return float(data["x"]), float(data["y"])


def css_to_screen(page: Page, css_x: float, css_y: float) -> tuple[int, int]:
    origin_x, origin_y = viewport_screen_origin(page)
    return int(round(origin_x + css_x)), int(round(origin_y + css_y))


def os_glide(screen_x: int, screen_y: int, steps: int) -> None:
    """Move the real Windows cursor in short steps so it is visible."""
    _enable_dpi_awareness()
    from pywinauto.mouse import move

    start_x, start_y = cursor_position()
    count = max(1, steps)
    for index in range(1, count + 1):
        x = int(round(start_x + (screen_x - start_x) * index / count))
        y = int(round(start_y + (screen_y - start_y) * index / count))
        move(coords=(x, y))
        time.sleep(0.008)


def mouse_move_css(page: Page, css_x: float, css_y: float, steps: int | None = None) -> tuple[int, int] | None:
    try:
        page.bring_to_front()
    except Exception:
        pass
    screen = css_to_screen(page, css_x, css_y)
    if screen[0] < 8 and screen[1] < 8:
        return None
    os_glide(screen[0], screen[1], steps or random.randint(12, 22))
    return screen


def mouse_move_to(page: Page, locator, steps: int | None = None) -> tuple[float, float] | None:
    point = locator_click_point(page, locator)
    if point is None:
        return None
    if mouse_move_css(page, point[0], point[1], steps=steps) is None:
        return None
    return point


def mouse_click_locator(page: Page, locator) -> bool:
    """Move the real Windows cursor, then click. Does not use locator.click()."""
    from pywinauto.mouse import click

    point = locator_click_point(page, locator)
    if point is None:
        return False
    screen = mouse_move_css(page, point[0], point[1], steps=random.randint(10, 18))
    if screen is None:
        return False
    page.wait_for_timeout(random.randint(80, 160))
    click(coords=screen)
    page.wait_for_timeout(random.randint(80, 160))
    return True


def mouse_wheel(page: Page, delta_y: int) -> None:
    """Wheel the real mouse at the current cursor (must already be on the list)."""
    from pywinauto.mouse import scroll

    if not delta_y:
        return
    x, y = cursor_position()
    notches = max(1, min(6, abs(int(delta_y)) // 30 or 1))
    wheel_dist = -notches if delta_y > 0 else notches
    scroll(coords=(x, y), wheel_dist=wheel_dist)


def click_cookie_button(page: Page) -> bool:
    targets = [page, *[frame for frame in page.frames if frame != page.main_frame]]
    for target in targets:
        try:
            if _click_visible_cookie(page, target):
                return True
        except Exception:
            continue
    return False


def _click_visible_cookie(page: Page, target) -> bool:
    for pattern in COOKIE_BUTTONS:
        button = first_visible(target.get_by_role("button", name=pattern))
        if button is not None and mouse_click_locator(page, button):
            return True
        label = first_visible(target.get_by_text(pattern))
        if label is not None and mouse_click_locator(page, label):
            return True
    return False


def first_visible(locator):
    count = min(locator.count(), 8)
    for index in range(count):
        item = locator.nth(index)
        try:
            if item.is_visible():
                return item
        except Exception:
            continue
    return None


def body_text(page_or_frame, timeout: int = 3000) -> str:
    try:
        return page_or_frame.locator("body").inner_text(timeout=timeout)
    except Exception:
        return ""


class UnevenPacer:
    """Uneven pauses in a normal signup pace: a glance, then ordinary typing."""

    def __init__(self) -> None:
        self.used: list[int] = []

    def glance(self, page: Page) -> int:
        """Look at the screen, then click."""
        return self._wait(page, 220, 450, 50)

    def pause(self, page: Page) -> int:
        """Move from one field to the next."""
        return self._wait(page, 80, 180, 25)

    def tap(self, page: Page) -> int:
        """Gap between keystrokes."""
        return self._wait(page, 25, 55, 8)

    def tap_relaxed(self, page: Page) -> int:
        """A little slower than tap."""
        return self._wait(page, 40, 90, 12)

    def _wait(self, page: Page, low: int, high: int, apart: int) -> int:
        previous = self.used[-1] if self.used else None
        gap = random.randint(low, high)
        while previous is not None and abs(gap - previous) < apart:
            gap = random.randint(low, high)
        self.used.append(gap)
        page.wait_for_timeout(gap)
        return gap


def wait_seconds(page: Page, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        click_cookie_button(page)
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            return
        page.wait_for_timeout(min(400, remaining_ms))


def close_open_list(page: Page) -> None:
    open_list = page.locator("[role='listbox']:visible")
    try:
        if open_list.count():
            page.keyboard.press("Escape")
    except Exception:
        return
