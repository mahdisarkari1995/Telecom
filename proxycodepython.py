
import os
import socket
import socketserver
import subprocess
import tempfile
import shutil
import getpass
import base64
import threading
import select
from pathlib import Path

# =====================================
# IPRoyal Configuration
# =====================================

PROXY_HOST = "geo.iproyal.com"
PROXY_PORT = 11200

LOCAL_HOST = "127.0.0.1"

# =====================================
# Get credentials securely
# =====================================

PROXY_USERNAME = input("IPRoyal Username: ")
PROXY_PASSWORD = getpass.getpass("IPRoyal Password: ")

auth = base64.b64encode(
    f"{PROXY_USERNAME}:{PROXY_PASSWORD}".encode()
).decode()

# =====================================
# Find Firefox
# =====================================

def find_firefox():

    paths = [
        os.path.expandvars(
            r"%ProgramFiles%\Mozilla Firefox\firefox.exe"
        ),
        os.path.expandvars(
            r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe"
        ),
        os.path.expandvars(
            r"%LOCALAPPDATA%\Mozilla Firefox\firefox.exe"
        ),
    ]

    for path in paths:
        if os.path.isfile(path):
            return path

    found = shutil.which("firefox")

    if found:
        return found

    raise FileNotFoundError(
        "Firefox was not found. Check its installation path."
    )


# =====================================
# Socket helpers
# =====================================

def read_headers(sock):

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


def relay(client, upstream, initial=b""):

    if initial:
        upstream.sendall(initial)

    sockets = [client, upstream]

    while True:

        readable, _, _ = select.select(
            sockets, [], [], 60
        )

        if not readable:
            break

        for source in readable:

            data = source.recv(65536)

            if not data:
                return

            destination = (
                upstream if source is client else client
            )

            destination.sendall(data)


# =====================================
# Proxy Handler
# =====================================

class ProxyHandler(socketserver.BaseRequestHandler):

    def handle(self):

        client = self.request
        upstream = None

        try:

            client.settimeout(30)

            request_header, remainder = read_headers(client)

            lines = request_header.split(b"\r\n")

            request_line = lines[0].decode(
                "latin-1"
            )

            is_connect = request_line.startswith("CONNECT ")

            upstream = socket.create_connection(
                (PROXY_HOST, PROXY_PORT),
                timeout=20
            )

            upstream.settimeout(None)
            client.settimeout(None)

            if is_connect:

                # HTTPS tunnel

                headers = [
                    lines[0],
                    b"Proxy-Authorization: Basic " + auth.encode()
                ]

                for line in lines[1:]:

                    if line.lower().startswith(
                        b"proxy-authorization:"
                    ):
                        continue

                    if line.lower().startswith(
                        b"proxy-connection:"
                    ):
                        continue

                    headers.append(line)

                upstream.sendall(
                    b"\r\n".join(headers) + b"\r\n\r\n"
                )

                response, extra = read_headers(upstream)

                client.sendall(response + b"\r\n\r\n")

                if b" 200 " not in response.split(b"\r\n")[0]:
                    return

                relay(client, upstream, extra)

            else:

                # Normal HTTP requests

                headers = [lines[0]]

                for line in lines[1:]:

                    if line.lower().startswith(
                        b"proxy-authorization:"
                    ):
                        continue

                    if line.lower().startswith(
                        b"proxy-connection:"
                    ):
                        continue

                    if line.lower().startswith(
                        b"connection:"
                    ):
                        continue

                    headers.append(line)

                headers.append(
                    b"Proxy-Authorization: Basic " + auth.encode()
                )

                headers.append(b"Connection: close")

                upstream.sendall(
                    b"\r\n".join(headers) + b"\r\n\r\n"
                )

                relay(client, upstream, remainder)

        except Exception as error:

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


# =====================================
# Threaded Local Proxy Server
# =====================================

class LocalProxyServer(socketserver.ThreadingTCPServer):

    allow_reuse_address = True
    daemon_threads = True


# =====================================
# Main
# =====================================

def main():

    firefox = find_firefox()

    # Create a temporary Firefox profile

    profile = tempfile.mkdtemp(
        prefix="IPRoyal_Firefox_"
    )

    server = LocalProxyServer(
        (LOCAL_HOST, 0),
        ProxyHandler
    )

    local_port = server.server_address[1]

    # Configure Firefox proxy settings

    preferences = f'''
user_pref("network.proxy.type", 1);

user_pref("network.proxy.http", "{LOCAL_HOST}");
user_pref("network.proxy.http_port", {local_port});

user_pref("network.proxy.ssl", "{LOCAL_HOST}");
user_pref("network.proxy.ssl_port", {local_port});

user_pref("network.proxy.share_proxy_settings", true);

user_pref("network.proxy.no_proxies_on", "");

user_pref("network.proxy.failover_direct", false);
'''

    Path(profile, "user.js").write_text(
        preferences,
        encoding="utf-8"
    )

    # Start local proxy

    thread = threading.Thread(
        target=server.serve_forever,
        daemon=True
    )

    thread.start()

    print("\nLocal proxy started!")
    print(f"Local address: {LOCAL_HOST}:{local_port}")

    print("\nLaunching Firefox...")

    try:

        process = subprocess.Popen([
            firefox,
            "-no-remote",
            "-profile",
            profile
        ])

        print("\nFirefox is running.")
        print("Close Firefox to end the session.")

        process.wait()

    finally:

        print("\nClosing proxy server...")

        server.shutdown()
        server.server_close()

        # Remove temporary profile

        shutil.rmtree(
            profile,
            ignore_errors=True
        )

        print("Session ended.")
        print("Temporary profile removed.")


if __name__ == "__main__":
    main()
