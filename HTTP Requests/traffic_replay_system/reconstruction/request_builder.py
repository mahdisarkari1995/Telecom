"""Build replayable requests. Skip protected signatures instead of forging them."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from traffic_replay_system.config.settings import PROTECTED_HEADER_NAMES, REDACT_HEADER_NAMES


def _drop_protected(headers: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    kept: dict[str, str] = {}
    skipped: list[str] = []
    for name, value in headers.items():
        lower = name.lower()
        if lower in PROTECTED_HEADER_NAMES:
            skipped.append(name)
            continue
        kept[name] = value
    return kept, skipped


def build_request(flow: dict[str, Any], base_url: str | None = None) -> dict[str, Any]:
    headers, skipped = _drop_protected(dict(flow.get("request_headers") or {}))
    url = str(flow.get("url") or "")
    if base_url:
        parsed = urlparse(url)
        url = base_url.rstrip("/") + parsed.path
        if parsed.query:
            url += "?" + parsed.query
    return {
        "order": flow.get("order"),
        "method": str(flow.get("method") or "GET").upper(),
        "url": url,
        "headers": headers,
        "content": flow.get("request_body") or None,
        "skipped_protected_headers": skipped,
        "not_replayed": bool(skipped),
        "not_replayed_reason": (
            "dynamic/protected field — not replayed" if skipped else ""
        ),
    }


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    redacted = {}
    for name, value in headers.items():
        if name.lower() in REDACT_HEADER_NAMES:
            redacted[name] = "[redacted]"
        else:
            redacted[name] = value
    return redacted
