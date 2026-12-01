from __future__ import annotations

import json
from pathlib import Path

from traffic_replay_system.config.settings import DECODED_FLOWS, ensure_dirs
from traffic_replay_system.decoding.response_decoder import decode_flow
from traffic_replay_system.validation.report_generator import redact_flow


class DecodingAgent:
    name = "decoding"

    def run(self, flows: list[dict]) -> list[dict]:
        ensure_dirs()
        decoded = [decode_flow(flow) for flow in flows]
        out = DECODED_FLOWS / "decoded.json"
        out.write_text(json.dumps([redact_flow(item) for item in decoded], indent=2), encoding="utf-8")
        return decoded
