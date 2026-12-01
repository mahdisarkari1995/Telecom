"""Check that a capture export exists."""

from __future__ import annotations

from pathlib import Path

from traffic_replay_system.capture.flow_exporter import load_flow_dir, load_flows
from traffic_replay_system.config.settings import RAW_FLOWS, SAMPLE_FLOWS


class CaptureAgent:
    name = "capture"

    def run(self, path: Path | None = None) -> list[dict]:
        if path is not None and path.is_file():
            return load_flows(path)
        if path is not None and path.is_dir():
            return load_flow_dir(path)
        sample = load_flow_dir(SAMPLE_FLOWS)
        if sample:
            return sample
        live = RAW_FLOWS / "capture.json"
        if live.is_file():
            return load_flows(live)
        raise FileNotFoundError("No captured flows were found. Run mitmdump first or use the sample fixture.")
