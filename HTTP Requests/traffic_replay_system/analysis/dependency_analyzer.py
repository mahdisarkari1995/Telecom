"""Find values that later requests reuse from earlier responses."""

from __future__ import annotations

from typing import Any

from traffic_replay_system.analysis.sequence_analyzer import flatten_strings, ordered_sequence
from traffic_replay_system.config.settings import DYNAMIC_JSON_KEYS


def analyze_dependencies(flows: list[dict[str, Any]]) -> dict[str, Any]:
    sequence = ordered_sequence(flows)
    produced: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    dynamic_fields: set[str] = set()
    for flow in sequence:
        order = flow.get("order")
        response = flow.get("decoded_response") or {}
        if response.get("format") == "json":
            for path, text in flatten_strings(response.get("data")):
                produced.setdefault(text, {"from_order": order, "path": path})
                leaf = path.split(".")[-1].split("[")[0]
                if leaf in DYNAMIC_JSON_KEYS:
                    dynamic_fields.add(path)
        request_values = []
        request_values.extend(flatten_strings(flow.get("query") or {}))
        decoded_req = flow.get("decoded_request") or {}
        if decoded_req.get("format") in {"json", "form"}:
            request_values.extend(flatten_strings(decoded_req.get("data")))
        for header, value in (flow.get("request_headers") or {}).items():
            if str(header).lower() in {"cookie", "authorization"}:
                request_values.append((f"header.{header}", str(value)))
        for path, text in request_values:
            source = produced.get(text)
            if source and source["from_order"] != order:
                edges.append(
                    {
                        "from_order": source["from_order"],
                        "to_order": order,
                        "value_path": source["path"],
                        "used_as": path,
                        "assumption": False,
                    }
                )
    return {
        "sequence": [
            {
                "order": flow.get("order"),
                "method": flow.get("method"),
                "url": flow.get("url"),
                "status_code": flow.get("status_code"),
            }
            for flow in sequence
        ],
        "dependencies": edges,
        "dynamic_fields": sorted(dynamic_fields),
        "independent": [
            flow.get("order")
            for flow in sequence
            if flow.get("order") not in {edge["to_order"] for edge in edges}
        ],
    }
