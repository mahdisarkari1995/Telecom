from __future__ import annotations

import json

from traffic_replay_system.analysis.dependency_analyzer import analyze_dependencies
from traffic_replay_system.config.settings import DECODED_FLOWS, ensure_dirs


class AnalysisAgent:
    name = "analysis"

    def run(self, flows: list[dict]) -> dict:
        ensure_dirs()
        graph = analyze_dependencies(flows)
        (DECODED_FLOWS / "dependency_graph.json").write_text(json.dumps(graph, indent=2), encoding="utf-8")
        return graph
