"""Status lines, masked logs, and failure records."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCREENSHOT_DIR = PROJECT_ROOT / "artifacts" / "screenshots"
LOG_PATH = PROJECT_ROOT / "artifacts" / "status.log"

_LONG_NUMBER = re.compile(r"\+?\d[\d\s\-()]{5,}\d")
_SIX_DIGIT_CODE = re.compile(r"\b\d{6}\b")
_ERROR_LINE = re.compile(
    r"error|invalid|required|try again|too many|incorrect|expired|captcha|verify to continue|blocked",
    re.IGNORECASE,
)


def mask_phone(calling_code: str, national_number: str) -> str:
    """Show the calling code and the last two national digits."""
    digits = re.sub(r"\D", "", national_number)
    last_two = digits[-2:] if len(digits) >= 2 else "**"
    code = re.sub(r"\D", "", calling_code)
    return f"+{code}***{last_two}"


def mask_text(text: str, secrets: list[str] | None = None) -> str:
    """Remove phone numbers and verification-code-shaped values from text."""
    masked = text or ""
    for secret in secrets or []:
        if secret and secret in masked:
            masked = masked.replace(secret, "***")
    masked = _LONG_NUMBER.sub("[redacted-phone]", masked)
    masked = _SIX_DIGIT_CODE.sub("******", masked)
    return masked


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class PageState:
    url: str
    title: str
    headings: list[str]


class Reporter:
    def __init__(self, log_path: Path = LOG_PATH) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def step(self, number: int, message: str) -> None:
        self._emit(f"[Step {number}] {message}")

    def status(self, message: str) -> None:
        self._emit(f"[Status] {message}")

    def record_failure(
        self,
        page,
        step: int,
        message: str,
        secrets: list[str] | None = None,
    ) -> None:
        self.step(step, message)
        state = read_page_state(page)
        error_text = mask_text(visible_error_text(page), secrets)
        try:
            screenshot = save_screenshot(page, step)
        except Exception as exc:
            screenshot = f"(screenshot failed: {mask_text(str(exc), secrets)})"
        record = " ".join(
            [
                f"failure step={step}",
                f"time={utc_now()}",
                f"url={mask_text(state.url, secrets)}",
                f"title={mask_text(state.title, secrets)}",
                f"headings={mask_text(' | '.join(state.headings), secrets)}",
                f"error={error_text or '(none visible)'}",
                f"screenshot={screenshot}",
            ]
        )
        self._append(record)

    def _emit(self, line: str) -> None:
        print(line, flush=True)
        self._append(line)

    def _append(self, line: str) -> None:
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def read_page_state(page) -> PageState:
    headings: list[str] = []
    try:
        found = page.get_by_role("heading")
        for index in range(min(found.count(), 8)):
            text = " ".join(found.nth(index).inner_text().split())
            if text:
                headings.append(text)
    except Exception:
        headings = []
    try:
        url = page.url
    except Exception:
        url = ""
    try:
        title = page.title()
    except Exception:
        title = ""
    return PageState(url=url, title=title, headings=headings)


def visible_error_text(page) -> str:
    chunks: list[str] = []
    try:
        alerts = page.get_by_role("alert")
        for index in range(min(alerts.count(), 3)):
            alert = alerts.nth(index)
            if alert.is_visible():
                text = " ".join(alert.inner_text().split())
                if text:
                    chunks.append(text)
    except Exception:
        pass
    try:
        body = page.locator("body").inner_text(timeout=3000)
    except Exception:
        body = ""
    for line in body.splitlines():
        cleaned = " ".join(line.split())
        if cleaned and _ERROR_LINE.search(cleaned):
            chunks.append(cleaned)
        if len(chunks) >= 6:
            break
    return " | ".join(chunks)[:500]


def save_screenshot(page, step: int) -> Path:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = SCREENSHOT_DIR / f"step-{step}-{stamp}.png"
    page.screenshot(path=str(path), full_page=True)
    return path
