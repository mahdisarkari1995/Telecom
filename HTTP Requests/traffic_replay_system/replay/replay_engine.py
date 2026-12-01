"""Replay reconstructed requests against the mock server or an authorized host."""

from __future__ import annotations

from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from traffic_replay_system.config.settings import DEFAULT_REPLAY_MODE, MOCK_BASE_URL
from traffic_replay_system.reconstruction.request_builder import build_request
from traffic_replay_system.replay.session_manager import ReplaySession


def replay_flows(
    flows: list[dict[str, Any]],
    mode: str = DEFAULT_REPLAY_MODE,
    base_url: str | None = None,
) -> list[dict[str, Any]]:
    target = MOCK_BASE_URL if mode == "mock" else base_url
    if not target:
        raise ValueError("Live replay needs an authorized base URL.")
    session = ReplaySession()
    results: list[dict[str, Any]] = []
    for flow in sorted(flows, key=lambda item: item.get("order", 0)):
        built = build_request(flow, base_url=target)
        if mode == "live" and built["skipped_protected_headers"]:
            results.append(
                {
                    "order": built["order"],
                    "skipped": True,
                    "reason": built["not_replayed_reason"],
                    "original_status": flow.get("status_code"),
                    "replay_status": None,
                    "replay_body": "",
                    "replay_content_type": "",
                }
            )
            continue
        headers = dict(built["headers"])
        cookie = session.cookie_header(built["url"])
        if cookie:
            headers["Cookie"] = cookie
        payload = (built["content"] or "").encode("utf-8") if built["content"] else None
        request = Request(built["url"], data=payload, method=built["method"])
        for name, value in headers.items():
            if name.lower() in {"host", "content-length"}:
                continue
            request.add_header(name, value)
        try:
            with urlopen(request, timeout=15) as response:
                body = response.read().decode("utf-8", errors="replace")
                status = int(response.status)
                content_type = response.headers.get("content-type", "")
                session.apply_response_headers(built["url"], dict(response.headers.items()))
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            status = int(exc.code)
            content_type = exc.headers.get("content-type", "") if exc.headers else ""
        except URLError as exc:
            results.append(
                {
                    "order": built["order"],
                    "skipped": False,
                    "reason": str(exc.reason),
                    "original_status": flow.get("status_code"),
                    "replay_status": None,
                    "replay_body": "",
                    "replay_content_type": "",
                }
            )
            continue
        results.append(
            {
                "order": built["order"],
                "skipped": False,
                "reason": "",
                "original_status": flow.get("status_code"),
                "replay_status": status,
                "replay_body": body,
                "replay_content_type": content_type,
                "original_body": flow.get("response_body") or "",
                "original_content_type": flow.get("response_content_type") or "",
            }
        )
    return results
