from __future__ import annotations

from pathlib import Path

from traffic_replay_system.validation.report_generator import write_reports
from traffic_replay_system.validation.response_comparator import compare_all


class ValidationAgent:
    name = "validation"

    def run(self, results: list[dict], graph: dict) -> Path:
        comparisons = compare_all(results)
        return write_reports(comparisons, results, graph)
