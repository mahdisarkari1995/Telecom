"""HTTP phase before the headed UI. Public GET only. No Send code POST."""

from __future__ import annotations

import sys

from assistant.execution import HTTP_LAB, path_line
from assistant.reporting import PROJECT_ROOT, Reporter

PUBLIC_URLS = (
    "https://www.tiktok.com/",
    "https://www.tiktok.com/login",
    "https://www.tiktok.com/signup/phone-or-email/phone",
)


def run_http_prelude(reporter: Reporter) -> None:
    reporter.status(path_line(HTTP_LAB))
    reporter.status(
        f"[Path] {HTTP_LAB} public GET only. TikTok has no Send code API. "
        "BROWSER_ASSISTANT then opens the signup form, fills it, and clicks Send code once."
    )
    http_root = PROJECT_ROOT / "HTTP Requests"
    if str(http_root) not in sys.path:
        sys.path.insert(0, str(http_root))
    try:
        from traffic_replay_system.capture.http_client import get_url
        from traffic_replay_system.capture.mitm_process import start_mitmdump, stop_mitmdump
    except ImportError as exc:
        reporter.status(f"[Path] {HTTP_LAB} public fetch skipped: {exc}. Continuing to BROWSER_ASSISTANT.")
        return
    process = None
    try:
        process = start_mitmdump()
        for url in PUBLIC_URLS:
            result = get_url(url)
            reporter.status(
                f"[Path] {HTTP_LAB} GET {url} -> {result.get('status_code')} "
                f"({result.get('duration_ms')} ms)"
            )
    except Exception as exc:
        reporter.status(
            f"[Path] {HTTP_LAB} public fetch failed: {exc}. Continuing to BROWSER_ASSISTANT."
        )
    finally:
        if process is not None:
            try:
                stop_mitmdump(process)
            except Exception:
                pass
    reporter.status(
        f"[Path] {HTTP_LAB} finished. Send code requires BROWSER_ASSISTANT UI."
    )
