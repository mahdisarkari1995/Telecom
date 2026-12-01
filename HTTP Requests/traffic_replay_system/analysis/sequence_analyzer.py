"""Order captured flows and list reused values."""

from __future__ import annotations

from typing import Any


def ordered_sequence(flows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(flows, key=lambda item: item.get("order", 0))


def flatten_strings(value: Any, prefix: str = "") -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            found.extend(flatten_strings(item, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(flatten_strings(item, f"{prefix}[{index}]"))
    elif value is not None and str(value).strip() != "":
        text = str(value)
        if len(text) >= 4:
            found.append((prefix, text))
    return found
