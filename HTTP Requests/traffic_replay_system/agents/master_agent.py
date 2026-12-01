"""Coordinate capture → decode → analyze → replay → validate."""

from __future__ import annotations

from pathlib import Path

from traffic_replay_system.agents.analysis_agent import AnalysisAgent
from traffic_replay_system.agents.capture_agent import CaptureAgent
from traffic_replay_system.agents.decoding_agent import DecodingAgent
from traffic_replay_system.agents.replay_agent import ReplayAgent
from traffic_replay_system.agents.validation_agent import ValidationAgent
from traffic_replay_system.config.settings import DEFAULT_REPLAY_MODE


class MasterAgent:
    def run(
        self,
        path: Path | None = None,
        mode: str = DEFAULT_REPLAY_MODE,
        base_url: str | None = None,
    ) -> Path:
        flows = CaptureAgent().run(path)
        decoded = DecodingAgent().run(flows)
        graph = AnalysisAgent().run(decoded)
        results = ReplayAgent().run(decoded, mode=mode, base_url=base_url)
        return ValidationAgent().run(results, graph)
