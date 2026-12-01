"""HTTP_LAB customer count only. Does not open a browser or Send code."""

from __future__ import annotations

from typing import Callable

from traffic_replay_system.eligibility import UserDeclined, print_eligible, prompt_eligible

HTTP_LAB = "HTTP_LAB"


def announce_http_lab() -> None:
    print(f"[Path] {HTTP_LAB}", flush=True)
    print(
        f"[Path] {HTTP_LAB} is count-only. It does not open a browser or Send code. "
        "For signup run: python -m assistant",
        flush=True,
    )


def run_http_batch(input_func: Callable[..., str] = input, fetch_pages: bool = True) -> int:
    del fetch_pages
    announce_http_lab()
    result = prompt_eligible(input_func)
    if not result.get("count"):
        raise UserDeclined("No eligible customers were found for that country and company.")
    print_eligible(result)
    print(
        f"[Path] {HTTP_LAB} will not launch a browser. "
        "Run python -m assistant from the TikTok folder for BROWSER_ASSISTANT."
    )
    return 0
