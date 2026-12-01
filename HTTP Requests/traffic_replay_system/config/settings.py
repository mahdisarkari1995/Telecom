"""Paths and replay rules. Do not put passwords in this file."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
RAW_FLOWS = DATA / "raw_flows"
DECODED_FLOWS = DATA / "decoded_flows"
REPORTS = DATA / "reports"
SAMPLE_FLOWS = RAW_FLOWS / "sample"

MITM_HOST = "127.0.0.1"
MITM_PORT = 8080
MOCK_HOST = "127.0.0.1"
MOCK_PORT = 8765
MOCK_BASE_URL = f"http://{MOCK_HOST}:{MOCK_PORT}"

REDACT_HEADER_NAMES = {
    "authorization",
    "cookie",
    "set-cookie",
    "proxy-authorization",
    "x-csrf-token",
    "x-token",
}
PROTECTED_HEADER_NAMES = {
    "x-gorgon",
    "x-argus",
    "x-ladon",
    "x-khronos",
    "x-ss-stub",
    "x-ss-req-ticket",
}
DYNAMIC_JSON_KEYS = {"ts", "timestamp", "time", "request_id", "requestId", "nonce", "trace_id"}

DEFAULT_REPLAY_MODE = "mock"  # mock | live


def ensure_dirs() -> None:
    for path in (RAW_FLOWS, DECODED_FLOWS, REPORTS, SAMPLE_FLOWS):
        path.mkdir(parents=True, exist_ok=True)
