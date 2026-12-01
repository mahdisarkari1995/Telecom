"""mitmproxy addon: export Chrome HTTPS flows as JSON. Run: mitmdump -s capture/mitm_addon.py"""

from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

RAW_FLOWS = Path(__file__).resolve().parents[1] / "data" / "raw_flows"

try:
    from mitmproxy import http
except ImportError:  # pragma: no cover
    http = None  # type: ignore

_ORDER = 0
_FLOWS: list[dict] = []


def _headers(headers) -> dict[str, str]:
    return {str(key): str(value) for key, value in headers.items()}


def _body(content: bytes | None, limit: int = 200_000) -> str:
    if not content:
        return ""
    text = content[:limit].decode("utf-8", errors="replace")
    return text


def response(flow) -> None:  # mitmproxy hook
    global _ORDER
    request = flow.request
    response = flow.response
    parsed = urlparse(request.pretty_url)
    _ORDER += 1
    record = {
        "order": _ORDER,
        "timestamp": time.time(),
        "method": request.method,
        "url": request.pretty_url,
        "host": request.host,
        "path": parsed.path,
        "query": {key: values[0] if len(values) == 1 else values for key, values in parse_qs(parsed.query).items()},
        "request_headers": _headers(request.headers),
        "request_content_type": request.headers.get("content-type", ""),
        "request_body": _body(request.content),
        "status_code": int(response.status_code) if response is not None else None,
        "response_headers": _headers(response.headers) if response is not None else {},
        "response_content_type": (response.headers.get("content-type", "") if response is not None else ""),
        "response_body": _body(response.content) if response is not None else "",
        "duration_ms": int((flow.response.timestamp_end - flow.request.timestamp_start) * 1000)
        if response is not None and flow.response.timestamp_end and flow.request.timestamp_start
        else None,
    }
    _FLOWS.append(record)
    RAW_FLOWS.mkdir(parents=True, exist_ok=True)
    out = RAW_FLOWS / "capture.json"
    out.write_text(json.dumps(_FLOWS, indent=2), encoding="utf-8")


addons = []
