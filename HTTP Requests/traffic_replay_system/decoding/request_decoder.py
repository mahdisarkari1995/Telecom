"""Decode request bodies without changing the raw capture files."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs


def decode_request(flow: dict[str, Any]) -> dict[str, Any]:
    content_type = str(flow.get("request_content_type") or "").lower()
    body = str(flow.get("request_body") or "")
    decoded: dict[str, Any] = {
        "format": "empty",
        "data": None,
        "opaque": False,
        "note": "",
    }
    if not body.strip():
        return decoded
    if "json" in content_type or body.lstrip().startswith(("{", "[")):
        try:
            decoded["format"] = "json"
            decoded["data"] = json.loads(body)
            return decoded
        except json.JSONDecodeError:
            decoded["format"] = "text"
            decoded["opaque"] = True
            decoded["note"] = "Body was not valid JSON."
            decoded["data"] = body
            return decoded
    if "x-www-form-urlencoded" in content_type:
        decoded["format"] = "form"
        decoded["data"] = {
            key: values[0] if len(values) == 1 else values for key, values in parse_qs(body).items()
        }
        return decoded
    decoded["format"] = "text"
    decoded["data"] = body
    decoded["opaque"] = True
    decoded["note"] = "Content type was not decoded beyond text."
    return decoded
