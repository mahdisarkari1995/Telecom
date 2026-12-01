"""Named execution paths. Browser signup never falls back to HTTP listing."""

from __future__ import annotations

BROWSER_ASSISTANT = "BROWSER_ASSISTANT"
HTTP_LAB = "HTTP_LAB"
HTTP_LISTING_MARK = "Listed over HTTP"
FAST_UI = False


def path_line(path: str) -> str:
    return f"[Path] {path}"


def combined_path_detail() -> str:
    return (
        f"[Path] HTTP then UI: ask Country and Company only. {HTTP_LAB} fetches "
        "homepage/login/signup documents once, then local-proxy Firefox opens the signup form, "
        "fills it, and clicks Send code once. CAPTCHA stays human-only."
    )


def browser_path_detail() -> str:
    return (
        f"[Path] {BROWSER_ASSISTANT} launches a headed browser after Y. "
        f"It does not use {HTTP_LAB} listing."
    )


def http_path_detail() -> str:
    return (
        f"[Path] {HTTP_LAB} is count-only. It does not open a browser or Send code. "
        f"For signup run: python -m assistant"
    )


def refuse_http_fallback(message: str) -> None:
    if HTTP_LISTING_MARK in (message or ""):
        raise RuntimeError(
            f"{BROWSER_ASSISTANT} refused a silent fallback to {HTTP_LAB} listing."
        )
