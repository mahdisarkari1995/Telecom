"""Carry Set-Cookie values only for an authorized replay session."""

from __future__ import annotations

from http.cookiejar import CookieJar
from urllib.request import Request


class ReplaySession:
    def __init__(self) -> None:
        self.jar = CookieJar()

    def apply_response_headers(self, url: str, headers: dict[str, str]) -> None:
        request = Request(url)
        class _Response:
            def info(self_inner):
                from email.message import EmailMessage

                message = EmailMessage()
                for name, value in headers.items():
                    if name.lower() == "set-cookie":
                        message["Set-Cookie"] = value
                return message

        try:
            self.jar.extract_cookies(_Response(), request)  # type: ignore[arg-type]
        except Exception:
            return

    def cookie_header(self, url: str) -> str:
        request = Request(url)
        self.jar.add_cookie_header(request)
        return request.get_header("Cookie") or ""
