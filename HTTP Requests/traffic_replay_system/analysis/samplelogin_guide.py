"""samplelogin.mht is the procedure guide only. UI clicks are not replayed as unofficial APIs."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

# Ordered from samplelogin.mht Descriptions (proxy → TikTok → Sign up → phone → Send code).
SAMPLELOGIN_STEPS = [
    {
        "id": 1,
        "name": "proxy_auth",
        "ui": "Authentication Required (proxy.txt username/password)",
        "http": "proxy CONNECT through mitmproxy",
        "kind": "proxy",
    },
    {
        "id": 2,
        "name": "homepage",
        "ui": "TikTok - Make Your Day (document)",
        "http": "GET https://www.tiktok.com/",
        "kind": "public",
        "url": "https://www.tiktok.com/",
        "match_path": "/",
    },
    {
        "id": 3,
        "name": "login_surface",
        "ui": "Log in | TikTok / Log in to TikTok",
        "http": "GET https://www.tiktok.com/login",
        "kind": "public",
        "url": "https://www.tiktok.com/login",
        "match_path": "/login",
    },
    {
        "id": 4,
        "name": "signup_link",
        "ui": "Sign up (link) in Log in to TikTok",
        "http": "GET https://www.tiktok.com/signup/phone-or-email/phone",
        "kind": "public",
        "url": "https://www.tiktok.com/signup/phone-or-email/phone",
        "match_path": "/signup/phone-or-email/phone",
    },
    {
        "id": 5,
        "name": "use_phone",
        "ui": "Use phone or email (link)",
        "http": "No public document URL in the recording. Client UI after signup HTML.",
        "kind": "ui",
    },
    {
        "id": 6,
        "name": "birthday",
        "ui": "Month / Day / Year comboboxes (April, 22, 1996 in the recording)",
        "http": "UI only in samplelogin.mht. SQL birthday is used by the Firefox assistant.",
        "kind": "ui",
    },
    {
        "id": 7,
        "name": "phone",
        "ui": "Phone number (edit)",
        "http": "UI only. Do not POST a phone over unofficial APIs.",
        "kind": "ui",
    },
    {
        "id": 8,
        "name": "send_code",
        "ui": "Send code (button)",
        "http": "Not replayed. Do not forge send-code requests.",
        "kind": "blocked",
    },
]


def _flow_path(flow: dict[str, Any]) -> str:
    path = str(flow.get("path") or "")
    if path:
        return path.rstrip("/") or "/"
    return urlparse(str(flow.get("url") or "")).path.rstrip("/") or "/"


def _path_matches(wanted: str, actual: str) -> bool:
    wanted = (wanted or "/").rstrip("/") or "/"
    actual = (actual or "/").rstrip("/") or "/"
    if wanted == "/":
        return actual == "/"
    return actual == wanted or actual.startswith(wanted + "/")


def match_step(step: dict[str, Any], flows: list[dict[str, Any]]) -> dict[str, Any]:
    if step["kind"] == "ui":
        return {**step, "status": "ui_only", "evidence": "No HTTP document in the recording; browser UI only."}
    if step["kind"] == "blocked":
        return {
            **step,
            "status": "not_replayed",
            "evidence": "samplelogin.mht clicks Send code; this lab does not send that request.",
        }
    if step["kind"] == "proxy":
        seen = any(int(flow.get("status_code") or 0) == 200 for flow in flows)
        return {
            **step,
            "status": "ok" if seen else "missing",
            "evidence": "mitmproxy CONNECT succeeded" if seen else "No captured flow yet",
        }
    wanted = step.get("match_path") or urlparse(str(step.get("url") or "")).path
    for flow in flows:
        if not _path_matches(str(wanted), _flow_path(flow)):
            continue
        if int(flow.get("status_code") or 0) not in {200, 301, 302, 303, 307, 308}:
            continue
        method = flow.get("method") or "GET"
        return {
            **step,
            "status": "ok",
            "evidence": f"{method} {flow.get('url')} -> {flow.get('status_code')}",
        }
    return {**step, "status": "missing", "evidence": "No matching captured response"}


def score_guide(flows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [match_step(step, flows) for step in SAMPLELOGIN_STEPS]
