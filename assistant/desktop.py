"""Drive the installed Firefox from the Windows taskbar, like the recorded signup."""

from __future__ import annotations

import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path

from assistant.batch import STATUS_DRY_RUN, STATUS_FAILED, STATUS_SKIPPED, STATUS_SUCCESS
from assistant.execution import FAST_UI
from assistant.captcha import CAPTCHA_TEXT, RATE_LIMIT_TEXT
from assistant.customer import MONTH_NAMES, SignupDetails, UserDeclined
from assistant.local_proxy import (
    FirefoxLocalProxySession,
    chromium_proxy_bypass_list,
    start_local_proxy,
)
from assistant.proxy_pool import credentials_for_country, proxy_entry_for_country
from assistant.rotation import active_proxy_country
from assistant.reporting import PROJECT_ROOT, Reporter, mask_text, utc_now
from assistant.steps import StepFailure

PROXY_FILE = PROJECT_ROOT / "proxy.txt"
SIGNUP_URL = "https://www.tiktok.com/signup/phone-or-email/phone"
SPECIAL_KEYS = set("+^%~{}()")
REMEMBER_PROXY_PASSWORD = re.compile(
    r"remember|save (this )?password|password manager",
    re.IGNORECASE,
)
FIREFOX_PROXY_PREFS = {
    "signon.autologin.proxy": True,
    "signon.rememberSignons": True,
    "signon.autofillForms": True,
}
COMBO_MONTH = re.compile(r"^Month(\.|$)", re.IGNORECASE)
COMBO_DAY = re.compile(r"^Day(\.|$)", re.IGNORECASE)
COMBO_YEAR = re.compile(r"^Year(\.|$)", re.IGNORECASE)
ACCOUNT_CONFIRMED = re.compile(
    r"account created|you(?:'|’)re all set|you are all set|welcome to tiktok",
    re.IGNORECASE,
)
CODE_ERROR = re.compile(
    r"incorrect code|invalid code|code is wrong|verification failed|expired code",
    re.IGNORECASE,
)
FOLLOW_UP = re.compile(
    r"create password|create username|choose your interests|pick your interests",
    re.IGNORECASE,
)
_WORK_AREA_BOTTOM = 0
SEND_CODE_RESULT_WAIT_S = 15
CHROME_PROFILE_DIR = PROJECT_ROOT / "artifacts" / "chrome-iproyal-profile"
EDGE_PROFILE_DIR = PROJECT_ROOT / "artifacts" / "edge-iproyal-profile"
_firefox_proxy_session: FirefoxLocalProxySession | None = None
_browser_closed_logged = False
_proxy_country: str | None = None
_desktop_browser = "firefox"


class DesktopFailure(StepFailure):
    """A desktop Firefox step did not complete."""


def run_desktop_workflow(
    customer: SignupDetails,
    reporter: Reporter,
    dry_run: bool,
    input_func=input,
    browser: str = "firefox",
) -> tuple[str, str]:
    """Open headed Firefox, Chrome, or Edge and fill with OS mouse through the local IPRoyal proxy."""
    global _desktop_browser
    _desktop_browser = (browser or "firefox").strip().lower()
    if _desktop_browser not in ("firefox", "chrome", "edge"):
        _desktop_browser = "firefox"
    secrets = customer.secrets
    window = None
    try:
        start_firefox_local_proxy(
            reporter, country=active_proxy_country(customer.country)
        )
        if _desktop_browser == "firefox":
            window = open_firefox_at_signup_url(reporter, secrets)
        else:
            window = open_chromium_at_signup_url(reporter, secrets, _desktop_browser)
        if _firefox_proxy_session is None:
            fill_proxy_dialog_if_shown(firefox_window() or window, reporter, timeout=8)
        window = firefox_main_window() or firefox_window() or window
        if tiktok_timeout_page(window) or not wait_for_phone_form(window, 6):
            window = retry_open_signup(reporter, secrets)
        dismiss_cookies(window)
        open_phone_form(window, reporter, secrets)
        fill_signup_form(window, customer, reporter)
        if dry_run:
            return (
                STATUS_DRY_RUN,
                "Field check finished. Verification code was not requested. "
                "No account creation was confirmed.",
            )
        outcome = request_verification_code(window, reporter, secrets, input_func)
        if outcome == "skipped":
            close_firefox(reporter)
            return STATUS_SKIPPED, "Customer skipped. Verification was not requested."
        if outcome != "sent":
            close_firefox(reporter)
            return STATUS_FAILED, "Customer failed. TikTok did not show that a code was sent."
        close_firefox(reporter)
        return (
            STATUS_SUCCESS,
            "TikTok showed that a verification code was sent. No account creation was confirmed.",
        )
    except StepFailure as exc:
        if not dry_run:
            close_firefox(reporter)
        return STATUS_FAILED, exc.message
    except UserDeclined as exc:
        reporter.step(7, str(exc))
        if not dry_run:
            close_firefox(reporter)
        return STATUS_FAILED, "Customer failed. No account creation was confirmed."
    except Exception as exc:
        message = mask_text(str(exc), secrets)
        record_desktop_failure(reporter, window, 0, f"Unexpected error: {message}", secrets)
        if not dry_run:
            close_firefox(reporter)
        return STATUS_FAILED, "Customer failed. No account creation was confirmed."


def close_firefox(reporter: Reporter) -> None:
    """Close only the signup browser. Do not send Alt+F4 — that can close the CMD window."""
    try:
        window = firefox_main_window() or firefox_window()
        if window is not None:
            _close_window_hwnd(window)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                remaining = firefox_main_window() or firefox_window()
                if remaining is None:
                    break
                _close_window_hwnd(remaining)
                time.sleep(0.2)
    except Exception:
        pass
    try:
        stop_firefox_local_proxy()
    except Exception:
        pass
    global _browser_closed_logged
    if _browser_closed_logged:
        return
    _browser_closed_logged = True
    reporter.step(5, "Browser closed.")


def _close_window_hwnd(window) -> None:
    hwnd = getattr(window, "handle", None)
    if hwnd:
        try:
            import ctypes

            ctypes.windll.user32.PostMessageW(int(hwnd), 0x0010, 0, 0)
        except Exception:
            pass
    try:
        window.close()
    except Exception:
        pass


def _popen_browser(args: list[str]) -> bool:
    """Start the browser in its own process group so closing it cannot close CMD."""
    new_group = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
    detached = int(getattr(subprocess, "DETACHED_PROCESS", 0x00000008))
    flag_sets = (new_group | detached, new_group, 0) if os.name == "nt" else (0,)
    for flags in flag_sets:
        try:
            kwargs = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if os.name == "nt":
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 3
                kwargs["startupinfo"] = startupinfo
                if flags:
                    kwargs["creationflags"] = flags
                kwargs["close_fds"] = True
            subprocess.Popen(args, **kwargs)
            return True
        except OSError:
            continue
    return False


def local_proxy_url() -> str | None:
    """127.0.0.1 URL for Chrome/Edge Playwright. Auth stays in the local proxy."""
    session = _firefox_proxy_session
    if session is None:
        return None
    return f"http://127.0.0.1:{session.port}"


def start_firefox_local_proxy(
    reporter: Reporter,
    country: str | None = None,
) -> FirefoxLocalProxySession:
    global _firefox_proxy_session, _browser_closed_logged, _proxy_country
    _browser_closed_logged = False
    stop_firefox_local_proxy()
    _proxy_country = country
    entry = proxy_entry_for_country(country)
    username, password = entry.username, entry.password
    try:
        session = start_local_proxy(
            username,
            password,
            upstream_host=entry.host,
            upstream_port=entry.port,
        )
    finally:
        username = ""
        password = ""
    _firefox_proxy_session = session
    reporter.step(
        1,
        f"Local proxy started at 127.0.0.1:{session.port}. "
        "The browser will not be asked for a proxy password.",
    )
    return session


def stop_firefox_local_proxy() -> None:
    global _firefox_proxy_session
    session = _firefox_proxy_session
    _firefox_proxy_session = None
    if session is None:
        return
    session.stop()


def open_firefox_from_taskbar(reporter: Reporter):
    button = taskbar_firefox_button()
    if button is None:
        reporter.step(1, "Firefox was not found on the taskbar.")
        raise DesktopFailure(1, "Firefox was not found on the taskbar.")
    pause_ms(80, 160)
    click_control(button)
    window = wait_for_firefox_window(12)
    if window is None:
        pause_ms(150, 280)
        click_control(button)
        window = wait_for_firefox_window(8)
    if window is None:
        reporter.step(1, "Firefox did not open from the taskbar.")
        raise DesktopFailure(1, "Firefox did not open from the taskbar.")
    reporter.step(1, "Firefox opened from the taskbar.")
    return window


def firefox_exe() -> Path | None:
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Mozilla Firefox" / "firefox.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Mozilla Firefox" / "firefox.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Mozilla Firefox" / "firefox.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def launch_firefox_at_signup() -> bool:
    binary = firefox_exe()
    if binary is None:
        return False
    args = [str(binary)]
    if _firefox_proxy_session is not None:
        args.extend(
            [
                "-no-remote",
                "-profile",
                str(_firefox_proxy_session.profile),
            ]
        )
    args.append(SIGNUP_URL)
    return _popen_browser(args)


def open_firefox_at_signup_url(reporter: Reporter, secrets: list[str]):
    """Open a normal Firefox window already on the TikTok phone signup form."""
    launched = launch_firefox_at_signup()
    window = wait_for_firefox_window(12)
    if window is None and launched:
        pause_ms(150, 280)
        window = wait_for_firefox_window(8)
    if window is None:
        window = open_firefox_from_taskbar(reporter)
    window = firefox_main_window() or firefox_window() or window
    make_firefox_fullscreen(window)
    dismiss_private_session_message(window, reporter, immediate=True)
    window = firefox_main_window() or firefox_window() or window
    reporter.step(1, f"Firefox opened at {SIGNUP_URL}.")
    return window


def chrome_exe() -> Path | None:
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Google"
        / "Chrome"
        / "Application"
        / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Google"
        / "Chrome"
        / "Application"
        / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Google"
        / "Chrome"
        / "Application"
        / "chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def edge_exe() -> Path | None:
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Microsoft"
        / "Edge"
        / "Application"
        / "msedge.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def launch_chromium_at_signup(kind: str) -> bool:
    """Open installed Chrome or Edge on the signup URL through 127.0.0.1."""
    binary = chrome_exe() if kind == "chrome" else edge_exe()
    if binary is None:
        return False
    profile = CHROME_PROFILE_DIR if kind == "chrome" else EDGE_PROFILE_DIR
    profile.mkdir(parents=True, exist_ok=True)
    args = [
        str(binary),
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--disable-client-side-phishing-detection",
        "--disable-default-apps",
        "--disable-extensions",
        "--disable-features=TranslateUI,MediaRouter,OptimizationHints,InterestFeedContentSuggestions",
        "--no-pings",
        "--metrics-recording-only",
        "--start-maximized",
    ]
    if _firefox_proxy_session is not None:
        args.append(f"--proxy-server=http://127.0.0.1:{_firefox_proxy_session.port}")
        args.append(f"--proxy-bypass-list={chromium_proxy_bypass_list()}")
    args.append(SIGNUP_URL)
    return _popen_browser(args)


def open_chromium_at_signup_url(reporter: Reporter, secrets: list[str], kind: str):
    """Open a normal Chrome or Edge window already on the TikTok phone signup form."""
    del secrets
    launched = launch_chromium_at_signup(kind)
    window = wait_for_firefox_window(12)
    if window is None and launched:
        pause_ms(150, 280)
        window = wait_for_firefox_window(8)
    if window is None:
        window = open_chromium_from_taskbar(reporter, kind)
    window = firefox_main_window() or firefox_window() or window
    make_firefox_fullscreen(window)
    dismiss_private_session_message(window, reporter, immediate=True)
    window = firefox_main_window() or firefox_window() or window
    label = "Google Chrome" if kind == "chrome" else "Edge"
    reporter.step(1, f"{label} opened at {SIGNUP_URL}.")
    return window


def open_chromium_from_taskbar(reporter: Reporter, kind: str):
    button = taskbar_browser_button(
        r"google chrome|\bchrome\b" if kind == "chrome" else r"microsoft edge|\bedge\b"
    )
    if button is None:
        reporter.step(1, f"{kind} was not found on the taskbar.")
        raise DesktopFailure(1, f"{kind} was not found on the taskbar.")
    pause_ms(80, 160)
    click_control(button)
    window = wait_for_firefox_window(12)
    if window is None:
        pause_ms(150, 280)
        click_control(button)
        window = wait_for_firefox_window(8)
    if window is None:
        raise DesktopFailure(1, f"{kind} did not open.")
    return window


def make_firefox_fullscreen(window) -> None:
    """Fill the monitor as soon as Firefox is open. Do not send F11 twice."""
    if window is None:
        return
    try:
        window.set_focus()
    except Exception:
        pass
    maximize_firefox_window(window)
    pause_ms(80, 140)
    if window_is_fullscreen(window):
        return
    send_keys("{F11}")
    pause_ms(80, 140)


def maximize_firefox_window(window) -> None:
    hwnd = getattr(window, "handle", None)
    if hwnd:
        try:
            import ctypes

            ctypes.windll.user32.ShowWindow(int(hwnd), 3)
            ctypes.windll.user32.SetForegroundWindow(int(hwnd))
        except Exception:
            pass
    maximize = getattr(window, "maximize", None)
    if callable(maximize):
        try:
            maximize()
        except Exception:
            pass


def window_is_fullscreen(window) -> bool:
    if window is None:
        return False
    try:
        box = window.rectangle()
    except Exception:
        return False
    try:
        import ctypes

        screen_w = ctypes.windll.user32.GetSystemMetrics(0)
        screen_h = ctypes.windll.user32.GetSystemMetrics(1)
    except Exception:
        return False
    if screen_w < 8 or screen_h < 8:
        return False
    return (
        box.left <= 2
        and box.top <= 2
        and box.right >= screen_w - 2
        and box.bottom >= screen_h - 2
    )


def dismiss_private_session_message(
    window,
    reporter: Reporter,
    immediate: bool = False,
) -> None:
    """Click Welcome Continue if it is already visible. Do not wait when it is not shown."""
    del immediate
    button = find_welcome_continue_button(window)
    if button is None:
        return
    click_control(button)
    pause_ms(80, 140)


def find_welcome_continue_button(window=None):
    """Find Continue only if it is already on screen. One Button pass, no long tree scan."""
    continue_name = re.compile(r"^continue$", re.IGNORECASE)
    roots = []
    if window is not None:
        roots.append(window)
    try:
        desktop = uia_desktop()
        roots.extend(desktop.windows(class_name="MozillaDialogClass"))
    except Exception:
        pass
    seen = set()
    for root in roots:
        try:
            identity = id(root.element_info)
            if identity in seen:
                continue
            seen.add(identity)
        except Exception:
            pass
        try:
            buttons = root.descendants(control_type="Button")
        except Exception:
            buttons = []
        for control in buttons:
            if continue_name.search(option_label(control)) and is_clickable(control):
                return control
    return None


def taskbar_browser_button(name_pattern: str):
    desktop = uia_desktop()
    trays = []
    for class_name in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
        try:
            tray = desktop.window(class_name=class_name)
            if tray.exists(timeout=0.2):
                trays.append(tray)
        except Exception:
            continue
    matcher = re.compile(name_pattern, re.IGNORECASE)
    for tray in trays:
        try:
            for button in tray.descendants(control_type="Button"):
                name = (button.window_text() or "").strip()
                if matcher.search(name):
                    return button
        except Exception:
            continue
    return None


def taskbar_firefox_button():
    return taskbar_browser_button(r"firefox")


def _usable_browser_window(window) -> bool:
    try:
        if not window.is_visible():
            return False
        box = window.rectangle()
        return (box.right - box.left) > 400 and (box.bottom - box.top) > 300
    except Exception:
        return False


def chromium_window(kind: str):
    desktop = uia_desktop()
    title_skip = "edge" if kind == "chrome" else "google chrome"
    title_want = r"(?i).*(google chrome|tiktok).*" if kind == "chrome" else r"(?i).*(microsoft edge|tiktok).*"
    for kwargs in (
        {"class_name": "Chrome_WidgetWin_1"},
        {"title_re": title_want},
    ):
        try:
            for window in desktop.windows(**kwargs):
                try:
                    if not _usable_browser_window(window):
                        continue
                    title = window_title(window)
                    if title_skip in title.lower() and "tiktok" not in title.lower():
                        continue
                    return window
                except Exception:
                    continue
        except Exception:
            continue
    return None


def wait_for_firefox_window(timeout: float):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        window = firefox_window()
        if window is not None:
            return window
        time.sleep(0.25)
    return None


def firefox_window():
    if _desktop_browser in ("chrome", "edge"):
        return chromium_window(_desktop_browser)
    desktop = uia_desktop()
    auth = authentication_dialog()
    if auth is not None:
        return auth
    for kwargs in (
        {"class_name": "MozillaWindowClass"},
        {"title_re": r"(?i).*mozilla firefox.*"},
    ):
        try:
            for window in desktop.windows(**kwargs):
                try:
                    if window.is_visible():
                        return window
                except Exception:
                    continue
        except Exception:
            continue
    return None


def authentication_dialog(parent=None):
    """The Firefox proxy prompt is a dialog inside the browser, not a separate window."""
    desktop = uia_desktop()
    roots = []
    if parent is not None:
        roots.append(parent)
    try:
        roots.extend(desktop.windows(class_name="MozillaDialogClass"))
    except Exception:
        pass
    try:
        roots.extend(desktop.windows(title_re=r"(?i).*authentication required.*"))
    except Exception:
        pass
    try:
        roots.extend(desktop.windows(class_name="MozillaWindowClass"))
    except Exception:
        pass
    seen = set()
    for root in roots:
        try:
            identity = id(root.element_info)
            if identity in seen:
                continue
            seen.add(identity)
        except Exception:
            pass
        dialog = _proxy_dialog_from(root)
        if dialog is not None:
            return dialog
    return None


def _proxy_dialog_from(root):
    try:
        title = window_title(root)
        if re.search(r"authentication required", title, re.IGNORECASE):
            return root
    except Exception:
        pass
    try:
        for dialog in root.descendants(class_name="MozillaDialogClass"):
            try:
                if dialog.is_visible():
                    return dialog
            except Exception:
                return dialog
    except Exception:
        pass
    try:
        for dialog in root.descendants(auto_id="commonDialogWindow"):
            try:
                if dialog.is_visible():
                    return dialog
            except Exception:
                return dialog
    except Exception:
        pass
    if by_auto_id(root, "password1Textbox") is not None or by_auto_id(root, "loginTextbox") is not None:
        return root
    return None


def fill_proxy_dialog_if_shown(window, reporter: Reporter, timeout: float = 4) -> None:
    dialog = authentication_dialog(window)
    deadline = time.monotonic() + timeout
    while dialog is None and time.monotonic() < deadline:
        time.sleep(0.12)
        dialog = authentication_dialog(firefox_window() or window)
    if dialog is None:
        return
    username, password = credentials_for_country(_proxy_country)
    try:
        pause_ms(80, 160)
        user_box = (
            by_auto_id(dialog, "loginTextbox")
            or named_control(dialog, re.compile(r"^user\s*name$", re.IGNORECASE), timeout=2)
            or first_edit(dialog)
        )
        if user_box is None:
            raise DesktopFailure(1, "The proxy username field was not found.")
        paste_into_field(user_box, username)
        pause_ms(80, 160)
        password_box = (
            by_auto_id(dialog, "password1Textbox")
            or named_control(dialog, re.compile(r"^password$", re.IGNORECASE), timeout=2)
        )
        if password_box is None:
            edits = edits_of(dialog)
            password_box = edits[1] if len(edits) > 1 else None
        if password_box is None:
            raise DesktopFailure(1, "The proxy password field was not found.")
        paste_into_field(password_box, password)
        pause_ms(80, 160)
        check_remember_proxy_password(dialog)
        sign_in = (
            named_control(dialog, re.compile(r"^(sign in|ok|log in|logon)$", re.IGNORECASE), timeout=3)
            or named_control(window, re.compile(r"^(sign in|ok|log in|logon)$", re.IGNORECASE), timeout=1)
        )
        if sign_in is not None:
            click_control(sign_in)
        else:
            send_keys("{ENTER}")
        wait_until_gone(dialog, 6)
        save_proxy_login_if_offered(firefox_main_window() or window)
        reporter.step(1, "Proxy username and password pasted from proxy.txt.")
    finally:
        clear_clipboard()
        username = ""
        password = ""


def check_remember_proxy_password(dialog) -> None:
    try:
        boxes = dialog.descendants(control_type="CheckBox")
    except Exception:
        return
    for box in boxes:
        name = (box.window_text() or "").strip()
        if not REMEMBER_PROXY_PASSWORD.search(name):
            continue
        try:
            if int(box.get_toggle_state()) == 0:
                click_control(box)
        except Exception:
            try:
                click_control(box)
            except Exception:
                return
        return


def save_proxy_login_if_offered(window) -> None:
    if window is None:
        return
    save = named_control(
        window,
        re.compile(r"^save( login| password)?$", re.IGNORECASE),
        timeout=0.8,
        fallback=False,
    )
    if save is None:
        return
    try:
        click_control(save)
    except Exception:
        return


def enable_firefox_proxy_autologin(reporter: Reporter) -> None:
    """Turn on Firefox proxy auto-login in user.js so Authentication Required can stay hidden."""
    profile = default_firefox_profile_dir()
    if profile is None:
        reporter.step(1, "Firefox profile was not found. Proxy login will be pasted if the dialog appears.")
        return
    path = profile / "user.js"
    try:
        write_firefox_user_prefs(path, FIREFOX_PROXY_PREFS)
    except OSError:
        reporter.step(1, "Firefox proxy auto-login could not be written. Proxy login will be pasted if the dialog appears.")
        return
    reporter.step(1, "Firefox proxy auto-login is on. Username and password should not be asked again after they are saved.")


def default_firefox_profile_dir(appdata: Path | None = None) -> Path | None:
    root = appdata or Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox"
    ini_path = root / "profiles.ini"
    try:
        text = ini_path.read_text(encoding="utf-8")
    except OSError:
        return None
    relative = default_profile_path_from_ini(text)
    if not relative:
        return None
    path = Path(relative)
    if not path.is_absolute():
        path = root / path
    return path if path.is_dir() else None


def default_profile_path_from_ini(text: str) -> str:
    sections: list[tuple[str, dict[str, str]]] = []
    current = ""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            if current:
                sections.append((current, values))
            current = line[1:-1]
            values = {}
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    if current:
        sections.append((current, values))
    for name, fields in sections:
        if name.lower().startswith("install") and fields.get("Default"):
            return fields["Default"]
    for _name, fields in sections:
        if fields.get("Default") == "1" and fields.get("Path"):
            return fields["Path"]
    for name, fields in sections:
        if name.lower().startswith("profile") and fields.get("Path"):
            return fields["Path"]
    return ""


def write_firefox_user_prefs(path: Path, prefs: dict[str, bool]) -> None:
    existing = ""
    try:
        existing = path.read_text(encoding="utf-8")
    except OSError:
        existing = ""
    kept: list[str] = []
    names = set(prefs)
    for line in existing.splitlines():
        skip = False
        for name in names:
            if re.search(rf'user_pref\s*\(\s*"{re.escape(name)}"', line):
                skip = True
                break
        if not skip:
            kept.append(line.rstrip())
    while kept and not kept[-1]:
        kept.pop()
    for name, value in prefs.items():
        rendered = "true" if value else "false"
        kept.append(f'user_pref("{name}", {rendered});')
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")


def paste_into_field(control, value: str) -> None:
    """Copy the value and paste it into the focused field, like the recording."""
    click_control(control)
    pause_ms(50, 90)
    select_all()
    pause_ms(30, 60)
    try:
        copy_to_clipboard(value)
        pause_ms(40, 80)
        send_keys("^v")
        pause_ms(50, 90)
        return
    except Exception:
        pass
    try:
        control.set_edit_text(value)
        pause_ms(50, 90)
        return
    except Exception:
        type_human(value, 25, 50)
        pause_ms(50, 90)


def copy_to_clipboard(text: str) -> None:
    import tkinter

    root = tkinter.Tk()
    root.withdraw()
    try:
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
    finally:
        root.destroy()


def clear_clipboard() -> None:
    try:
        copy_to_clipboard(" ")
    except Exception:
        return


def by_auto_id(window, auto_id: str):
    if window is None:
        return None
    try:
        matches = window.descendants(auto_id=auto_id)
        for control in matches:
            try:
                if control.is_visible():
                    return control
            except Exception:
                return control
        if matches:
            return matches[0]
    except Exception:
        pass
    return None


def read_proxy_txt() -> tuple[str, str]:
    from assistant.proxy_pool import read_proxy_txt as load_proxy_txt

    return load_proxy_txt(PROXY_FILE)


TIMEOUT_PAGE = re.compile(
    r"connection has timed out|taking too long to respond|problem loading page|"
    r"server not found|unable to connect|secure connection failed|about:neterror",
    re.IGNORECASE,
)
TIKTOK_HOST_TITLE = re.compile(r"^(www\.)?tiktok\.com/?$", re.IGNORECASE)


def wait_needed(seconds: float) -> None:
    """Short wait FAST_UI cannot skip. Address-bar focus and URL paste need it."""
    if seconds > 0:
        time.sleep(seconds)


def address_bar_control(window):
    if window is None:
        return None
    return (
        by_auto_id(window, "urlbar-input")
        or by_auto_id(window, "urlbar-input-container")
        or by_auto_id(window, "urlbar")
        or named_control(
            window,
            re.compile(r"search with google or enter address|address and search bar", re.IGNORECASE),
            timeout=1,
        )
    )


def signup_url_written(window) -> bool:
    text = address_bar_text(window).lower().replace(" ", "")
    return "signup/phone-or-email/phone" in text


def write_signup_url(firefox) -> bool:
    try:
        firefox.set_focus()
    except Exception:
        pass
    wait_needed(0.2)
    send_keys("^l")
    wait_needed(0.2)
    bar = address_bar_control(firefox)
    if bar is not None:
        click_control(bar)
        wait_needed(0.12)
    send_keys("^a")
    wait_needed(0.08)
    try:
        copy_to_clipboard(SIGNUP_URL)
        wait_needed(0.1)
        send_keys("^v")
        wait_needed(0.2)
    except Exception:
        pass
    if signup_url_written(firefox):
        send_keys("{ENTER}")
        wait_needed(0.2)
        return True
    send_keys("^a")
    wait_needed(0.05)
    for character in SIGNUP_URL:
        type_char(character)
        wait_needed(0.012)
    wait_needed(0.15)
    if not signup_url_written(firefox):
        return False
    send_keys("{ENTER}")
    wait_needed(0.2)
    return True


def open_signup_url(window, reporter: Reporter, secrets: list[str]) -> None:
    """Type the phone signup URL in the address bar and load it."""
    firefox = firefox_main_window() or firefox_window() or window
    try:
        written = write_signup_url(firefox)
    finally:
        clear_clipboard()
    firefox = firefox_main_window() or firefox_window() or firefox
    if not written and not signup_url_written(firefox):
        fail(firefox, reporter, 1, "The signup URL was not written in the address bar.", secrets)
    reporter.step(1, f"Wrote {SIGNUP_URL} in the address bar.")


def retry_open_signup(reporter: Reporter, secrets: list[str]):
    window = firefox_main_window() or firefox_window()
    for attempt in range(1, 4):
        reporter.step(1, f"TikTok signup timed out. Retry {attempt} of 3.")
        window = firefox_main_window() or firefox_window() or window
        dismiss_private_session_message(window, reporter)
        if _firefox_proxy_session is None:
            fill_proxy_dialog_if_shown(firefox_window() or window, reporter, timeout=8)
        window = firefox_main_window() or firefox_window() or window
        if wait_for_phone_form(window, 30):
            return window
        window = firefox_main_window() or firefox_window() or window
    fail(window, reporter, 1, "TikTok signup did not open.", secrets)
    return window


def open_tiktok_from_bookmark(window, reporter: Reporter, secrets: list[str]) -> None:
    firefox = firefox_main_window() or firefox_window() or window
    try:
        firefox.set_focus()
    except Exception:
        pass
    pause_ms(120, 220)
    click_tiktok_toolbar_bookmark(firefox, reporter, secrets)
    reporter.step(1, "TikTok bookmark opened.")


def click_tiktok_toolbar_bookmark(window, reporter: Reporter, secrets: list[str]) -> None:
    firefox = firefox_main_window() or firefox_window() or window
    bookmark = find_tiktok_bookmark(firefox)
    if bookmark is None:
        send_keys("^+b")
        pause_ms(180, 300)
        bookmark = find_tiktok_bookmark(firefox_main_window() or firefox)
    if bookmark is None:
        bookmark = open_tiktok_from_bookmarks_menu(firefox)
    if bookmark is None:
        fail(firefox, reporter, 1, "The TikTok bookmark was not found.", secrets)
    click_bookmark_icon(bookmark)
    pause_ms(150, 280)


def retry_open_tiktok(reporter: Reporter, secrets: list[str]):
    """If TikTok times out, click Back then the TikTok bookmark, up to 3 times."""
    window = firefox_main_window() or firefox_window()
    for attempt in range(1, 4):
        reporter.step(1, f"TikTok connection timed out. Retry {attempt} of 3.")
        click_firefox_back(window, reporter)
        fill_proxy_dialog_if_shown(firefox_window() or window, reporter, timeout=3)
        window = firefox_main_window() or firefox_window() or window
        click_tiktok_toolbar_bookmark(window, reporter, secrets)
        reporter.step(1, "TikTok bookmark opened.")
        fill_proxy_dialog_if_shown(firefox_window() or window, reporter, timeout=3)
        window = wait_for_tiktok(reporter, secrets, timeout=30, required=False)
        if window is not None:
            return window
        window = firefox_main_window() or firefox_window() or window
    fail(window, reporter, 1, "TikTok did not open.", secrets)
    return window


def click_firefox_back(window, reporter: Reporter) -> None:
    firefox = firefox_main_window() or firefox_window() or window
    if firefox is None:
        return
    try:
        firefox.set_focus()
    except Exception:
        pass
    pause_ms(80, 160)
    back = (
        by_auto_id(firefox, "back-button")
        or named_control(firefox, re.compile(r"^back$", re.IGNORECASE), timeout=1)
        or named_control(firefox, re.compile(r"go back", re.IGNORECASE), timeout=0.5)
    )
    if back is not None and is_clickable(back):
        click_control(back)
    else:
        send_keys("%{LEFT}")
    pause_ms(150, 280)
    reporter.step(1, "Back arrow clicked.")


def tiktok_timeout_page(window) -> bool:
    if window is None:
        return False
    return bool(TIMEOUT_PAGE.search(window_title(window)))


def tiktok_signup_open(window) -> bool:
    if window is None or tiktok_timeout_page(window):
        return False
    title = window_title(window)
    if re.search(r"sign up", title, re.IGNORECASE) and re.search(r"tiktok", title, re.IGNORECASE):
        return True
    url = address_bar_text(window).lower().replace(" ", "")
    return "signup/phone-or-email/phone" in url


def tiktok_page_open(window) -> bool:
    if window is None or tiktok_timeout_page(window):
        return False
    title = window_title(window).strip()
    if TIKTOK_HOST_TITLE.fullmatch(title):
        return False
    return bool(re.search(r"tiktok", title, re.IGNORECASE))


def address_bar_text(window) -> str:
    if window is None:
        return ""
    bar = (
        by_auto_id(window, "urlbar-input")
        or by_auto_id(window, "urlbar")
        or named_control(
            window,
            re.compile(r"search with google or enter address", re.IGNORECASE),
            timeout=0.2,
        )
    )
    if bar is None:
        return ""
    for reader in (
        lambda: bar.get_value(),
        lambda: bar.window_text(),
        lambda: getattr(bar.element_info, "name", None),
    ):
        try:
            value = reader()
        except Exception:
            continue
        if value:
            return str(value)
    return ""


def open_tiktok_from_bookmarks_menu(window):
    menu = (
        by_auto_id(window, "bookmarks-menu-button")
        or named_control(window, re.compile(r"^bookmarks$", re.IGNORECASE), timeout=2)
    )
    if menu is None or not is_clickable(menu):
        return None
    click_control(menu)
    pause_ms(250, 450)
    return find_tiktok_bookmark(firefox_main_window() or window)


def find_tiktok_bookmark(window):
    if window is None:
        return None
    name = re.compile(r"tiktok", re.IGNORECASE)
    found = []
    for auto_id in ("PersonalToolbar", "PlacesToolbarItems", "PlacesToolbar", "nav-bar"):
        toolbar = by_auto_id(window, auto_id)
        if toolbar is None:
            continue
        found.extend(_named_clickable(toolbar, name))
    if not found:
        for control_type in ("Button", "Hyperlink", "MenuItem", "TreeItem"):
            for control in safe_descendants(window, control_type=control_type):
                text = (control.window_text() or "").strip()
                label = (getattr(control.element_info, "name", None) or "").strip()
                if name.search(text) or name.search(label):
                    found.append(control)
    toolbar_hits = [control for control in found if is_toolbar_bookmark(window, control)]
    clickable = [control for control in toolbar_hits + found if is_clickable(control)]
    if not clickable:
        return None
    preferred = [control for control in clickable if is_toolbar_bookmark(window, control)] or clickable
    return max(preferred, key=_control_area)


def _named_clickable(root, pattern: re.Pattern) -> list:
    hits = []
    for control in safe_descendants(root):
        text = (control.window_text() or "").strip()
        label = (getattr(control.element_info, "name", None) or "").strip()
        if pattern.search(text) or pattern.search(label):
            hits.append(control)
    return hits


def _control_area(control) -> int:
    try:
        box = control.rectangle()
    except Exception:
        return 0
    return max(0, box.right - box.left) * max(0, box.bottom - box.top)


def click_bookmark_icon(control) -> None:
    """Click the middle of the bookmark icon, not the corner that opens Edit bookmark."""
    try:
        box = control.rectangle()
    except Exception:
        click_control(control)
        return
    width = box.right - box.left
    height = box.bottom - box.top
    if width < 8 or height < 8:
        click_control(control)
        return
    inset_x = max(8, int(width * 0.2))
    inset_y = max(6, int(height * 0.25))
    x = box.left + min(max(inset_x, int(width * 0.45)), width - inset_x)
    y = box.top + height // 2
    x = min(max(x, box.left + inset_x), box.right - inset_x)
    y = min(max(y, box.top + inset_y), box.bottom - inset_y)
    from pywinauto.mouse import click

    click(coords=(x, y))


def is_toolbar_bookmark(window, control) -> bool:
    if not is_clickable(control):
        return False
    try:
        window_box = window.rectangle()
        box = control.rectangle()
    except Exception:
        return False
    mid_y = (box.top + box.bottom) / 2
    return window_box.top <= mid_y <= window_box.top + 180


def firefox_main_window():
    if _desktop_browser in ("chrome", "edge"):
        return chromium_window(_desktop_browser)
    desktop = uia_desktop()
    try:
        for window in desktop.windows(class_name="MozillaWindowClass"):
            try:
                title = window_title(window)
                if re.search(r"authentication required", title, re.IGNORECASE):
                    continue
                if window.is_visible():
                    return window
            except Exception:
                continue
    except Exception:
        return None
    return None


def wait_for_tiktok(
    reporter: Reporter,
    secrets: list[str],
    timeout: float = 45,
    required: bool = True,
):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        window = firefox_window()
        if window is not None:
            if tiktok_timeout_page(window):
                reporter.step(1, "TikTok connection timed out.")
                if required:
                    fail(window, reporter, 1, "TikTok did not open.", secrets)
                return None
            if tiktok_signup_open(window):
                return window
        time.sleep(0.2)
    window = firefox_window()
    if required:
        fail(window, reporter, 1, "TikTok did not open.", secrets)
    return None


def click_log_in(window, reporter: Reporter, secrets: list[str]) -> None:
    login = named_control(window, re.compile(r"^log in$", re.IGNORECASE), timeout=8)
    if login is None:
        login = named_control(window, re.compile(r"^log in to tiktok$", re.IGNORECASE), timeout=2)
    if login is None:
        fail(window, reporter, 3, "Log in was not found.", secrets)
    click_control(login)
    pause_ms(400, 700)
    reporter.step(3, "Log in selected.")


def select_sign_up(window, reporter: Reporter, secrets: list[str]) -> None:
    pause_ms(250, 400)
    link = signup_control(window)
    if link is None:
        fail(window, reporter, 3, "Sign up option was not found.", secrets)
    click_control(link)
    pause_ms(400, 700)
    reporter.step(3, "Sign up selected.")


def open_phone_form(window, reporter: Reporter, secrets: list[str]) -> None:
    """The phone signup URL already shows Month, Day, and Year. Do not click Use phone or email."""
    if phone_form_visible(window) or wait_for_phone_form(window, 6):
        return
    fail(window, reporter, 2, "Phone signup form did not open.", secrets)


def fill_signup_form(window, customer: SignupDetails, reporter: Reporter) -> None:
    secrets = customer.secrets
    try:
        select_combo_value(window, COMBO_MONTH, customer.month_name, "month")
        select_combo_value(window, COMBO_DAY, str(customer.day), "day")
        select_combo_value(window, COMBO_YEAR, str(customer.year), "year")
        if not country_matches(window, customer.calling_code):
            select_country(window, customer)
        fill_phone_number(window, customer)
    except DesktopFailure as exc:
        fail(window, reporter, exc.step, exc.message, secrets)
    except StepFailure:
        raise
    except Exception as exc:
        message = mask_text(str(exc), secrets)
        fail(window, reporter, 2, f"Signup form could not be completed. {message}", secrets)
    reporter.step(
        2,
        "Required fields completed: birthday, country code, "
        f"phone {customer.masked_phone}.",
    )


def select_combo_value(window, combo_name: re.Pattern, value: str, kind: str) -> None:
    """Open the birthday list with the mouse, then wheel the open options."""
    del combo_name
    combo = wait_for_birthday_combo(window, kind, timeout=4)
    if combo is None:
        raise DesktopFailure(2, "A birthday list was not found.")
    if combo_shows_value(combo, value, kind):
        return
    pause_ms(50, 90)
    list_box, viewport, point = open_birthday_list(window, combo, kind)
    clicked_target = False
    last_visible: list[str] = []
    unchanged = 0
    deadline = time.monotonic() + (45 if kind == "year" else 16 if kind == "day" else 10)
    while time.monotonic() < deadline:
        if combo_shows_value(combo, value, kind):
            return
        list_box = typed_options_list(window, kind) or list_box
        viewport, point = hover_open_dropdown(combo, list_box, window, point)
        if not options_list_open(list_box, combo, window):
            list_box = wait_for_open_options(window, combo, kind, list_box, 0.5)
            viewport, point = hover_open_dropdown(combo, list_box, window, point)
            if options_list_open(list_box, combo, window):
                continue
            if clicked_target:
                return
            list_box, viewport, point = open_birthday_list(window, combo, kind)
            continue
        option = find_visible_option(list_box or window, value, kind, viewport, combo)
        if option is not None:
            if not option_ready_to_click(option, viewport, combo):
                wheel_at(point, option_edge_direction(option, viewport) * 3)
                pause_ms(30, 50)
                continue
            click_option_in_viewport(option, viewport, combo)
            clicked_target = True
            pause_ms(100, 180)
            combo = wait_for_birthday_combo(window, kind, timeout=0.4) or combo
            if combo_shows_value(combo, value, kind):
                return
            list_box = typed_options_list(window, kind)
            if not options_list_open(list_box, combo, window):
                return
            continue
        visible = visible_option_labels(list_box or window, viewport)
        direction = wheel_direction(kind, value, visible)
        notches = 2 if direction == 0 else wheel_notches(kind, value, visible)
        if direction == 0:
            direction = -1
        if visible == last_visible:
            unchanged += 1
            if unchanged >= 3:
                direction = -direction
                unchanged = 0
        else:
            unchanged = 0
            last_visible = list(visible)
        viewport, point = hover_open_dropdown(combo, list_box, window, point)
        wheel_at(point, direction * notches)
        pause_ms(18, 35)
    if clicked_target or combo_shows_value(combo, value, kind):
        return
    raise DesktopFailure(2, f"The birthday value {value} was not found.")


def open_birthday_list(window, combo, kind: str):
    """Click the combo until the Month/Day/Year options are actually on screen."""
    mouse_click_combo(combo)
    pause_ms(80, 140)
    viewport, point = hover_open_dropdown(combo, None, window)
    list_box = wait_for_options_list(window, kind, timeout=1.5)
    list_box = wait_for_open_options(window, combo, kind, list_box, 0.6)
    if options_list_open(list_box, combo, window):
        viewport, point = hover_open_dropdown(combo, list_box, window, point)
        return list_box, viewport, point
    mouse_click_combo(combo)
    pause_ms(80, 140)
    viewport, point = hover_open_dropdown(combo, None, window)
    list_box = wait_for_options_list(window, kind, timeout=1.5)
    list_box = wait_for_open_options(window, combo, kind, list_box, 0.6)
    viewport, point = hover_open_dropdown(combo, list_box, window, point)
    return list_box, viewport, point


def wait_for_open_options(window, combo, kind: str, list_box, timeout: float):
    deadline = time.monotonic() + timeout
    while True:
        list_box = typed_options_list(window, kind) or list_box
        if options_list_open(list_box, combo, window):
            return list_box
        if time.monotonic() >= deadline:
            return list_box
        time.sleep(0.08)


def options_list_open(list_box, combo, window) -> bool:
    """True only when several option rows are visible under the combo."""
    if list_box is None or not usable_options_list(list_box):
        return False
    try:
        if hasattr(list_box, "is_visible") and not list_box.is_visible():
            return False
    except Exception:
        pass
    viewport = dropdown_viewport(list_box, combo, window)
    return len(visible_option_labels(list_box, viewport)) >= 2


def hover_open_dropdown(combo, list_box, window, point=None):
    """Move the OS mouse onto the open list under the combo, then it can wheel."""
    viewport = dropdown_viewport(list_box, combo, window)
    point = viewport_center(viewport) or point or safe_list_scroll_point(combo)
    hover_visible_option(list_box, point, viewport)
    if point is not None and not point_on_taskbar(point):
        from pywinauto.mouse import move

        move(coords=point)
    return viewport, point


def wait_for_options_list(window, kind: str, timeout: float):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = typed_options_list(window, kind)
        if found is not None:
            return found
        time.sleep(0.08)
    return None


def typed_options_list(window, kind: str):
    prefix = f"{kind.capitalize()}-options"
    container_id = f"{prefix}-list-container"
    found = by_auto_id(window, container_id)
    if usable_options_list(found):
        return found
    try:
        lists = window.descendants(control_type="List")
    except Exception:
        lists = []
    for control in lists:
        auto_id = (getattr(control.element_info, "automation_id", "") or "")
        if auto_id == container_id or auto_id.startswith(prefix):
            if usable_options_list(control):
                return control
    item = first_option_item(window, kind)
    if item is None:
        return None
    try:
        parent = item.parent()
    except Exception:
        parent = None
    if usable_options_list(parent):
        return parent
    if usable_options_list(item):
        return item
    return parent or item


def first_option_item(window, kind: str):
    prefix = f"{kind.capitalize()}-options-item-"
    for control in list_items(window):
        auto_id = (getattr(control.element_info, "automation_id", "") or "")
        label = option_label(control)
        if auto_id.startswith(prefix):
            return control
        if kind == "month" and month_index_from_label(label) is not None:
            return control
        if kind == "day" and label.isdigit() and 1 <= int(label) <= 31:
            return control
        if kind == "year" and re.fullmatch(r"(19|20)\d{2}", label):
            return control
    return None


def usable_options_list(control) -> bool:
    box = rect_tuple(control)
    return box is not None and box[3] - box[1] >= 40 and box[1] < work_area_bottom()


def list_items(root) -> list:
    if root is None:
        return []
    for control_type in ("ListItem", "MenuItem"):
        try:
            items = list(root.descendants(control_type=control_type))
        except Exception:
            items = []
        if items:
            return items
        try:
            if getattr(root.element_info, "control_type", "") == control_type:
                return [root]
        except Exception:
            pass
    return []


def find_list_option(root, value: str, kind: str):
    if root is None:
        return None
    for control in list_items(root):
        if option_matches(control, value, kind):
            return control
    return None


def find_visible_option(root, value: str, kind: str, viewport, combo=None):
    """The on-screen row for this birthday value, not an off-screen UIA node."""
    if root is None:
        return None
    for control in list_items(root):
        if not option_matches(control, value, kind):
            continue
        if not option_in_viewport(control, viewport):
            continue
        if visible_option_point(control, viewport, combo) is None:
            continue
        return control
    return None


def option_matches(control, value: str, kind: str) -> bool:
    auto_id = getattr(getattr(control, "element_info", None), "automation_id", "") or ""
    label = option_label(control)
    if kind == "month":
        target = month_index_from_label(value)
        if target is not None and (
            auto_id == f"Month-options-item-{target}"
            or month_index_from_label(label) == target
        ):
            return True
    if kind == "day" and value.isdigit() and auto_id == f"Day-options-item-{int(value) - 1}":
        return True
    if kind == "year" and auto_id.startswith("Year-options-item-") and label == value:
        return True
    return bool(label) and bool(exact_name(value).search(label))


def option_label(control) -> str:
    text = (control.window_text() or "").strip()
    name = (getattr(control.element_info, "name", None) or "").strip()
    return text or name


def visible_option_labels(root, viewport=None) -> list[str]:
    labels = []
    for control in list_items(root):
        label = option_label(control)
        if not label or not click_point(control):
            continue
        if viewport is not None and not option_in_viewport(control, viewport):
            continue
        labels.append(label)
        if len(labels) >= 12:
            break
    return labels


def hover_visible_option(list_box, fallback_point, viewport=None) -> None:
    from pywinauto.mouse import move

    if list_box is not None:
        for control in list_items(list_box):
            if not option_label(control):
                continue
            if not option_in_viewport(control, viewport):
                continue
            point = visible_option_point(control, viewport)
            if point is None:
                continue
            move(coords=point)
            return
    if fallback_point is not None and not point_on_taskbar(fallback_point):
        move(coords=fallback_point)


def option_in_viewport(option, viewport) -> bool:
    if option is None:
        return False
    if viewport is None:
        point = click_point(option)
        return point is not None and not point_on_taskbar(point)
    try:
        item = option.rectangle()
    except Exception:
        return False
    left, top, right, bottom = viewport
    mid_x = (item.left + item.right) / 2
    mid_y = (item.top + item.bottom) / 2
    if mid_y >= work_area_bottom() - 12:
        return False
    if left + 2 <= mid_x <= right - 2 and top + 2 <= mid_y <= bottom - 2:
        return True
    visible_top = max(item.top, top)
    visible_bottom = min(item.bottom, bottom, work_area_bottom() - 12)
    return visible_bottom - visible_top >= 16 and left <= mid_x <= right


def option_ready_to_click(option, viewport, combo=None) -> bool:
    """True when enough of the row is on screen to click the month/year, not a sliver."""
    if visible_option_point(option, viewport, combo) is None:
        return False
    try:
        item = option.rectangle()
    except Exception:
        return False
    if viewport is None:
        return True
    _left, top, _right, bottom = viewport
    visible_top = max(item.top, top)
    visible_bottom = min(item.bottom, bottom, work_area_bottom() - 12)
    return visible_bottom - visible_top >= 24


def option_edge_direction(option, viewport) -> int:
    """Wheel the clipped row toward the middle of the open list."""
    if viewport is None:
        return -1
    try:
        item = option.rectangle()
    except Exception:
        return -1
    _left, top, _right, bottom = viewport
    mid = (item.top + item.bottom) / 2
    return 1 if mid < (top + bottom) / 2 else -1


def click_option_in_viewport(option, viewport, combo=None) -> None:
    point = visible_option_point(option, viewport, combo)
    if point is None:
        return
    from pywinauto.mouse import click, move

    move(coords=point)
    pause_ms(40, 80)
    click(coords=point)


def visible_option_point(option, viewport, combo=None):
    try:
        item = option.rectangle()
    except Exception:
        return None
    if viewport is None:
        point = click_point(option)
        if point is None or point_on_taskbar(point):
            return None
        if combo_covers_point(combo, point):
            return None
        return point
    left, top, right, bottom = viewport
    vis_left = max(item.left, left) + 4
    vis_right = min(item.right, right) - 4
    vis_top = max(item.top, top) + 2
    vis_bottom = min(item.bottom, bottom, work_area_bottom() - 16) - 2
    if vis_right - vis_left < 8 or vis_bottom - vis_top < 8:
        return None
    x = (vis_left + vis_right) // 2
    y = (vis_top + vis_bottom) // 2
    if point_on_taskbar((x, y)) or y > bottom - 4:
        return None
    if combo_covers_point(combo, (x, y)):
        return None
    return (x, y)


def combo_covers_point(combo, point) -> bool:
    if combo is None or point is None:
        return False
    box = rect_tuple(combo)
    if box is None:
        return False
    x, y = point
    return box[0] - 2 <= x <= box[2] + 2 and box[1] - 2 <= y <= box[3] + 2


def dropdown_viewport(list_box, combo, window):
    """Visible ~400px list under the combo, like year. Never Gecko's full Day/Year stack."""
    combo_box = rect_tuple(combo)
    if combo_box is None:
        return None
    work_bottom = work_area_bottom() - 12
    left, top, right, bottom = combo_box
    expected = (left - 10, bottom, right + 24, min(bottom + 400, work_bottom))
    if expected[3] - expected[1] >= 80:
        return expected
    window_box = rect_tuple(window)
    up_top = top - 400
    if window_box is not None:
        up_top = max(up_top, window_box[1] + 60)
    return (left - 10, max(up_top, 40), right + 24, min(top, work_bottom))


def viewport_center(viewport):
    if viewport is None:
        return None
    left, top, right, bottom = viewport
    if right - left < 8 or bottom - top < 8:
        return None
    x = left + (right - left) // 2
    y = top + (bottom - top) * 2 // 5
    if point_on_taskbar((x, y)) or y > bottom - 12:
        y = min(top + 48, work_area_bottom() - 28)
    if y < 8:
        return None
    return (x, y)


def rect_tuple(control):
    if control is None:
        return None
    try:
        box = control.rectangle()
    except Exception:
        return None
    return (box.left, box.top, box.right, box.bottom)


def work_area_bottom() -> int:
    global _WORK_AREA_BOTTOM
    if _WORK_AREA_BOTTOM:
        return _WORK_AREA_BOTTOM
    bottoms: list[int] = []
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        area = RECT()
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(area), 0):
            bottoms.append(area.bottom)
    except Exception:
        pass
    try:
        tray = uia_desktop().window(class_name="Shell_TrayWnd")
        if tray.exists(timeout=0.2):
            bottoms.append(tray.rectangle().top)
    except Exception:
        pass
    _WORK_AREA_BOTTOM = min(bottoms) if bottoms else 1080
    return _WORK_AREA_BOTTOM


def point_on_taskbar(point) -> bool:
    if point is None:
        return False
    return point[1] >= work_area_bottom() - 4


def combo_shows_value(combo, value: str, kind: str) -> bool:
    label = combo_current_value(combo).lower()
    if value.lower() in label:
        return True
    if kind == "month" and len(value) >= 3 and value[:3].lower() in label:
        return True
    return False


def combo_current_value(combo) -> str:
    for reader in (
        lambda: combo.get_value(),
        lambda: (combo.legacy_properties() or {}).get("Value"),
        lambda: option_label(combo),
    ):
        try:
            text = reader()
        except Exception:
            continue
        if text:
            return str(text).strip()
    return option_label(combo)


def birthday_values_visible(window, customer: SignupDetails) -> bool:
    month, day, year = birthday_combos(window)
    if month is None or day is None or year is None:
        return False
    return (
        combo_contains_value(month, customer.month_name, "month")
        and combo_contains_value(day, str(customer.day), "day")
        and combo_contains_value(year, str(customer.year), "year")
    )


def combo_contains_value(combo, value: str, kind: str) -> bool:
    if combo_shows_value(combo, value, kind):
        return True
    try:
        children = combo.children()
    except Exception:
        return False
    for child in children:
        if combo_shows_value(child, value, kind):
            return True
    return False


def month_index_from_label(label: str):
    text = (label or "").strip()
    if text in MONTH_NAMES:
        return MONTH_NAMES.index(text)
    for index, name in enumerate(MONTH_NAMES):
        if text.lower() == name.lower() or text.lower() == name[:3].lower():
            return index
    return None


def wheel_direction(kind: str, value: str, visible: list[str]) -> int:
    """Negative is wheel down, as in the recording."""
    if not visible:
        return -1
    if kind == "day" and value.isdigit():
        numbers = [int(label) for label in visible if label.isdigit()]
        if not numbers:
            return -1
        target = int(value)
        if max(numbers) < target:
            return -1
        if min(numbers) > target:
            return 1
        return 0
    if kind == "year" and value.isdigit():
        numbers = [int(label) for label in visible if label.isdigit() and len(label) == 4]
        if not numbers:
            return -1
        target = int(value)
        if min(numbers) > target:
            return -1
        if max(numbers) < target:
            return 1
        return 0
    if kind == "month":
        target = month_index_from_label(value)
        seen = [index for index in (month_index_from_label(label) for label in visible) if index is not None]
        if target is None or not seen:
            return -1
        if max(seen) < target:
            return -1
        if min(seen) > target:
            return 1
        return 0
    return -1


def wheel_notches(kind: str, value: str, visible: list[str]) -> int:
    """Scroll farther when the target year is still far above or below the open list."""
    if kind == "year" and value.isdigit():
        numbers = [int(label) for label in visible if label.isdigit() and len(label) == 4]
        if not numbers:
            return 16
        gap = min(abs(int(value) - min(numbers)), abs(int(value) - max(numbers)))
        if gap > 30:
            return 16
        if gap > 12:
            return 8
        if gap > 4:
            return 4
        return 2
    if kind == "month":
        target = month_index_from_label(value)
        seen = [index for index in (month_index_from_label(label) for label in visible) if index is not None]
        if target is None or not seen:
            return 4
        if max(seen) < target:
            return min(6, max(2, target - max(seen)))
        if min(seen) > target:
            return min(6, max(2, min(seen) - target))
        return 2
    if kind == "day" and value.isdigit():
        numbers = [int(label) for label in visible if label.isdigit()]
        if not numbers:
            return 6
        target = int(value)
        if max(numbers) < target:
            return min(8, max(2, target - max(numbers)))
        if min(numbers) > target:
            return min(8, max(2, min(numbers) - target))
        return 2
    return 3


def center_of(control):
    if control is None:
        return None
    try:
        box = control.rectangle()
    except Exception:
        return None
    width = box.right - box.left
    height = box.bottom - box.top
    if width < 8 or height < 8:
        return None
    return (box.left + width // 2, box.top + height // 2)


def safe_list_scroll_point(combo):
    try:
        box = combo.rectangle()
    except Exception:
        return None
    x = box.left + max(8, (box.right - box.left) // 2)
    y = min(box.bottom + 80, work_area_bottom() - 28)
    if y <= box.bottom + 8:
        y = max(box.top - 80, 40)
    if x < 8 or y < 8 or point_on_taskbar((x, y)):
        return None
    return (x, y)


def wheel_at(point, distance: int) -> None:
    from pywinauto.mouse import scroll

    if point is None or point_on_taskbar(point):
        return
    scroll(coords=point, wheel_dist=distance)


def exact_name(value: str) -> re.Pattern:
    return re.compile(rf"^{re.escape(value)}$")


def find_send_code_button(window):
    firefox = firefox_main_window() or firefox_window() or window
    for timeout, pattern in (
        (2.5, re.compile(r"^send code$", re.IGNORECASE)),
        (1, re.compile(r"^resend$", re.IGNORECASE)),
        (1, re.compile(r"send code|resend", re.IGNORECASE)),
    ):
        found = named_control(firefox, pattern, timeout=timeout)
        if found is not None and is_clickable(found):
            return found
    for control in safe_descendants(firefox, control_type="Button"):
        label = option_label(control)
        if re.search(r"send code|resend", label, re.IGNORECASE) and is_clickable(control):
            return control
    return None


def country_matches(window, calling_code: str) -> bool:
    marker = f"+{calling_code}"
    button = country_code_button(window)
    return button is not None and marker in option_label(button)


def country_code_button(window):
    if window is None:
        return None
    try:
        buttons = window.descendants(control_type="Button")
    except Exception:
        return None
    fallback = None
    for control in buttons:
        label = option_label(control)
        if re.search(r"phone country code", label, re.IGNORECASE):
            return control
        if fallback is None and re.search(r"\+\d", label):
            fallback = control
    return fallback


def select_country(window, customer: SignupDetails) -> None:
    deadline = time.monotonic() + 5
    button = country_code_button(window)
    while button is None and time.monotonic() < deadline:
        time.sleep(0.08)
        button = country_code_button(window)
    if button is None:
        raise DesktopFailure(2, "The country code button was not found.")
    pause_ms(100, 180)
    click_control(button)
    pause_ms(100, 180)
    search = typed_control(window, re.compile(r"^search$", re.IGNORECASE), "Edit", timeout=3)
    if search is not None:
        click_control(search)
        pause_ms(50, 90)
        prefix = customer.country[:4] if len(customer.country) > 4 else customer.country
        type_human(prefix, 30, 60)
        pause_ms(150, 250)
    option = typed_control(
        window,
        re.compile(
            rf"{re.escape(customer.country)}\s*\+\s*{re.escape(customer.calling_code)}",
            re.IGNORECASE,
        ),
        "ListItem",
        timeout=5,
    )
    if option is None:
        option = typed_control(
            window,
            re.compile(
                rf"{re.escape(customer.country)}\s*\+\s*{re.escape(customer.calling_code)}",
                re.IGNORECASE,
            ),
            "Button",
            timeout=1,
        )
    if option is None:
        raise DesktopFailure(2, "The country option was not found.")
    click_control(option)
    pause_ms(100, 180)


def request_verification_code(
    window,
    reporter: Reporter,
    secrets: list[str],
    input_func=input,
) -> str:
    del input_func
    window = firefox_main_window() or firefox_window() or window
    try:
        window.set_focus()
    except Exception:
        pass
    pause_ms(80, 150)
    guard(window, reporter, 3, secrets)
    button = find_send_code_button(window)
    if button is None:
        fail(window, reporter, 3, "Send code was not found.", secrets)
    pause_ms(350, 550)
    if not is_enabled(button):
        fail(window, reporter, 3, "Form validation error.", secrets)
    reporter.step(3, "Sending the verification code.")
    click_control(button)
    reporter.step(
        3,
        f"Waiting {SEND_CODE_RESULT_WAIT_S} seconds for TikTok to show the sent-code countdown.",
    )
    time.sleep(SEND_CODE_RESULT_WAIT_S)
    wait_for_site_response(window, timeout=8)
    outcome = classify_send_response(window)
    if outcome == "captcha":
        if not wait_for_operator(window, reporter, 3):
            fail(window, reporter, 3, "Human verification is still required.", secrets)
        wait_for_site_response(window, timeout=10)
        outcome = classify_send_response(window)
        if outcome == "captcha":
            fail(window, reporter, 3, "Human verification is still required.", secrets)
    if outcome != "sent":
        fail(window, reporter, 4, send_message(outcome), secrets)
    reporter.step(4, "Verification code requested successfully.")
    return "sent"


def submit_verification_code(window, reporter: Reporter, code: str, customer: SignupDetails) -> bool:
    secrets = customer.secrets
    box = named_control(window, re.compile(r"6-digit code|enter 6-digit|verification code", re.IGNORECASE), timeout=12)
    if box is None:
        fail(window, reporter, 8, "The verification code field was not found.", secrets)
    try:
        click_control(box)
        pause_ms(140, 260)
        type_human(code, 90, 160)
    except Exception as exc:
        message = mask_text(str(exc), secrets).replace(code, "******")
        fail(window, reporter, 8, f"Verification code could not be entered. {message}", secrets)
    button = named_control(window, re.compile(r"^next$", re.IGNORECASE), timeout=5)
    if button is None:
        fail(window, reporter, 8, "The Next button was not found.", secrets)
    if not is_enabled(button):
        fail(window, reporter, 8, "Form validation error. The code was not submitted.", secrets)
    previous = window_title(window)
    click_control(button)
    pause_ms(800, 1400)
    wait_for_site_response(window)
    if captcha_visible(window) and not wait_for_operator(window, reporter, 8):
        fail(window, reporter, 8, "Human verification is still required.", secrets)
    blob = visible_blob(window)
    title = window_title(window)
    if RATE_LIMIT_TEXT.search(blob):
        fail(window, reporter, 8, "Verification request blocked by the website.", secrets)
    if CODE_ERROR.search(blob):
        fail(window, reporter, 8, "TikTok returned a verification error.", secrets)
    if ACCOUNT_CONFIRMED.search(blob):
        reporter.step(8, "TikTok confirmed the account.")
        return True
    if FOLLOW_UP.search(blob) or (title != previous and "phone" not in title.lower()):
        reporter.step(8, "Verification succeeded. TikTok showed a follow-up screen.")
        return False
    if captcha_visible(window):
        fail(window, reporter, 8, "Human verification is still required.", secrets)
    fail(window, reporter, 8, "Unknown error requiring investigation.", secrets)
    return False


def send_message(outcome: str) -> str:
    return {
        "blocked": "Verification request blocked by the website.",
        "validation": "Form validation error.",
        "captcha": "Human verification is still required.",
        "unknown": "Unknown error requiring investigation.",
    }.get(outcome, "Unknown error requiring investigation.")


def classify_send_response(window) -> str:
    blob = visible_blob(window)
    if RATE_LIMIT_TEXT.search(blob):
        return "blocked"
    if captcha_visible(window):
        return "captcha"
    if re.search(
        r"resend|code sent|sent to your phone|sms sent|\b\d+\s*s\b|\b[1-6]?\d\s*seconds?\b",
        blob,
        re.IGNORECASE,
    ):
        return "sent"
    button = named_control(window, re.compile(r"send code|resend|\d+\s*s", re.IGNORECASE), timeout=0.5)
    text = (button.window_text() if button is not None else "") or ""
    if text and "send code" not in text.lower() and re.search(r"\d", text):
        return "sent"
    if re.search(r"enter a valid|invalid phone|phone number is invalid", blob, re.IGNORECASE):
        return "validation"
    return "unknown"


def wait_for_site_response(window, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        blob = visible_blob(window)
        if re.search(
            r"resend|code sent|try again later|too many|captcha|verify to continue|"
            r"invalid phone|incorrect|expired code|6-digit|\b\d+\s*s\b",
            blob,
            re.IGNORECASE,
        ):
            return
        if captcha_visible(window) or RATE_LIMIT_TEXT.search(blob):
            return
        time.sleep(0.15)


def guard(window, reporter: Reporter, step: int, secrets: list[str] | None) -> None:
    blob = visible_blob(window)
    if RATE_LIMIT_TEXT.search(blob):
        fail(window, reporter, step, "Request temporarily blocked by the website.", secrets)
    if CAPTCHA_TEXT.search(blob) and not wait_for_operator(window, reporter, step):
        fail(window, reporter, step, "Human verification is still required.", secrets)


def wait_for_operator(window, reporter: Reporter, step: int) -> bool:
    if not captcha_visible(window):
        return True
    reporter.step(
        step,
        "Human verification required. Complete it in the Firefox window, then press Enter.",
    )
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if not captcha_visible(window):
            reporter.step(step, "Human verification is no longer visible.")
            return True
        if enter_pressed():
            break
        time.sleep(0.3)
    if captcha_visible(window):
        return False
    reporter.step(step, "Human verification is no longer visible.")
    return True


def captcha_visible(window) -> bool:
    return bool(CAPTCHA_TEXT.search(visible_blob(window)))


def dismiss_cookies(window) -> bool:
    button = typed_control(
        window,
        re.compile(r"^allow all$|^accept all$", re.IGNORECASE),
        "Button",
        timeout=0,
    )
    if button is None:
        return False
    click_control(button)
    pause_ms(80, 160)
    return True


def signup_control(window):
    return named_control(window, re.compile(r"^sign up$", re.IGNORECASE), timeout=8)


def birthday_combos(window) -> tuple:
    """One ComboBox scan for Month, Day, and Year. Chrome may expose buttons instead."""
    month, day, year = _match_birthday_controls(window, "ComboBox")
    if month is not None and day is not None and year is not None:
        return month, day, year
    for control_type in ("Button", "Group", "Custom"):
        extra_month, extra_day, extra_year = _match_birthday_controls(window, control_type)
        month = month or extra_month
        day = day or extra_day
        year = year or extra_year
        if month is not None and day is not None and year is not None:
            break
    return month, day, year


def _match_birthday_controls(window, control_type: str) -> tuple:
    month = day = year = None
    if window is None:
        return None, None, None
    try:
        controls = window.descendants(control_type=control_type)
    except Exception:
        controls = []
    for control in controls:
        auto_id = (getattr(control.element_info, "automation_id", "") or "").lower()
        label = option_label(control)
        if month is None and (
            "month" in auto_id
            or COMBO_MONTH.search(label)
            or month_index_from_label(label) is not None
        ):
            month = control
        elif day is None and (
            "day" in auto_id
            or COMBO_DAY.search(label)
            or re.fullmatch(r"0?[1-9]|[12]\d|3[01]", label)
        ):
            day = control
        elif year is None and (
            "year" in auto_id
            or COMBO_YEAR.search(label)
            or re.fullmatch(r"(19|20)\d{2}", label)
        ):
            year = control
        if month is not None and day is not None and year is not None:
            break
    return month, day, year


def wait_for_birthday_combo(window, kind: str, timeout: float = 4):
    deadline = time.monotonic() + timeout
    while True:
        month, day, year = birthday_combos(window)
        combo = {"month": month, "day": day, "year": year}.get(kind)
        if (
            combo is not None
            and combo_click_point(combo) is not None
            and is_enabled(combo)
        ):
            return combo
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.08)


def combo_click_point(combo):
    return click_point(combo) or descendant_click_point(combo)


def mouse_click_combo(combo) -> None:
    """Move the OS mouse onto the birthday list and click. Do not use UIA expand()."""
    point = combo_click_point(combo)
    if point is None:
        raise DesktopFailure(2, "A birthday list was not found.")
    from pywinauto.mouse import click, move

    move(coords=point)
    pause_ms(40, 80)
    click(coords=point)


def phone_form_visible(window) -> bool:
    """True when Month, Day, and Year are on the phone signup form."""
    month, day, year = birthday_combos(window)
    return month is not None and day is not None and year is not None


def wait_for_phone_form(window, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if phone_form_visible(window):
            return True
        time.sleep(0.15)
    return False


def fail(window, reporter: Reporter, step: int, message: str, secrets: list[str] | None) -> None:
    record_desktop_failure(reporter, window, step, message, secrets)
    raise DesktopFailure(step, message)


def record_desktop_failure(
    reporter: Reporter,
    window,
    step: int,
    message: str,
    secrets: list[str] | None = None,
) -> None:
    reporter.step(step, message)
    title = mask_text(window_title(window) if window is not None else "", secrets)
    try:
        screenshot = save_desktop_screenshot(window, step) if window is not None else "(none)"
    except Exception as exc:
        screenshot = f"(screenshot failed: {mask_text(str(exc), secrets)})"
    reporter._append(
        " ".join(
            [
                f"failure step={step}",
                f"time={utc_now()}",
                "url=(desktop firefox)",
                f"title={title}",
                "headings=",
                "error=(none visible)",
                f"screenshot={screenshot}",
            ]
        )
    )


def save_desktop_screenshot(window, step: int) -> Path:
    from assistant.reporting import SCREENSHOT_DIR

    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    path = SCREENSHOT_DIR / f"step-{step}-{stamp}.png"
    window.capture_as_image().save(str(path))
    return path


PHONE_FIELD = re.compile(r"phone number", re.IGNORECASE)


def fill_phone_number(window, customer: SignupDetails) -> None:
    """Click the Phone number box with the mouse, then type national digits."""
    point = phone_field_point(window, timeout=3)
    if point is None:
        raise DesktopFailure(2, "The phone number field was not found.")
    from pywinauto.mouse import click, move

    move(coords=point)
    pause_ms(80, 140)
    click(coords=point)
    pause_ms(50, 90)
    type_human(customer.national_number, 20, 40)
    pause_ms(80, 140)


def phone_field_point(window, timeout: float = 3):
    deadline = time.monotonic() + timeout
    while True:
        field = find_phone_field(window)
        point = combo_click_point(field) if field is not None else None
        if point is None:
            point = point_right_of_country(window)
        if point is not None:
            return point
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.08)


def find_phone_field(window):
    if window is None:
        return None
    for control_type in ("Edit", "Document", "Custom", "Group"):
        try:
            controls = window.descendants(control_type=control_type)
        except Exception:
            controls = []
        for control in controls:
            if not PHONE_FIELD.search(option_label(control)):
                continue
            if combo_click_point(control) is not None:
                return control
    return None


def point_right_of_country(window):
    """The phone box sits to the right of the country-code button (DZ +213 | Phone number)."""
    button = country_code_button(window)
    box = rect_tuple(button)
    if box is None:
        return None
    left, top, right, bottom = box
    x = right + max(36, (right - left) // 3)
    y = top + (bottom - top) // 2
    if x < 8 or y < 8 or point_on_taskbar((x, y)):
        return None
    return (x, y)


def typed_control(window, pattern: re.Pattern, control_type: str, timeout: float = 3):
    """Find a visible control by type and name. One typed descendants() pass per try."""
    if window is None:
        return None
    deadline = time.monotonic() + timeout
    while True:
        try:
            controls = window.descendants(control_type=control_type)
        except Exception:
            controls = []
        for control in controls:
            if not pattern.search(option_label(control)):
                continue
            try:
                if control.is_visible():
                    return control
            except Exception:
                return control
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.08)


def named_control(
    window,
    pattern: re.Pattern,
    timeout: float = 8,
    fallback: bool = True,
    control_type: str | None = None,
):
    if window is None:
        return None
    if control_type:
        return typed_control(window, pattern, control_type, timeout=timeout)
    deadline = time.monotonic() + timeout
    while True:
        matches = []
        try:
            title_re = pattern.pattern
            if pattern.flags & re.IGNORECASE and "(?i)" not in title_re:
                title_re = "(?i)" + title_re
            matches.extend(window.descendants(title_re=title_re))
        except Exception:
            matches = []
        if not matches and fallback:
            for control in safe_descendants(window):
                text = (control.window_text() or "").strip()
                name = (getattr(control.element_info, "name", None) or "").strip()
                if pattern.search(text) or pattern.search(name):
                    matches.append(control)
        ranked = _prefer_clickable(matches)
        for control in ranked:
            try:
                if control.is_visible():
                    return control
            except Exception:
                return control
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.08)


def _prefer_clickable(controls) -> list:
    order = {
        "Hyperlink": 0,
        "Button": 1,
        "ComboBox": 2,
        "Edit": 3,
        "ListItem": 4,
        "Text": 5,
    }
    def rank(control) -> int:
        try:
            kind = control.element_info.control_type
        except Exception:
            return 9
        return order.get(kind, 8)
    return sorted(controls, key=rank)


def first_edit(window):
    edits = edits_of(window)
    return edits[0] if edits else None


def edits_of(window) -> list:
    found = []
    for control in safe_descendants(window, control_type="Edit"):
        try:
            if control.is_visible():
                found.append(control)
        except Exception:
            found.append(control)
    return found


def safe_descendants(window, **kwargs):
    try:
        return window.descendants(**kwargs)
    except Exception:
        return []


def click_control(control) -> None:
    """Click with the mouse. Taskbar buttons must still be clickable. ComboBox has no .click()."""
    point = click_point(control)
    if point is None:
        point = descendant_click_point(control)
    if point is not None:
        from pywinauto.mouse import click

        click(coords=point)
        return
    if expand_combo(control):
        return
    try:
        control.invoke()
        return
    except Exception:
        pass
    raise RuntimeError("The control could not be clicked.")


def descendant_click_point(control):
    try:
        children = list(control.children())
    except Exception:
        children = []
    for child in children:
        point = click_point(child)
        if point is not None and not point_on_taskbar(point):
            return point
    try:
        descendants = list(control.descendants())
    except Exception:
        return None
    for child in descendants[:24]:
        point = click_point(child)
        if point is not None and not point_on_taskbar(point):
            return point
    return None


def expand_combo(control) -> bool:
    expand = getattr(control, "expand", None)
    if not callable(expand):
        return False
    try:
        expand()
        return True
    except Exception:
        return False


def click_point(control):
    try:
        box = control.rectangle()
    except Exception:
        return None
    width = box.right - box.left
    height = box.bottom - box.top
    if width < 8 or height < 8:
        return None
    x = box.left + width // 2
    y = box.top + height // 2
    if x < 8 and y < 8:
        return None
    return (x, y)


def is_enabled(control) -> bool:
    try:
        return bool(control.is_enabled())
    except Exception:
        return True


def is_clickable(control) -> bool:
    return click_point(control) is not None


def window_title(window) -> str:
    if window is None:
        return ""
    try:
        return window.window_text() or ""
    except Exception:
        return ""


def visible_blob(window) -> str:
    if window is None:
        return ""
    chunks = [window_title(window)]
    try:
        for control in window.descendants():
            text = (control.window_text() or "").strip()
            if text and len(text) < 240:
                chunks.append(text)
            if len(chunks) > 80:
                break
    except Exception:
        pass
    return "\n".join(chunks)


def wait_until_gone(control, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if not control.exists(timeout=0.2) or not control.is_visible():
                return
        except Exception:
            return
        time.sleep(0.2)


def pause_ms(low: int, high: int) -> None:
    if FAST_UI:
        return
    time.sleep(random.randint(low, high) / 1000)


def type_human(text: str, low: int, high: int) -> None:
    for character in text:
        pause_ms(low, high)
        type_char(character)


def type_char(character: str) -> None:
    if character in SPECIAL_KEYS:
        send_keys("{" + character + "}")
    elif character == " ":
        send_keys("{SPACE}")
    else:
        send_keys(character)


def select_all() -> None:
    send_keys("^a")


def send_keys(keys: str) -> None:
    from pywinauto.keyboard import send_keys as _send_keys

    _send_keys(keys, pause=0 if FAST_UI else 0.02, with_spaces=True)


def enter_pressed() -> bool:
    if sys.platform != "win32":
        return False
    import msvcrt

    if not msvcrt.kbhit():
        return False
    key = msvcrt.getwch()
    return key in ("\r", "\n")


def uia_desktop():
    from pywinauto import Desktop
    from pywinauto.timings import Timings

    Timings.window_find_timeout = 1
    Timings.exists_timeout = 0.5
    return Desktop(backend="uia")
