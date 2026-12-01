"""Read IPRoyal country proxies from proxy.txt. Never log passwords."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from assistant.customer import UserDeclined
from assistant.reporting import PROJECT_ROOT

PROXY_FILE = PROJECT_ROOT / "proxy.txt"
COUNTRY_SUFFIX = re.compile(r"_country-([a-z]{2})$", re.IGNORECASE)
ISO_TO_COUNTRY = {
    "et": "Ethiopia",
    "dz": "Algeria",
    "tn": "Tunisia",
    "eg": "Egypt",
}
ROTATION_COUNTRIES = ("Ethiopia", "Algeria")
_LABELS = ("username", "password", "proxy", "server")


@dataclass(frozen=True)
class ProxyEntry:
    country: str
    iso: str
    username: str
    password: str
    host: str | None = None
    port: int | None = None


def load_proxy_entries(path: Path | None = None) -> dict[str, ProxyEntry]:
    """All username/password geos in proxy.txt, keyed by English country name."""
    file = path or PROXY_FILE
    try:
        lines = [line.strip() for line in file.read_text(encoding="utf-8").splitlines()]
    except OSError as exc:
        raise UserDeclined("Proxy credentials could not be read.") from exc
    username = ""
    host: str | None = None
    port: int | None = None
    entries: dict[str, ProxyEntry] = {}
    for label, value in _labeled_pairs(lines):
        if label == "username":
            username = value
            continue
        if label in ("proxy", "server"):
            host, port = _parse_host_port(value)
            continue
        if label != "password" or not username:
            continue
        iso = _iso_from_password(value)
        country = ISO_TO_COUNTRY.get(iso) if iso else None
        if not country:
            continue
        entries[country.lower()] = ProxyEntry(
            country=country,
            iso=iso,
            username=username,
            password=value,
            host=host,
            port=port,
        )
    if not entries:
        raise UserDeclined("No country proxies were found in proxy.txt.")
    return entries


def proxy_entry_for_country(
    country: str | None,
    entries: dict[str, ProxyEntry] | None = None,
) -> ProxyEntry:
    pool = entries if entries is not None else load_proxy_entries()
    if country:
        found = pool.get(country.strip().lower())
        if found is None:
            raise UserDeclined(
                f"No matching proxy for {country} was found in proxy.txt."
            )
        return found
    return next(iter(pool.values()))


def credentials_for_country(
    country: str | None,
    entries: dict[str, ProxyEntry] | None = None,
) -> tuple[str, str]:
    found = proxy_entry_for_country(country, entries)
    return found.username, found.password


def require_proxies_for_queues(
    queues: dict[str, list],
    entries: dict[str, ProxyEntry] | None = None,
) -> None:
    pool = entries if entries is not None else load_proxy_entries()
    for country, customers in queues.items():
        if not customers:
            continue
        if country.strip().lower() not in pool:
            raise UserDeclined(
                f"No matching proxy for {country} was found in proxy.txt."
            )


def read_proxy_txt(path: Path | None = None) -> tuple[str, str]:
    """First username and first password, for fallback dialog paste."""
    pool = load_proxy_entries(path)
    first = next(iter(pool.values()))
    return first.username, first.password


def _iso_from_password(password: str) -> str:
    match = COUNTRY_SUFFIX.search(password or "")
    return match.group(1).lower() if match else ""


def _parse_host_port(value: str) -> tuple[str | None, int | None]:
    raw = (value or "").strip()
    if not raw:
        return None, None
    parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    return parsed.hostname, parsed.port


def _labeled_pairs(lines: list[str]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    index = 0
    while index < len(lines):
        label = lines[index].lower().rstrip(":")
        if label not in _LABELS:
            index += 1
            continue
        index += 1
        while index < len(lines) and not lines[index]:
            index += 1
        if index >= len(lines):
            break
        value = lines[index]
        if value.lower().rstrip(":") in _LABELS:
            continue
        pairs.append((label, value))
        index += 1
    return pairs
