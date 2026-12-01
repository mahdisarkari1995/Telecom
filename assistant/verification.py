"""Operator-controlled verification. The assistant does not click Send code."""

from __future__ import annotations

from collections.abc import Callable

from assistant.customer import prompt_operator_verification, prompt_send_recheck
from assistant.reporting import Reporter

SEND_MESSAGES = {
    "sent": "TikTok shows that a verification code was sent.",
    "blocked": "Verification request blocked by the website.",
    "validation": "Form validation error.",
    "captcha": "Human verification is still required.",
    "unknown": "TikTok did not show that a verification code was sent.",
    "skipped": "Customer skipped. Verification was not requested.",
}


def is_verification_blocked(message: str | None) -> bool:
    """True for TikTok site blocks, including Step 4 verification blocked."""
    return "blocked by the website" in (message or "").lower()


def is_unknown_send_error(message: str | None) -> bool:
    """True when TikTok did not show a sent-code result after Send code."""
    return "unknown error requiring investigation" in (message or "").lower()


_NO_SEND_CODE_MARKERS = (
    "browser did not start",
    "did not start",
    "local proxy did not start",
    "was not found on the taskbar",
    "did not open",
    "send code was not found",
    "the birthday value",
    "phone number is not found",
    "the phone field",
)


def send_code_was_attempted(message: str | None) -> bool:
    """True only when this customer actually clicked Send code in a headed browser."""
    text = (message or "").strip().lower()
    if not text:
        return False
    if is_verification_blocked(text):
        return True
    if "verification code was sent" in text or "code was sent" in text:
        return True
    if "unknown error requiring investigation" in text:
        return True
    return not any(marker in text for marker in _NO_SEND_CODE_MARKERS)


def wait_for_operator_send(
    reporter: Reporter,
    classify: Callable[[], str],
    wait_site: Callable[[], None],
    wait_captcha: Callable[[], bool],
    input_func=input,
) -> str:
    reporter.step(
        6,
        "Form filled. Review it in the headed browser. Click Send code yourself if you "
        "choose to request a code. Complete any CAPTCHA. The assistant will not click Send code.",
    )
    if prompt_operator_verification(input_func) == "skip":
        reporter.step(6, SEND_MESSAGES["skipped"])
        return "skipped"
    wait_site()
    outcome = _after_captcha(classify(), classify, wait_site, wait_captcha)
    if outcome == "sent":
        reporter.step(6, SEND_MESSAGES["sent"])
        return "sent"
    if outcome != "unknown":
        reporter.step(6, SEND_MESSAGES.get(outcome, SEND_MESSAGES["unknown"]))
        return outcome
    choice = prompt_send_recheck(input_func)
    if choice == "skip":
        reporter.step(6, SEND_MESSAGES["skipped"])
        return "skipped"
    if choice == "fail":
        reporter.step(6, SEND_MESSAGES["unknown"])
        return "unknown"
    wait_site()
    outcome = _after_captcha(classify(), classify, wait_site, wait_captcha)
    if outcome == "sent":
        reporter.step(6, SEND_MESSAGES["sent"])
        return "sent"
    reporter.step(6, SEND_MESSAGES.get(outcome, SEND_MESSAGES["unknown"]))
    return outcome


def _after_captcha(
    outcome: str,
    classify: Callable[[], str],
    wait_site: Callable[[], None],
    wait_captcha: Callable[[], bool],
) -> str:
    if outcome != "captcha":
        return outcome
    if not wait_captcha():
        return "captcha"
    wait_site()
    return classify()
