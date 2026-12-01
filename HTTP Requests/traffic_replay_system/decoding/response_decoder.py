"""Decode response bodies without changing the raw capture files."""

from __future__ import annotations

import json
from typing import Any

from traffic_replay_system.decoding.request_decoder import decode_request


def decode_response(flow: dict[str, Any]) -> dict[str, Any]:
    content_type = str(flow.get("response_content_type") or "").lower()
    body = str(flow.get("response_body") or "")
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
    decoded["format"] = "text"
    decoded["data"] = body
    if "html" not in content_type and "json" not in content_type:
        decoded["opaque"] = True
        decoded["note"] = "Meaning of this payload was not established."
    return decoded


def decode_flow(flow: dict[str, Any]) -> dict[str, Any]:
    record = dict(flow)
    record["decoded_request"] = decode_request(flow)
    record["decoded_response"] = decode_response(flow)
    return record
