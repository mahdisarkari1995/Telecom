"""Send HTTP through mitmproxy with Python. Does not open a browser."""

from __future__ import annotations

import ssl
import time
from http.client import HTTPConnection, HTTPSConnection
from typing import Any
from urllib.parse import urlparse

from traffic_replay_system.config.settings import MITM_HOST, MITM_PORT

PUBLIC_TIKTOK_URL = "https://www.tiktok.com/"


class _ProxyHTTPS(HTTPSConnection):
    def __init__(self, host: str, port: int | None = None, **kwargs) -> None:
        super().__init__(MITM_HOST, MITM_PORT, context=ssl._create_unverified_context(), **kwargs)
        self._target = f"{host}:{port or 443}"

    def connect(self) -> None:
        HTTPConnection.connect(self)
        self.send(f"CONNECT {self._target} HTTP/1.1\r\nHost: {self._target}\r\n\r\n".encode("ascii"))
        response = self.response_class(self.sock, method=self._method)
        version, code, message = response._read_status()
        while True:
            line = response.fp.readline()
            if line in (b"\r\n", b"\n", b""):
                break
        if code != 200:
            raise OSError(f"mitmproxy CONNECT failed: {code} {message}")
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self._target.split(":")[0])


def get_url(url: str = PUBLIC_TIKTOK_URL, timeout: int = 30) -> dict[str, Any]:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError("Use an https URL.")
    connection = _ProxyHTTPS(parsed.hostname or "", parsed.port)
    connection.timeout = timeout
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    connection.request("GET", path, headers={"Host": parsed.hostname or "", "User-Agent": "traffic-replay-lab/1.0"})
    started = time.monotonic()
    response = connection.getresponse()
    body = response.read(20_000).decode("utf-8", errors="replace")
    elapsed = int((time.monotonic() - started) * 1000)
    connection.close()
    return {
        "url": url,
        "status_code": int(response.status),
        "content_type": response.getheader("content-type") or "",
        "duration_ms": elapsed,
        "body_preview": body[:500],
    }
