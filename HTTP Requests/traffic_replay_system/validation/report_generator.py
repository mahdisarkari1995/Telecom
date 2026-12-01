"""Write redacted JSON and Markdown validation reports."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from traffic_replay_system.config.settings import REPORTS, ensure_dirs
from traffic_replay_system.reconstruction.request_builder import redact_headers


def write_reports(
    comparisons: list[dict[str, Any]],
    results: list[dict[str, Any]],
    graph: dict[str, Any],
) -> Path:
    ensure_dirs()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = REPORTS / f"report-{stamp}.json"
    md_path = REPORTS / f"report-{stamp}.md"
    payload = {
        "generated_at": stamp,
        "comparisons": comparisons,
        "graph": graph,
        "replay": [
            {
                "order": item.get("order"),
                "skipped": item.get("skipped"),
                "reason": item.get("reason"),
                "original_status": item.get("original_status"),
                "replay_status": item.get("replay_status"),
            }
            for item in results
        ],
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    lines = [
        "# Traffic replay report",
        "",
        f"Generated: {stamp}",
        "",
        "| Order | Verdict | Notes |",
        "|-------|---------|-------|",
    ]
    for row in comparisons:
        notes = "; ".join(row.get("notes") or []) or ""
        lines.append(f"| {row.get('order')} | {row.get('verdict')} | {notes} |")
    lines.extend(["", "Secrets were redacted. Protected signatures were not forged."])
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return md_path


def redact_flow(flow: dict[str, Any]) -> dict[str, Any]:
    copy = dict(flow)
    copy["request_headers"] = redact_headers(dict(flow.get("request_headers") or {}))
    copy["response_headers"] = redact_headers(dict(flow.get("response_headers") or {}))
    return copy
