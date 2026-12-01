"""CLI: python -m traffic_replay_system capture|decode|analyze|replay|validate|run"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

from traffic_replay_system.agents.analysis_agent import AnalysisAgent
from traffic_replay_system.agents.capture_agent import CaptureAgent
from traffic_replay_system.agents.decoding_agent import DecodingAgent
from traffic_replay_system.agents.master_agent import MasterAgent
from traffic_replay_system.agents.replay_agent import ReplayAgent
from traffic_replay_system.agents.validation_agent import ValidationAgent
from traffic_replay_system.analysis.samplelogin_guide import SAMPLELOGIN_STEPS, score_guide
from traffic_replay_system.capture.flow_exporter import load_flows
from traffic_replay_system.eligibility import UserDeclined, print_eligible, prompt_eligible
from traffic_replay_system.http_batch import run_http_batch
from traffic_replay_system.capture.http_client import PUBLIC_TIKTOK_URL, get_url
from traffic_replay_system.capture.mitm_process import start_mitmdump, stop_mitmdump
from traffic_replay_system.config.settings import MITM_HOST, MITM_PORT, RAW_FLOWS, SAMPLE_FLOWS
from traffic_replay_system.mock_server import serve


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Capture and replay authorized HTTP traffic.")
    parser.add_argument(
        "command",
        choices=("eligible", "batch", "capture", "fetch", "guide", "decode", "analyze", "replay", "validate", "run"),
    )
    parser.add_argument("--flows", type=Path, default=None, help="Raw JSON file or directory.")
    parser.add_argument("--mode", choices=("mock", "live"), default="mock")
    parser.add_argument("--base-url", default=None, help="Authorized host for live replay only.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "capture":
        script = Path(__file__).resolve().parent / "capture" / "mitm_addon.py"
        print(
            "No browser is required. Start mitmproxy with:\n"
            f"  python -m mitmproxy.tools.dump -s \"{script}\" --listen-host {MITM_HOST} --listen-port {MITM_PORT}\n"
            "Then run: python -m traffic_replay_system fetch\n"
            "That sends HTTP through mitmproxy and saves TikTok's response. It does not open Chrome or Firefox."
        )
        return 0
    if args.command == "fetch":
        process = start_mitmdump()
        try:
            result = get_url(PUBLIC_TIKTOK_URL)
        finally:
            stop_mitmdump(process)
        print(f"status: {result['status_code']}")
        print(f"content-type: {result['content_type']}")
        print(f"duration_ms: {result['duration_ms']}")
        print("body_preview:")
        print(result["body_preview"])
        print("Saved flows (if any) are in traffic_replay_system/data/raw_flows/capture.json")
        return 0 if result["status_code"] else 1
    if args.command == "eligible":
        try:
            print("[Path] HTTP_LAB")
            print_eligible(prompt_eligible())
        except UserDeclined as exc:
            print(str(exc))
            return 1
        return 0
    if args.command == "batch":
        try:
            return run_http_batch()
        except UserDeclined as exc:
            print(str(exc))
            return 1
    if args.command == "guide":
        print("[Path] HTTP_LAB")
        print("[Path] HTTP_LAB is count-only plus public GET pages. It does not open a browser.")
        try:
            print_eligible(prompt_eligible())
        except UserDeclined as exc:
            print(str(exc))
            return 1
        print("Procedure guide: samplelogin.mht (UI recording only).")
        live: list[dict] = []
        process = start_mitmdump()
        try:
            for step in SAMPLELOGIN_STEPS:
                url = step.get("url")
                if not url:
                    continue
                result = get_url(url)
                live.append(
                    {
                        "method": "GET",
                        "url": result["url"],
                        "path": urlparse(result["url"]).path or "/",
                        "status_code": result["status_code"],
                    }
                )
                print(f"GET {url} -> {result['status_code']} ({result['duration_ms']} ms)")
        finally:
            stop_mitmdump(process)
        capture = RAW_FLOWS / "capture.json"
        captured = load_flows(capture) if capture.is_file() else []
        flows = live + captured
        print("")
        print("| Step | Name | Status | Evidence |")
        print("|------|------|--------|----------|")
        for row in score_guide(flows):
            print(f"| {row['id']} | {row['name']} | {row['status']} | {row['evidence']} |")
        print("")
        print("Use phone, birthday, phone, and Send code stay UI-only. This lab does not POST unofficial signup APIs.")
        return 0
    flows = CaptureAgent().run(args.flows or SAMPLE_FLOWS)
    if args.command == "decode":
        DecodingAgent().run(flows)
        return 0
    decoded = DecodingAgent().run(flows)
    if args.command == "analyze":
        graph = AnalysisAgent().run(decoded)
        print(json.dumps(graph, indent=2))
        return 0
    graph = AnalysisAgent().run(decoded)
    if args.command in {"replay", "run", "validate"}:
        server = None
        if args.mode == "mock":
            server = serve()
        try:
            results = ReplayAgent().run(decoded, mode=args.mode, base_url=args.base_url)
            if args.command == "replay":
                print(json.dumps([{k: v for k, v in item.items() if k != "replay_body"} for item in results], indent=2))
                return 0
            report = ValidationAgent().run(results, graph)
            print(f"Report: {report}")
        finally:
            if server is not None:
                server.shutdown()
        return 0
    if args.command == "run":
        report = MasterAgent().run(args.flows, mode=args.mode, base_url=args.base_url)
        print(f"Report: {report}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
