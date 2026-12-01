"""Compare original and replayed responses, ignoring known dynamic JSON keys."""

from __future__ import annotations

import json
from typing import Any

from traffic_replay_system.config.settings import DYNAMIC_JSON_KEYS


def _json_keys(body: str) -> set[str]:
    try:
        loaded = json.loads(body)
    except json.JSONDecodeError:
        return set()
    keys: set[str] = set()

    def walk(value: Any, prefix: str = "") -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                path = f"{prefix}.{key}" if prefix else str(key)
                keys.add(path)
                walk(item, path)
        elif isinstance(value, list) and value:
            walk(value[0], prefix + "[]")

    walk(loaded)
    return keys


def compare_one(result: dict[str, Any]) -> dict[str, Any]:
    if result.get("skipped"):
        return {
            "order": result.get("order"),
            "verdict": "skipped",
            "notes": [result.get("reason") or "dynamic/protected field — not replayed"],
        }
    notes: list[str] = []
    original_status = result.get("original_status")
    replay_status = result.get("replay_status")
    if replay_status is None:
        return {"order": result.get("order"), "verdict": "error", "notes": [result.get("reason") or "No response"]}
    status_match = original_status == replay_status
    if not status_match:
        notes.append(f"Status {original_status} vs {replay_status}")
    original_keys = _json_keys(str(result.get("original_body") or ""))
    replay_keys = _json_keys(str(result.get("replay_body") or ""))
    missing = {key for key in original_keys if key.split(".")[-1] not in DYNAMIC_JSON_KEYS} - replay_keys
    extra = {key for key in replay_keys if key.split(".")[-1] not in DYNAMIC_JSON_KEYS} - original_keys
    if missing:
        notes.append("Missing JSON keys: " + ", ".join(sorted(missing)))
    if extra:
        notes.append("Extra JSON keys: " + ", ".join(sorted(extra)))
    if status_match and not missing:
        verdict = "match"
    else:
        verdict = "difference"
    return {"order": result.get("order"), "verdict": verdict, "notes": notes}


def compare_all(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [compare_one(item) for item in results]
