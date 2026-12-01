"""Start and stop mitmdump without opening a browser."""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

from traffic_replay_system.config.settings import MITM_HOST, MITM_PORT

ADDON = Path(__file__).resolve().parent / "mitm_addon.py"


def port_open(host: str = MITM_HOST, port: int = MITM_PORT) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.3)
        try:
            sock.connect((host, port))
            return True
        except OSError:
            return False


def _mitmdump_exe() -> str:
    candidate = Path(sys.executable).resolve().parent / "Scripts" / "mitmdump.exe"
    if candidate.is_file():
        return str(candidate)
    return "mitmdump"


def start_mitmdump() -> subprocess.Popen:
    log_path = ADDON.parent.parent / "data" / "mitmdump.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("w", encoding="utf-8")
    command = [
        _mitmdump_exe(),
        "-s",
        str(ADDON),
        "--listen-host",
        MITM_HOST,
        "--listen-port",
        str(MITM_PORT),
        "--set",
        "ssl_insecure=true",
        "--quiet",
    ]
    process = subprocess.Popen(command, stdout=log_handle, stderr=subprocess.STDOUT)
    process._log_handle = log_handle  # type: ignore[attr-defined]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if port_open():
            return process
        if process.poll() is not None:
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError("mitmdump exited before it started listening. " + log_text[-2000:])
        time.sleep(0.2)
    process.terminate()
    raise RuntimeError("mitmdump did not open the proxy port.")


def stop_mitmdump(process: subprocess.Popen) -> None:
    handle = getattr(process, "_log_handle", None)
    process.terminate()
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
    if handle is not None:
        handle.close()
