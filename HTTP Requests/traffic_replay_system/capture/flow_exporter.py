"""Load and save captured HTTP flows as JSON. Never overwrite raw dumps on decode."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def save_flows(path: Path, flows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(flows, indent=2), encoding="utf-8")


def load_flows(path: Path) -> list[dict[str, Any]]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        raise ValueError("Flow file must contain a JSON list.")
    return loaded


def load_flow_dir(directory: Path) -> list[dict[str, Any]]:
    flows: list[dict[str, Any]] = []
    if not directory.is_dir():
        return flows
    for path in sorted(directory.glob("*.json")):
        flows.extend(load_flows(path))
    flows.sort(key=lambda item: item.get("order", 0))
    return flows
