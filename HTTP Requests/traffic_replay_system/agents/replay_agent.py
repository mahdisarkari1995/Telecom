from __future__ import annotations

from traffic_replay_system.config.settings import DEFAULT_REPLAY_MODE
from traffic_replay_system.replay.replay_engine import replay_flows


class ReplayAgent:
    name = "replay"

    def run(self, flows: list[dict], mode: str = DEFAULT_REPLAY_MODE, base_url: str | None = None) -> list[dict]:
        return replay_flows(flows, mode=mode, base_url=base_url)
