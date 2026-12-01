"""Local unauthenticated proxy that injects IPRoyal Basic auth for Firefox."""

from __future__ import annotations

import base64
import json
import select
import socket
import socketserver
import threading
from pathlib import Path
from urllib.parse import urlparse

from assistant.reporting import PROJECT_ROOT

LOCAL_HOST = "127.0.0.1"
DEFAULT_UPSTREAM_HOST = "geo.iproyal.com"
DEFAULT_UPSTREAM_PORT = 11200
PROXY_CONFIG = PROJECT_ROOT / "proxy_config.json"
FIREFOX_PROFILE_DIR = PROJECT_ROOT / "artifacts" / "firefox-iproyal-profile"
NO_PROXY_HOSTS = (
    "firefox-settings-attachments.cdn.mozilla.net",
    "firefox-settings-attachments.mozilla-backup.org",
    "firefox.settings.services.mozilla.com",
    "aus5.mozilla.org",
    "archive.mozilla.org",
    "download-installer.cdn.mozilla.net",
    "download.mozilla.org",
    "safebrowsing.googleapis.com",
    "update.googleapis.com",
    "edgedl.me.gvt1.com",
    "dl.google.com",
    "clients2.google.com",
    "clients4.google.com",
    "redirector.gvt1.com",
    "mozilla.cloudflare-dns.com",
    "incoming.telemetry.mozilla.org",
    "push.services.mozilla.com",
    "ciscobinary.openh264.org",
    "content-signature-2.cdn.mozilla.net",
    "ads.mozilla.org",
    "location.services.mozilla.com",
    "merino.services.mozilla.com",
    "services.addons.mozilla.org",
    "mozilla.org",
    "www.mozilla.org",
)
CHROMIUM_BYPASS_EXTRA = (
    "localhost",
    "127.0.0.1",
    "<-loopback>",
    "*.googleapis.com",
    "*.gvt1.com",
    "*.gvt2.com",
    "*.gvt3.com",
    "*.googlezip.net",
    "*.edgeassetservice.net",
    "*.delivery.mp.microsoft.com",
    "*.windowsupdate.com",
    "*.smartscreen.microsoft.com",
    "*.microsoft.com",
    "*.msn.com",
    "*.bing.net",
)
BLOCKED_PROXY_HOST_MARKERS = (
    "webapp-prime",
    "webcast",
    "-webapp.",
    "pull-flv",
    "pull-hls",
    "pull-c1",
    "googlevideo",
    "doubleclick",
    "googlesyndication",
    "google-analytics",
    "googletagmanager",
    "facebook.net",
    "scorecardresearch",
    "hotjar",
    "byteoversea.com",
)
BLOCKED_PROXY_HOST_PREFIXES = (
    "v16-",
    "v19-",
    "v26-",
    "v33-",
    "v45-",
    "v77-",
    "log16-normal",
    "mon16-normal",
    "mcs-va",
    "mcs-sg",
    "applog",
)


def request_target_host(request_header: bytes) -> str:
    first = request_header.split(b"\r\n", 1)[0].decode("latin-1", "replace")
    parts = first.split()
    if len(parts) < 2:
        return ""
    target = parts[1]
    if "://" in target:
        return (urlparse(target).hostname or "").lower()
    host = target.split("/")[0]
    if host.startswith("[") and "]" in host:
        return host[1 : host.index("]")].lower()
    return host.split(":")[0].lower()


def is_required_tiktok_host(host: str) -> bool:
    name = (host or "").split(":")[0].lower().strip(".")
    if not name:
        return False
    if name == "tiktok.com" or name.endswith(".tiktok.com"):
        return True
    if "mssdk" in name or "webmssdk" in name:
        return True
    if "captcha" in name or "verify" in name:
        return True
    if "login" in name and (
        "tiktok" in name or "ttwstatic" in name or "tiktokcdn" in name
    ):
        return True
    return False


def is_blocked_proxy_host(host: str) -> bool:
    """Drop video, ads, and telemetry CDNs so they never reach IPRoyal. Signup JS stays."""
    name = (host or "").split(":")[0].lower().strip(".")
    if not name or is_required_tiktok_host(name):
        return False
    if any(marker in name for marker in BLOCKED_PROXY_HOST_MARKERS):
        return True
    return any(name.startswith(prefix) for prefix in BLOCKED_PROXY_HOST_PREFIXES)


def chromium_proxy_bypass_list() -> str:
    """Google/Microsoft update hosts go direct. TikTok stays on the local proxy."""
    seen: set[str] = set()
    items: list[str] = []
    for host in (*CHROMIUM_BYPASS_EXTRA, *NO_PROXY_HOSTS):
        if host in seen:
            continue
        seen.add(host)
        items.append(host)
    return ";".join(items)


class LocalProxyServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, auth: str, upstream_host: str, upstream_port: int):
        self.auth = auth
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        super().__init__(server_address, ProxyHandler)


class ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self):
        client = self.request
        upstream = None
        try:
            client.settimeout(30)
            request_header, remainder = read_headers(client)
            if is_blocked_proxy_host(request_target_host(request_header)):
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                return
            is_connect = request_header.split(b"\r\n", 1)[0].upper().startswith(b"CONNECT ")
            upstream = socket.create_connection(
                (self.server.upstream_host, self.server.upstream_port),
                timeout=20,
            )
            upstream.settimeout(None)
            client.settimeout(None)
            forwarded = authorized_proxy_request(request_header, self.server.auth)
            if is_connect:
                upstream.sendall(forwarded)
                response, extra = read_headers(upstream)
                client.sendall(response + b"\r\n\r\n")
                if b" 200 " not in response.split(b"\r\n")[0]:
                    return
                relay(client, upstream, extra)
            else:
                upstream.sendall(forwarded)
                relay(client, upstream, remainder)
        except Exception:
            try:
                client.sendall(
                    b"HTTP/1.1 502 Bad Gateway\r\n"
                    b"Connection: close\r\n\r\n"
                )
            except Exception:
                pass
        finally:
            if upstream:
                upstream.close()


class FirefoxLocalProxySession:
    """Local proxy plus the reusable project Firefox profile. No password in user.js."""

    def __init__(self, server: LocalProxyServer, profile: Path, port: int):
        self.server = server
        self.profile = profile
        self.port = port
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        try:
            self.server.shutdown()
        except Exception:
            pass
        try:
            self.server.server_close()
        except Exception:
            pass


def basic_auth_token(username: str, password: str) -> str:
    return base64.b64encode(f"{username}:{password}".encode()).decode()


def authorized_proxy_request(request_header: bytes, auth: str) -> bytes:
    """Rebuild the proxy request and inject Proxy-Authorization. Never log auth."""
    lines = request_header.split(b"\r\n")
    if not lines or not lines[0]:
        raise ValueError("Empty proxy request")
    is_connect = lines[0].upper().startswith(b"CONNECT ")
    skipped = (b"proxy-authorization:", b"proxy-connection:")
    if not is_connect:
        skipped = skipped + (b"connection:",)
    headers = [lines[0]]
    if is_connect:
        headers.append(b"Proxy-Authorization: Basic " + auth.encode())
    for line in lines[1:]:
        lower = line.lower()
        if any(lower.startswith(prefix) for prefix in skipped):
            continue
        headers.append(line)
    if not is_connect:
        headers.append(b"Proxy-Authorization: Basic " + auth.encode())
        headers.append(b"Connection: close")
    return b"\r\n".join(headers) + b"\r\n\r\n"


def read_headers(sock) -> tuple[bytes, bytes]:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("Connection closed")
        data += chunk
        if len(data) > 65536:
            raise ValueError("Headers too large")
    header, remainder = data.split(b"\r\n\r\n", 1)
    return header, remainder


def relay(client, upstream, initial: bytes = b"") -> None:
    if initial:
        upstream.sendall(initial)
    sockets = [client, upstream]
    while True:
        readable, _, _ = select.select(sockets, [], [], 60)
        if not readable:
            break
        for source in readable:
            data = source.recv(65536)
            if not data:
                return
            destination = upstream if source is client else client
            destination.sendall(data)


def upstream_from_config() -> tuple[str, int]:
    try:
        loaded = json.loads(PROXY_CONFIG.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DEFAULT_UPSTREAM_HOST, DEFAULT_UPSTREAM_PORT
    server = str(loaded.get("server", "")).strip()
    if not server:
        return DEFAULT_UPSTREAM_HOST, DEFAULT_UPSTREAM_PORT
    parsed = urlparse(server if "://" in server else f"http://{server}")
    host = parsed.hostname or DEFAULT_UPSTREAM_HOST
    port = parsed.port or DEFAULT_UPSTREAM_PORT
    return host, port


def write_temp_profile(port: int, profile: Path | None = None) -> Path:
    """Write user.js for the reusable project profile. Origin Firefox is not used."""
    folder = profile or FIREFOX_PROFILE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    bypass = ",".join(NO_PROXY_HOSTS)
    preferences = f'''
user_pref("network.proxy.type", 1);
user_pref("network.proxy.http", "{LOCAL_HOST}");
user_pref("network.proxy.http_port", {port});
user_pref("network.proxy.ssl", "{LOCAL_HOST}");
user_pref("network.proxy.ssl_port", {port});
user_pref("network.proxy.share_proxy_settings", true);
user_pref("network.proxy.no_proxies_on", "{bypass}");
user_pref("network.proxy.failover_direct", false);
user_pref("network.trr.mode", 5);
user_pref("app.update.enabled", false);
user_pref("app.update.auto", false);
user_pref("browser.safebrowsing.malware.enabled", false);
user_pref("browser.safebrowsing.phishing.enabled", false);
user_pref("browser.safebrowsing.downloads.enabled", false);
user_pref("media.gmp-manager.enabled", false);
user_pref("media.gmp-gmpopenh264.enabled", false);
user_pref("browser.newtabpage.activity-stream.feeds.topsites", false);
user_pref("browser.newtabpage.activity-stream.feeds.system.topsites", false);
user_pref("browser.newtabpage.activity-stream.discoverystream.enabled", false);
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.startup.homepage", "https://www.tiktok.com/signup/phone-or-email/phone");
user_pref("browser.startup.page", 1);
user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("datareporting.policy.dataSubmissionPolicyAcceptedVersion", 2);
user_pref("datareporting.policy.dataSubmissionPolicyNotifiedTime", "1");
user_pref("browser.preonboarding.enabled", false);
user_pref("browser.uitour.enabled", false);
user_pref("network.prefetch-next", false);
user_pref("network.dns.disablePrefetch", true);
user_pref("network.predictor.enabled", false);
user_pref("media.autoplay.default", 5);
user_pref("media.autoplay.blocking_policy", 2);
'''
    (folder / "user.js").write_text(preferences, encoding="utf-8")
    return folder


def start_local_proxy(
    username: str,
    password: str,
    upstream_host: str | None = None,
    upstream_port: int | None = None,
) -> FirefoxLocalProxySession:
    """Start 127.0.0.1 proxy with IPRoyal auth. Username/password are not written to disk."""
    host, port = upstream_from_config()
    if upstream_host:
        host = upstream_host
    if upstream_port:
        port = int(upstream_port)
    auth = basic_auth_token(username, password)
    server = LocalProxyServer((LOCAL_HOST, 0), auth, host, port)
    local_port = int(server.server_address[1])
    try:
        profile = write_temp_profile(local_port)
        session = FirefoxLocalProxySession(server, profile, local_port)
        session.start()
        return session
    except Exception:
        try:
            server.server_close()
        except Exception:
            pass
        raise
