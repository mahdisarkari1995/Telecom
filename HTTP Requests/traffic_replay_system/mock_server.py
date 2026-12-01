"""Local HTTP server so replay can be tested without TikTok."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from traffic_replay_system.config.settings import MOCK_HOST, MOCK_PORT


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.startswith("/session/start"):
            self._send(200, {"token": "abc123", "timestamp": 1})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError:
            data = {}
        if self.path.startswith("/session/continue"):
            if data.get("token") == "abc123":
                self._send(200, {"ok": True, "timestamp": 2})
                return
            self._send(400, {"ok": False, "error": "missing token"})
            return
        self._send(404, {"error": "not found"})


def serve(host: str = MOCK_HOST, port: int = MOCK_PORT) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), MockHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
