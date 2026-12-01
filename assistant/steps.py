"""One function per signup step. Browser actions and reporting stay in their modules."""

from __future__ import annotations

import calendar
import random
import re
import time

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect

from assistant.browser import (
    BrowserSession,
    UnevenPacer,
    body_text,
    click_cookie_button,
    close_open_list,
    dismiss_cookies,
    first_visible,
    is_proxy_failure,
    mouse_click_locator,
    mouse_move_css,
    mouse_move_to,
    mouse_wheel,
    open_signup,
    tiktok_ready,
)
from assistant.batch import STATUS_DRY_RUN, STATUS_FAILED, STATUS_SKIPPED, STATUS_SUCCESS
from assistant.verification import is_unknown_send_error, is_verification_blocked
from assistant.captcha import captcha_visible, rate_limit_visible, wait_for_operator
from assistant.customer import SignupDetails, UserDeclined
from assistant.reporting import Reporter, mask_text


class StepFailure(Exception):
    def __init__(self, step: int, message: str) -> None:
        super().__init__(message)
        self.step = step
        self.message = message


SEND_OUTCOMES = {
    "sent": "Verification code requested successfully.",
    "blocked": "Verification request blocked by the website.",
    "validation": "Form validation error.",
    "captcha": "Human verification is still required.",
    "unknown": "Unknown error requiring investigation.",
}
SEND_CODE_RESULT_WAIT_MS = 15_000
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


def run_workflow(
    session: BrowserSession,
    customer: SignupDetails,
    reporter: Reporter,
    dry_run: bool,
    input_func=input,
) -> tuple[str, str]:
    secrets = customer.secrets
    page = session.page
    try:
        page = open_tiktok(session, reporter, secrets)
        open_phone_form(page, reporter, secrets)
        fill_signup_form(page, customer, reporter)
        if dry_run:
            return (
                STATUS_DRY_RUN,
                "Field check finished. Verification code was not requested. "
                "No account creation was confirmed.",
            )
        outcome = request_verification_code(page, reporter, secrets, input_func)
        if outcome == "skipped":
            return STATUS_SKIPPED, "Customer skipped. Verification was not requested."
        if outcome != "sent":
            return STATUS_FAILED, "Customer failed. TikTok did not show that a code was sent."
        return (
            STATUS_SUCCESS,
            "TikTok showed that a verification code was sent. No account creation was confirmed.",
        )
    except StepFailure as exc:
        if is_verification_blocked(exc.message) or is_unknown_send_error(exc.message):
            return STATUS_FAILED, exc.message
        return STATUS_FAILED, "Customer failed. No account creation was confirmed."
    except UserDeclined as exc:
        reporter.step(7, str(exc))
        return STATUS_FAILED, "Customer failed. No account creation was confirmed."
    except Exception as exc:
        message = mask_text(str(exc), secrets)
        reporter.record_failure(page, 0, f"Unexpected error: {message}", secrets)
        return STATUS_FAILED, "Customer failed. No account creation was confirmed."


def open_tiktok(session: BrowserSession, reporter: Reporter, secrets: list[str]) -> Page:
    page = session.page
    try:
        open_signup(page)
    except Exception as exc:
        if not (session.using_proxy and is_proxy_failure(exc)):
            fail(page, reporter, 1, f"TikTok signup did not open: {exc}", secrets)
        reporter.step(1, "Proxy could not reach TikTok. Opening signup directly.")
        try:
            session.drop_proxy()
            page = session.page
            open_signup(page)
        except Exception as direct_exc:
            fail(page, reporter, 1, f"TikTok signup did not open: {direct_exc}", secrets)
    if dismiss_cookies(page):
        reporter.step(1, "Allow all cookies selected.")
    guard(page, reporter, 1, secrets)
    if not tiktok_ready(page):
        fail(page, reporter, 1, "TikTok signup did not open.", secrets)
    reporter.step(
        1,
        "Signup page opened. Log in, Sign up, and Use phone or email clicks are skipped.",
    )
    return page


def report_login_surface(page: Page, reporter: Reporter, secrets: list[str]) -> None:
    wait_for_entry(page)
    guard(page, reporter, 2, secrets)
    found = {
        "dialog": login_dialog_open(page),
        "login": _visible(page.get_by_role("button", name=re.compile(r"^log in$", re.IGNORECASE))),
        "signup": signup_control(page) is not None,
    }
    if not any(found.values()):
        fail(page, reporter, 2, "Login or signup interface was not found.", secrets)
    visible = [name for name, present in found.items() if present]
    reporter.step(2, "Page state: " + ", ".join(visible) + " visible.")


def select_sign_up(page: Page, reporter: Reporter, secrets: list[str]) -> None:
    reporter.step(3, "Pausing briefly before Sign up.")
    UnevenPacer().glance(page)
    link = wait_for_signup_control(page)
    if link is None and not login_dialog_open(page):
        login = first_visible(page.get_by_role("button", name=re.compile(r"^log in$", re.IGNORECASE)))
        if login is None:
            fail(page, reporter, 3, "Sign up option was not found.", secrets)
        if not mouse_click_locator(page, login):
            fail(page, reporter, 3, "Sign up option was not found.", secrets)
        link = wait_for_signup_control(page)
    if link is None:
        fail(page, reporter, 3, "Sign up option was not found.", secrets)
    if not mouse_click_locator(page, link):
        fail(page, reporter, 3, "Sign up option was not found.", secrets)
    try:
        page.get_by_role("heading", name=re.compile(r"sign up", re.IGNORECASE)).first.wait_for(
            state="visible",
            timeout=15000,
        )
    except PlaywrightTimeoutError:
        if "/signup" not in page.url:
            fail(page, reporter, 3, "Signup interface did not open.", secrets)
    guard(page, reporter, 3, secrets)
    chooser = _visible(page.get_by_role("link", name=re.compile(r"use phone or email", re.IGNORECASE)))
    if not chooser and not phone_form_visible(page):
        fail(page, reporter, 3, "Signup interface did not open.", secrets)
    reporter.step(3, "Sign up selected.")


def open_phone_form(page: Page, reporter: Reporter, secrets: list[str]) -> None:
    """The phone signup URL already shows Month, Day, and Year. Do not click Use phone or email."""
    try:
        month, _day, _year = birthday_comboboxes(page)
        month.wait_for(state="visible", timeout=15000)
        phone_box(page).wait_for(state="visible", timeout=15000)
    except PlaywrightTimeoutError:
        fail(page, reporter, 4, "Phone signup form did not open.", secrets)
    guard(page, reporter, 4, secrets)
    if not phone_form_visible(page):
        fail(page, reporter, 4, "Phone signup form did not open.", secrets)
    reporter.step(4, "Phone signup form opened.")


def fill_signup_form(page: Page, customer: SignupDetails, reporter: Reporter) -> None:
    secrets = customer.secrets
    pacer = UnevenPacer()
    try:
        month, day, year = birthday_comboboxes(page)
        select_month(page, month, customer.month_name, customer.month_index - 1, pacer)
        _require_field(page, reporter, secrets, "birthday month", customer.month_name.lower() in _selected_label(month).lower())
        select_day(page, day, customer, pacer)
        _require_field(page, reporter, secrets, "birthday day", _has_number(_selected_label(day), customer.day))
        select_year(page, year, customer, pacer)
        _require_field(page, reporter, secrets, "birthday year", _has_number(_selected_label(year), customer.year))
        select_country(page, customer, pacer)
        phone = phone_box(page)
        set_phone(page, phone, customer.national_number, pacer)
        _require_field(page, reporter, secrets, "phone number", _digits(phone.input_value()) == customer.national_number)
        try:
            expect(send_code_button(page)).to_be_enabled(timeout=5000)
        except AssertionError:
            pass
    except StepFailure:
        raise
    except Exception as exc:
        message = mask_text(str(exc), secrets)
        fail(page, reporter, 5, f"Signup form could not be completed. {message}", secrets)
    mismatches = field_mismatches(page, customer)
    if mismatches:
        fail(
            page,
            reporter,
            5,
            "Displayed values did not match: " + ", ".join(mismatches) + ".",
            secrets,
        )
    send_state = "available" if send_code_button(page).is_enabled() else "still disabled"
    reporter.step(
        5,
        "Required fields completed: birthday, country code, "
        f"phone {customer.masked_phone}. Send code is {send_state}.",
    )
    reporter.step(5, "Uneven pauses (ms): " + ", ".join(str(gap) for gap in pacer.used) + ".")
    reporter.step(5, "Name and gender were not requested by the current form.")


def request_verification_code(
    page: Page,
    reporter: Reporter,
    secrets: list[str],
    input_func=input,
) -> str:
    del input_func
    reporter.step(6, "Sending the verification code.")
    button = send_code_button(page)
    if button.is_disabled():
        fail(page, reporter, 6, SEND_OUTCOMES["validation"], secrets)
    if not mouse_click_locator(page, button):
        fail(page, reporter, 6, SEND_OUTCOMES["validation"], secrets)
    reporter.step(
        6,
        f"Waiting {SEND_CODE_RESULT_WAIT_MS // 1000} seconds for TikTok to show the sent-code countdown.",
    )
    page.wait_for_timeout(SEND_CODE_RESULT_WAIT_MS)
    wait_for_site_response(page)
    outcome = classify_send_response(page)
    if outcome == "captcha":
        if not wait_for_operator(page, reporter, 6):
            fail(page, reporter, 6, SEND_OUTCOMES["captcha"], secrets)
        wait_for_site_response(page, timeout_ms=10000)
        outcome = classify_send_response(page)
        if outcome == "captcha":
            fail(page, reporter, 6, SEND_OUTCOMES["captcha"], secrets)
    if outcome != "sent":
        fail(page, reporter, 6, SEND_OUTCOMES.get(outcome, SEND_OUTCOMES["unknown"]), secrets)
    reporter.step(6, SEND_OUTCOMES["sent"])
    return "sent"


def submit_verification_code(
    page: Page,
    reporter: Reporter,
    code: str,
    customer: SignupDetails,
) -> bool:
    secrets = customer.secrets
    box = page.get_by_role("textbox", name=re.compile(r"6-digit code", re.IGNORECASE))
    entered = ""
    try:
        if not mouse_click_locator(page, box):
            raise PlaywrightTimeoutError("The verification code field was not clicked.")
        box.fill(code)
        entered = box.input_value()
    except Exception as exc:
        message = mask_text(str(exc), secrets).replace(code, "******")
        fail(page, reporter, 8, f"Verification code could not be entered. {message}", secrets)
    if entered != code:
        fail(page, reporter, 8, "Verification code field did not keep the entered value.", secrets)
    button = page.get_by_role("button", name=re.compile(r"^next$", re.IGNORECASE))
    if button.is_disabled():
        fail(page, reporter, 8, "Form validation error. The code was not submitted.", secrets)
    previous_url = page.url
    if not mouse_click_locator(page, button):
        fail(page, reporter, 8, "Form validation error. The code was not submitted.", secrets)
    wait_for_site_response(page)
    if captcha_visible(page) and not wait_for_operator(page, reporter, 8):
        fail(page, reporter, 8, "Human verification is still required.", secrets)
    outcome = classify_submit_response(page, previous_url)
    if outcome == "captcha":
        fail(page, reporter, 8, "Human verification is still required.", secrets)
    if outcome == "confirmed":
        reporter.step(8, "TikTok confirmed the account.")
        return True
    if outcome == "follow_up":
        reporter.step(8, "Verification succeeded. TikTok showed a follow-up screen.")
        return False
    if outcome == "error":
        fail(page, reporter, 8, "TikTok returned a verification error.", secrets)
    if outcome == "blocked":
        fail(page, reporter, 8, "Verification request blocked by the website.", secrets)
    fail(page, reporter, 8, "Unknown error requiring investigation.", secrets)
    return False


def guard(page: Page, reporter: Reporter, step: int, secrets: list[str] | None = None) -> None:
    if rate_limit_visible(page):
        fail(page, reporter, step, "Request temporarily blocked by the website.", secrets)
    if captcha_visible(page) and not wait_for_operator(page, reporter, step):
        fail(page, reporter, step, "Human verification is still required.", secrets)
    if rate_limit_visible(page):
        fail(page, reporter, step, "Request temporarily blocked by the website.", secrets)


def fail(
    page: Page,
    reporter: Reporter,
    step: int,
    message: str,
    secrets: list[str] | None = None,
) -> None:
    reporter.record_failure(page, step, message, secrets)
    raise StepFailure(step, message)


def wait_for_entry(page: Page) -> None:
    """Wait up to 1 minute for the login dialog, Log in, or Sign up."""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        click_cookie_button(page)
        dialog_open = login_dialog_open(page)
        signup_visible = signup_control(page) is not None
        login_visible = _visible(page.get_by_role("button", name=re.compile(r"^log in$", re.IGNORECASE)))
        if dialog_open or signup_visible:
            return
        if login_visible and deadline - time.monotonic() <= 4:
            return
        page.wait_for_timeout(250)


def login_dialog_open(page: Page) -> bool:
    heading = page.get_by_role("heading", name=re.compile(r"log in to tiktok", re.IGNORECASE))
    if _visible(heading) or _visible(page.get_by_role("dialog")):
        return True
    return _visible(page.get_by_text(re.compile(r"^log in to tiktok$", re.IGNORECASE)))


def signup_control(page: Page):
    by_role = first_visible(page.get_by_role("link", name=re.compile(r"^sign up$", re.IGNORECASE)))
    if by_role is not None:
        return by_role
    by_fallback = first_visible(page.locator("[data-e2e='bottom-sign-up']"))
    if by_fallback is not None:
        return by_fallback
    return first_visible(page.get_by_text(re.compile(r"^sign up$", re.IGNORECASE)))


def wait_for_signup_control(page: Page, timeout_ms: int = 10000):
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        click_cookie_button(page)
        control = signup_control(page)
        if control is not None:
            return control
        page.wait_for_timeout(250)
    return None


def phone_form_visible(page: Page) -> bool:
    try:
        month, _day, _year = birthday_comboboxes(page)
        return month.is_visible() and phone_box(page).is_visible()
    except Exception:
        return False


def birthday_comboboxes(page: Page):
    named = page.get_by_role(
        "combobox",
        name=re.compile(r"month|day|year|double-tap for more options", re.IGNORECASE),
    )
    if named.count() >= 3:
        return named.nth(0), named.nth(1), named.nth(2)
    combos = page.get_by_role("combobox")
    return combos.nth(0), combos.nth(1), combos.nth(2)


def phone_box(page: Page):
    return page.get_by_role("textbox", name=re.compile(r"^phone number$", re.IGNORECASE))


def send_code_button(page: Page):
    by_role = page.get_by_role("button", name=re.compile(r"send code|resend", re.IGNORECASE))
    if by_role.count():
        return by_role.first
    return page.locator("[data-e2e='send-code-button']")


def select_month(
    page: Page,
    combobox,
    month_name: str,
    month_index: int,
    pacer: UnevenPacer,
) -> None:
    """Open the month list and choose the stored month."""
    _choose_named_option(
        page,
        combobox,
        month_name,
        pacer,
        lambda label: month_name.lower() in (label or "").lower(),
        failure="The birth month was not selected.",
        speed="month",
    )


def _move_carefully(page: Page, locator) -> bool:
    """Glide the pointer to the center of a control without a sudden jump."""
    if mouse_move_to(page, locator, steps=random.randint(28, 42)) is None:
        return False
    page.wait_for_timeout(random.randint(90, 170))
    return True


def select_option(
    page: Page,
    combobox,
    option_name: str,
    option_index: int | None,
    pacer: UnevenPacer,
) -> None:
    pacer.pause(page)
    _open_combobox(page, combobox)
    option = _option(page, combobox, option_name, option_index)
    try:
        option.wait_for(state="visible", timeout=5000)
    except PlaywrightTimeoutError:
        if combobox.get_attribute("aria-expanded") != "true":
            raise
        option = _option(page, combobox, option_name, option_index)
        option.wait_for(state="visible", timeout=2000)
    _scroll_toward_option(page, option)
    pacer.pause(page)
    _click_once(page, option)
    close_open_list(page)


def _scroll_toward_option(page: Page, option) -> None:
    """Wheel the open list until the option is in view. Does not use JavaScript scrollTop."""
    last_distance = None
    stuck = 0
    visible = page.locator("[role='listbox']:visible [role='option']").first
    mouse_move_to(page, visible)
    for _ in range(70):
        metrics = _option_metrics(option)
        if metrics is None:
            break
        if _option_in_view(metrics):
            page.wait_for_timeout(random.randint(120, 240))
            return
        delta = _scroll_delta(metrics)
        mouse_move_to(page, visible)
        mouse_wheel(page, delta)
        page.wait_for_timeout(random.randint(50, 120))
        moved = _option_metrics(option)
        distance = _option_distance(moved)
        if last_distance is not None and distance >= last_distance - 4:
            stuck += 1
            if stuck >= 4:
                break
        else:
            stuck = 0
        last_distance = distance
    page.wait_for_timeout(random.randint(120, 240))


def _option_metrics(option) -> dict | None:
    try:
        return option.evaluate(
            """(el) => {
                const scrollParent = (node) => {
                    let current = node.parentElement;
                    let fallback = null;
                    while (current && current !== document.body) {
                        if (current.scrollHeight > current.clientHeight + 4) {
                            const overflow = getComputedStyle(current).overflowY;
                            if (/(auto|scroll|overlay)/.test(overflow)) return current;
                            if (!fallback) fallback = current;
                        }
                        current = current.parentElement;
                    }
                    return fallback || node.closest("[role='listbox']") || node.parentElement;
                };
                const list = scrollParent(el);
                if (!list) return null;
                const item = el.getBoundingClientRect();
                const box = list.getBoundingClientRect();
                return {
                    elTop: item.top,
                    elBottom: item.bottom,
                    listTop: box.top,
                    listBottom: box.bottom,
                };
            }"""
        )
    except Exception:
        return None


def _option_in_view(metrics: dict) -> bool:
    return metrics["elTop"] >= metrics["listTop"] - 2 and metrics["elBottom"] <= metrics["listBottom"] + 2


def _scroll_delta(metrics: dict) -> int:
    item_mid = (metrics["elTop"] + metrics["elBottom"]) / 2
    list_mid = (metrics["listTop"] + metrics["listBottom"]) / 2
    distance = item_mid - list_mid
    direction = 1 if distance > 0 else -1
    span = abs(distance)
    if span > 180:
        step = random.randint(40, 72)
    elif span > 70:
        step = random.randint(28, 48)
    else:
        step = random.randint(16, 32)
    return direction * step


def select_day(page: Page, combobox, customer: SignupDetails, pacer: UnevenPacer) -> None:
    """Choose the stored day, including the last two days of the month."""
    day = customer.day
    last_day = calendar.monthrange(customer.year, customer.month_index)[1]
    _choose_named_option(
        page,
        combobox,
        str(day),
        pacer,
        lambda label: _has_number(label, day),
        failure=(
            "The last days of the month were not selected."
            if day >= last_day - 1
            else "The birth day was not selected."
        ),
        speed="day",
    )


def select_year(page: Page, combobox, customer: SignupDetails, pacer: UnevenPacer) -> None:
    """Open the year list and choose the stored year."""
    year = customer.year
    _choose_named_option(
        page,
        combobox,
        str(year),
        pacer,
        lambda label: _has_number(label, year),
        failure="The birth year was not selected.",
        speed="year",
    )


# Month stays slow. Day is quicker. Year is between them, and slows down near the target.
_SCROLL_SPEEDS = {
    "month": ((18, 28), (40, 80)),
    "day": ((50, 80), (12, 28)),
    "year": ((36, 56), (20, 45)),
}


def _choose_named_option(
    page: Page,
    combobox,
    option_name: str,
    pacer: UnevenPacer,
    confirmed,
    failure: str,
    speed: str,
) -> None:
    """Scroll one open list at its own speed, then select the exact choice."""
    if confirmed(_selected_label(combobox)):
        return
    pacer.pause(page)
    if combobox.get_attribute("aria-expanded") != "true":
        if not mouse_click_locator(page, combobox):
            raise PlaywrightTimeoutError(failure)
    page.locator("[role='listbox']:visible [role='option']").first.wait_for(state="visible", timeout=3000)
    page.wait_for_timeout(random.randint(80, 140) if speed == "month" else random.randint(30, 70))
    _rest_pointer_on_list(page)
    if not _scroll_named_list(page, option_name, speed):
        raise PlaywrightTimeoutError(failure)
    if speed in ("day", "year"):
        _point_at_neighbor(page, option_name)
    if not _click_named_option(page, option_name):
        raise PlaywrightTimeoutError(failure)
    page.wait_for_timeout(random.randint(80, 140) if speed == "month" else random.randint(50, 100))
    if not confirmed(_selected_label(combobox)):
        raise PlaywrightTimeoutError(failure)


def _scroll_named_list(page: Page, option_name: str, speed: str) -> bool:
    """Move the open list in short steps and stop when the choice is on screen."""
    step_span, pause_span = _SCROLL_SPEEDS[speed]
    last_distance = None
    stuck = 0
    for _ in range(140):
        state = _named_option_state(page, option_name)
        if state is None:
            return False
        if state["visible"]:
            page.wait_for_timeout(random.randint(40, 80) if speed == "month" else random.randint(20, 45))
            return True
        distance = state["distance"]
        step = min(random.randint(*step_span), max(8, int(abs(distance) * 0.7)))
        direction = 1 if distance > 0 else -1
        visible = page.locator("[role='listbox']:visible [role='option']").first
        mouse_move_to(page, visible)
        mouse_wheel(page, direction * step)
        page.wait_for_timeout(random.randint(*pause_span))
        moved = _named_option_state(page, option_name)
        new_distance = 10000 if moved is None else abs(moved["distance"])
        if last_distance is not None and new_distance >= last_distance - 4:
            stuck += 1
            if stuck >= 8:
                return bool(moved and moved["visible"])
        else:
            stuck = 0
        last_distance = new_distance
    moved = _named_option_state(page, option_name)
    return bool(moved and moved["visible"])


def _named_option_state(page: Page, option_name: str) -> dict | None:
    return page.evaluate(
        """(name) => {
            const found = namedOption(name);
            if (!found) return null;
            const {list, el} = found;
            const listBox = list.getBoundingClientRect();
            const item = el.getBoundingClientRect();
            const height = item.height || el.offsetHeight || 0;
            const seenTop = Math.max(item.top, listBox.top);
            const seenBottom = Math.min(item.bottom, listBox.bottom);
            const center = (item.top + item.bottom) / 2;
            const visible = height > 0
                && (seenBottom - seenTop) >= height * 0.75
                && center >= listBox.top + 2
                && center <= listBox.bottom - 2;
            return {
                visible,
                distance: center - ((listBox.top + listBox.bottom) / 2),
            };
            function namedOption(name) {
                const lists = [...document.querySelectorAll("[role='listbox']")];
                const list = lists.find(node => {
                    const box = node.getBoundingClientRect();
                    if (box.height < 20) return false;
                    return [...node.querySelectorAll("[role='option']")].some(
                        el => (el.innerText || "").trim() === name
                    );
                });
                if (!list) return null;
                const el = [...list.querySelectorAll("[role='option']")].find(
                    node => (node.innerText || "").trim() === name
                );
                return el ? {list, el} : null;
            }
        }""",
        option_name,
    )


def _point_at_neighbor(page: Page, option_name: str) -> None:
    """Rest on the number next to the target, without leaving the open list."""
    point = page.evaluate(
        """(name) => {
            const lists = [...document.querySelectorAll("[role='listbox']")];
            const list = lists.find(node => {
                const box = node.getBoundingClientRect();
                if (box.height < 20) return false;
                return [...node.querySelectorAll("[role='option']")].some(
                    el => (el.innerText || "").trim() === name
                );
            });
            if (!list) return null;
            const items = [...list.querySelectorAll("[role='option']")];
            const index = items.findIndex(el => (el.innerText || "").trim() === name);
            if (index < 0) return null;
            const neighbor = items[index + 1] || items[index - 1];
            if (!neighbor) return null;
            const row = neighbor.getBoundingClientRect();
            const listBox = list.getBoundingClientRect();
            const y = row.top + row.height / 2;
            if (y < listBox.top || y > listBox.bottom) return null;
            return {x: row.left + row.width / 2, y};
        }""",
        option_name,
    )
    if not point:
        return
    mouse_move_css(page, point["x"], point["y"], steps=random.randint(12, 20))
    page.wait_for_timeout(random.randint(90, 160))


def _click_named_option(page: Page, option_name: str) -> bool:
    exact = re.compile(rf"^{re.escape(option_name)}$")
    option = page.locator("[role='listbox']:visible [role='option']").filter(has_text=exact)
    if option.count() == 0:
        return False
    return mouse_click_locator(page, option.first)


def _choose_date_option(
    page: Page,
    combobox,
    option_name: str,
    option_index: int | None,
    pacer: UnevenPacer,
    confirmed,
    near_end: bool,
    visit_neighbor: bool,
    fast: bool = False,
) -> None:
    """Select one date value. Reopen the list once if it closes before the value sticks."""
    if confirmed(_selected_label(combobox)):
        return
    failure = "The date list closed before the stored value was selected."
    for attempt in range(2):
        if confirmed(_selected_label(combobox)):
            _dismiss_confirmed_list(page)
            return
        pacer.pause(page)
        if not _list_is_open(page):
            _move_carefully(page, combobox)
            _open_combobox(page, combobox)
        if not _wait_for_open_list(page, fast=fast):
            failure = "The date list did not stay open."
            continue
        _rest_pointer_on_list(page)
        option = _option(page, combobox, option_name, option_index)
        try:
            option.wait_for(state="attached", timeout=4000)
        except PlaywrightTimeoutError:
            failure = "The date option was not in the list."
            continue
        if not _scroll_date_list(page, option, near_end, fast=fast):
            if confirmed(_selected_label(combobox)):
                return
            failure = "The date list closed before the stored value was visible."
            continue
        if visit_neighbor:
            _visit_neighbor_inside_list(page, option)
        if not _click_option_center(page, option):
            if confirmed(_selected_label(combobox)):
                return
            failure = "The date option was not fully visible."
            continue
        page.wait_for_timeout(random.randint(80, 150))
        if confirmed(_selected_label(combobox)):
            _dismiss_confirmed_list(page)
            return
        failure = "The date field did not keep the selected value."
        if attempt == 0:
            continue
        break
    raise PlaywrightTimeoutError(failure)


def _list_is_open(page: Page) -> bool:
    try:
        return page.locator("[role='listbox']:visible").count() > 0
    except Exception:
        return False


def _wait_for_open_list(page: Page, fast: bool = False) -> bool:
    try:
        page.locator("[role='listbox']:visible [role='option']").first.wait_for(
            state="visible",
            timeout=5000,
        )
    except PlaywrightTimeoutError:
        return False
    page.wait_for_timeout(random.randint(40, 80) if fast else random.randint(80, 140))
    return _list_is_open(page)


def _scroll_date_list(page: Page, option, near_end: bool, fast: bool = False) -> bool:
    """Scroll the open list in small steps until the whole option can be clicked."""
    last_distance = None
    stuck = 0
    for _ in range(40):
        if not _list_is_open(page):
            return False
        metrics = _option_metrics(option)
        if metrics is not None and _option_clickable(metrics):
            page.wait_for_timeout(random.randint(180, 300))
            return _list_is_open(page)
        delta = _date_scroll_delta(metrics, near_end, fast)
        _rest_pointer_on_list(page)
        mouse_wheel(page, delta)
        page.wait_for_timeout(80)
        moved = _option_metrics(option)
        new_distance = _option_distance(moved)
        if last_distance is not None and new_distance >= last_distance - 4:
            stuck += 1
            if stuck >= 10:
                return False
        else:
            stuck = 0
        last_distance = new_distance
        if fast:
            page.wait_for_timeout(random.randint(40, 80))
        elif near_end:
            page.wait_for_timeout(random.randint(120, 220))
        else:
            page.wait_for_timeout(random.randint(80, 150))
    metrics = _option_metrics(option)
    return bool(metrics and _option_clickable(metrics) and _list_is_open(page))


def _fully_inside_list(metrics: dict) -> bool:
    return _option_clickable(metrics)


def _option_distance(metrics: dict | None) -> float:
    if not metrics:
        return 10000
    item_mid = (metrics["elTop"] + metrics["elBottom"]) / 2
    list_mid = (metrics["listTop"] + metrics["listBottom"]) / 2
    return abs(item_mid - list_mid)


def _option_clickable(metrics: dict) -> bool:
    height = metrics["elBottom"] - metrics["elTop"]
    if height <= 0:
        return False
    visible_top = max(metrics["elTop"], metrics["listTop"])
    visible_bottom = min(metrics["elBottom"], metrics["listBottom"])
    center = (metrics["elTop"] + metrics["elBottom"]) / 2
    center_inside = metrics["listTop"] + 2 <= center <= metrics["listBottom"] - 2
    return center_inside and (visible_bottom - visible_top) >= height * 0.75


def _date_scroll_delta(metrics: dict | None, near_end: bool, fast: bool = False) -> int:
    if metrics is None:
        return random.randint(28, 48) if fast else random.randint(8, 14)
    item_mid = (metrics["elTop"] + metrics["elBottom"]) / 2
    list_mid = (metrics["listTop"] + metrics["listBottom"]) / 2
    direction = 1 if item_mid > list_mid else -1
    span = abs(item_mid - list_mid)
    if fast:
        step = random.randint(48, 80) if span > 120 else random.randint(24, 44)
    elif near_end or span < 80:
        step = random.randint(8, 16)
    elif span > 220:
        step = random.randint(24, 40)
    else:
        step = random.randint(14, 22)
    return direction * step


def _visit_neighbor_inside_list(page: Page, option) -> None:
    neighbor = _adjacent_option(page, option)
    if neighbor is None:
        return
    metrics = _option_metrics(neighbor)
    if metrics is None or not _fully_inside_list(metrics):
        return
    _move_to_center(page, neighbor)
    page.wait_for_timeout(random.randint(140, 240))


def _click_option_center(page: Page, option) -> bool:
    if not _list_is_open(page):
        return False
    metrics = _option_metrics(option)
    if metrics is None or not _fully_inside_list(metrics):
        return False
    box = option.bounding_box()
    list_box = page.locator("[role='listbox']:visible").last.bounding_box()
    if box is None or list_box is None:
        return False
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2
    inside = (
        list_box["x"] <= x <= list_box["x"] + list_box["width"]
        and list_box["y"] <= y <= list_box["y"] + list_box["height"]
    )
    if not inside:
        return False
    from pywinauto.mouse import click

    screen = mouse_move_css(page, x, y, steps=random.randint(18, 30))
    if screen is None:
        return False
    page.wait_for_timeout(random.randint(120, 220))
    click(coords=screen)
    return True


def _dismiss_confirmed_list(page: Page) -> None:
    if not _list_is_open(page):
        return
    try:
        page.keyboard.press("Escape")
    except Exception:
        return


def _rest_pointer_on_list(page: Page) -> None:
    listbox = page.locator("[role='listbox']:visible").last
    _move_to_center(page, listbox)


def _adjacent_option(page: Page, option):
    try:
        index = option.evaluate(
            """(el) => {
                const list = el.closest("[role='listbox']") || el.parentElement;
                if (!list) return null;
                const items = [...list.querySelectorAll("[role='option']")];
                const current = items.indexOf(el);
                if (current < 0) return null;
                if (current + 1 < items.length) return current + 1;
                if (current > 0) return current - 1;
                return null;
            }"""
        )
    except Exception:
        return None
    if index is None:
        return None
    return page.locator("[role='listbox']:visible [role='option']").nth(index)


def _move_to_center(page: Page, locator) -> bool:
    """Move the pointer to a visible control without jumping across the page."""
    return mouse_move_to(page, locator, steps=random.randint(14, 24)) is not None


def activate_field(page: Page, locator) -> bool:
    """Move the pointer to the center of one field and click it once."""
    return mouse_click_locator(page, locator)


def _click_once(page: Page, locator) -> None:
    if not mouse_click_locator(page, locator):
        raise PlaywrightTimeoutError("The control could not be clicked with the mouse.")


def _open_combobox(page: Page, combobox) -> None:
    if combobox.get_attribute("aria-expanded") == "true":
        return
    _click_once(page, combobox)


def _option(page: Page, combobox, option_name: str, option_index: int | None):
    exact = re.compile(rf"^{re.escape(option_name)}$", re.IGNORECASE)
    visible = page.locator("[role='option']:visible").filter(has_text=exact)
    if visible.count():
        return visible.first
    scoped = combobox.get_by_role("option", name=exact)
    if scoped.count():
        return scoped.first
    if option_index is not None:
        visible_options = page.locator("[role='listbox']:visible").get_by_role("option")
        if visible_options.count() > option_index:
            return visible_options.nth(option_index)
        scoped_options = combobox.get_by_role("option")
        if scoped_options.count() > option_index:
            return scoped_options.nth(option_index)
    return page.get_by_role("option", name=exact).first


def select_country(page: Page, customer: SignupDetails, pacer: UnevenPacer) -> None:
    button = page.get_by_role("button", name=re.compile(r"phone country code", re.IGNORECASE))
    pacer.pause(page)
    _click_once(page, button)
    search = page.get_by_role("textbox", name=re.compile(r"^search$", re.IGNORECASE)).first
    search.wait_for(state="visible", timeout=5000)
    _click_once(page, search)
    type_slowly(page, search, _country_prefix(customer.country), pacer)
    option_name = re.compile(
        rf"{re.escape(customer.country)}\s*\+\s*{re.escape(customer.calling_code)}",
        re.IGNORECASE,
    )
    option = page.get_by_role("option", name=option_name).first
    option.wait_for(state="visible", timeout=5000)
    pacer.pause(page)
    visible = page.locator("[role='listbox']:visible [role='option']").first
    if not _move_to_center(page, option):
        mouse_move_to(page, visible)
        mouse_wheel(page, 80)
        page.wait_for_timeout(random.randint(80, 160))
        _move_to_center(page, option)
    page.wait_for_timeout(random.randint(80, 160))
    _click_once(page, option)
    close_open_list(page)
    chosen = " ".join([button.inner_text(), button.get_attribute("aria-label") or ""])
    if f"+{customer.calling_code}" not in chosen:
        raise AssertionError(f"Country code +{customer.calling_code} was not selected.")
    expect(button).to_contain_text(f"+{customer.calling_code}", timeout=5000)


def set_phone(page: Page, box, national_number: str, pacer: UnevenPacer) -> None:
    pacer.pause(page)
    _click_once(page, box)
    box.fill("")
    type_phone(page, box, national_number, pacer)
    if _digits(box.input_value()) != national_number:
        box.fill("")
        type_slowly(page, box, national_number, pacer)


def type_phone(page: Page, box, national_number: str, pacer: UnevenPacer) -> None:
    """Correct the third digit and the final digit, then leave the stored number."""
    if len(national_number) < 3:
        type_slowly(page, box, national_number, pacer)
        return
    type_slowly(page, box, national_number[:2], pacer)
    _replace_digit(page, box, national_number[2], pacer)
    rest = national_number[3:]
    if not rest:
        return
    type_slowly(page, box, rest[:-1], pacer)
    _replace_digit(page, box, rest[-1], pacer)


def _replace_digit(page: Page, box, correct: str, pacer: UnevenPacer) -> None:
    pacer.tap(page)
    box.press(_wrong_digit(correct))
    pacer.pause(page)
    box.press("Backspace")
    pacer.tap(page)
    box.press(correct)


def _wrong_digit(correct: str) -> str:
    for candidate in "1357924680":
        if candidate != correct:
            return candidate
    return "0"


def _country_prefix(country: str) -> str:
    """Type only enough of the name for the matching country to appear."""
    name = country.strip()
    if len(name) <= 4:
        return name
    return name[:4]


def type_slowly(page: Page, box, text: str, pacer: UnevenPacer, relaxed: bool = False) -> None:
    for character in text:
        if relaxed:
            pacer.tap_relaxed(page)
        else:
            pacer.tap(page)
        box.press(character)


def _require_field(page: Page, reporter: Reporter, secrets: list[str], label: str, ok: bool) -> None:
    if not ok:
        fail(page, reporter, 5, f"Displayed values did not match: {label}.", secrets)


def field_mismatches(page: Page, customer: SignupDetails) -> list[str]:
    month, day, year = birthday_comboboxes(page)
    mismatches = []
    if customer.month_name.lower() not in _selected_label(month).lower():
        mismatches.append("birthday month")
    if not _has_number(_selected_label(day), customer.day):
        mismatches.append("birthday day")
    if not _has_number(_selected_label(year), customer.year):
        mismatches.append("birthday year")
    country = page.get_by_role("button", name=re.compile(r"phone country code", re.IGNORECASE))
    country_text = " ".join([country.inner_text(), country.get_attribute("aria-label") or ""])
    if f"+{customer.calling_code}" not in country_text:
        mismatches.append("country code")
    if _digits(phone_box(page).input_value()) != customer.national_number:
        mismatches.append("phone number")
    return mismatches


def classify_send_response(page: Page) -> str:
    if rate_limit_visible(page):
        return "blocked"
    if captcha_visible(page):
        return "captcha"
    try:
        button_text = " ".join(send_code_button(page).inner_text().split())
    except Exception:
        button_text = ""
    page_text = body_text(page)
    if re.search(r"resend|code sent|sent to your phone|sms sent", f"{button_text}\n{page_text}", re.IGNORECASE):
        return "sent"
    if re.search(r"\b\d+\s*s\b", button_text, re.IGNORECASE):
        return "sent"
    if button_text and "send code" not in button_text.lower() and re.search(r"\d", button_text):
        return "sent"
    if re.search(r"enter a valid|invalid phone|phone number is invalid", page_text, re.IGNORECASE):
        return "validation"
    return "unknown"


def classify_submit_response(page: Page, previous_url: str) -> str:
    if rate_limit_visible(page):
        return "blocked"
    text = body_text(page)
    if CODE_ERROR.search(text):
        return "error"
    if ACCOUNT_CONFIRMED.search(text):
        return "confirmed"
    if FOLLOW_UP.search(text):
        return "follow_up"
    if "/phone-or-email/phone" not in page.url and page.url != previous_url:
        return "follow_up"
    if captcha_visible(page):
        return "captcha"
    return "unknown"


def wait_for_site_response(page: Page, timeout_ms: int = 20000) -> None:
    try:
        page.wait_for_function(
            """() => {
                const text = (document.body && document.body.innerText || '').toLowerCase();
                const button = document.querySelector('[data-e2e="send-code-button"]');
                const buttonText = (button && button.innerText || '').toLowerCase();
                const combined = text + ' ' + buttonText;
                if (/resend|code sent|try again later|too many|captcha|verify to continue|invalid phone|incorrect|expired code|\\d+\\s*s/.test(combined)) {
                    return true;
                }
                if (button && button.disabled && /\\d/.test(buttonText) && !buttonText.includes('send code')) {
                    return true;
                }
                const frames = document.querySelectorAll('iframe');
                for (const frame of frames) {
                    const src = (frame.src || '').toLowerCase();
                    const box = frame.getBoundingClientRect();
                    if (box.width > 50 && box.height > 50 && /captcha|verifycenter/.test(src)) {
                        return true;
                    }
                }
                return false;
            }""",
            timeout=timeout_ms,
        )
    except PlaywrightTimeoutError:
        return


def _visible(locator) -> bool:
    return first_visible(locator) is not None


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def _has_number(text: str, expected: int) -> bool:
    return str(expected) in re.findall(r"\d+", text or "")


def _selected_label(combobox) -> str:
    """Read the closed combobox label without the hidden option list."""
    try:
        return combobox.evaluate(
            """element => {
                const copy = element.cloneNode(true);
                const list = copy.querySelector('[role="listbox"]');
                if (list) list.remove();
                return (copy.innerText || '').trim();
            }"""
        )
    except Exception:
        return combobox.inner_text()
