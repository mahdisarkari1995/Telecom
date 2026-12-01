"""Detect a human-verification challenge and wait for the operator to solve it.

This module never clicks, drags, or types inside a challenge, and it never
calls a CAPTCHA-solving service.
"""

from __future__ import annotations

import re
import sys
import time

from assistant.browser import body_text

CAPTCHA_TEXT = re.compile(
    r"verify to continue|verify you are human|drag the slider|slide to complete|"
    r"security verification|captcha|select all squares|puzzle piece|"
    r"confirm you(?:'|’)re human|human verification",
    re.IGNORECASE,
)
RATE_LIMIT_TEXT = re.compile(
    r"too many attempts|try again later|maximum number of attempts|too many requests|"
    r"temporarily blocked|request temporarily blocked|please try again later",
    re.IGNORECASE,
)
CAPTCHA_FRAME = ("captcha", "verifycenter")
CAPTCHA_TIMEOUT_SECONDS = 180


def rate_limit_visible(page) -> bool:
    return bool(RATE_LIMIT_TEXT.search(body_text(page)))


def captcha_visible(page) -> bool:
    if CAPTCHA_TEXT.search(body_text(page)):
        return True
    for frame in page.frames:
        if frame == page.main_frame:
            continue
        url = (frame.url or "").lower()
        if any(token in url for token in CAPTCHA_FRAME) and _frame_is_visible(frame):
            return True
        if CAPTCHA_TEXT.search(body_text(frame, timeout=1000)):
            return True
    return False


def wait_for_operator(page, reporter, step: int) -> bool:
    """Pause while the person at the keyboard completes the visible challenge.

    Returns True when a single re-check shows the challenge is gone.
    """
    if not captcha_visible(page):
        return True
    reporter.step(
        step,
        "Human verification required. Complete it in the Edge window, then press Enter.",
    )
    _wait_for_enter_or_clear(page)
    if captcha_visible(page):
        return False
    reporter.step(step, "Human verification is no longer visible.")
    return True


def _wait_for_enter_or_clear(page) -> None:
    deadline = time.monotonic() + CAPTCHA_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if not captcha_visible(page):
            return
        if _enter_pressed():
            return
        page.wait_for_timeout(300)


def _enter_pressed() -> bool:
    if sys.platform != "win32":
        return False
    import msvcrt

    if not msvcrt.kbhit():
        return False
    key = msvcrt.getwch()
    return key in ("\r", "\n")


def _frame_is_visible(frame) -> bool:
    try:
        box = frame.frame_element().bounding_box()
    except Exception:
        return False
    return bool(box and box.get("width", 0) > 50 and box.get("height", 0) > 50)
