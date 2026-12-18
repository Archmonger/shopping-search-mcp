"""Google cookie loading for the shopping scraper.

Google serves the full Shopping results page only to requests carrying
plausible Google cookies (plus a decent IP reputation). Cookies can be
supplied in this order of precedence:

1. ``--cookies "NID=...; AEC=..."`` CLI flag (raw Cookie-header value or a
   JSON object ``{"NID": "...", ...}``)
2. ``--cookies-file /path/to/file`` (same two formats)
3. ``GOOGLE_COOKIES`` environment variable
4. ``GOOGLE_COOKIES_FILE`` environment variable

Without cookies the server attempts an anonymous bootstrap (warm the
homepage, then search, retry once if needed). That works on residential
IPs but usually fails from datacenter IPs, in which case a clear,
actionable error is raised.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

__all__ = [
    "CookieError",
    "parse_cookie_input",
    "configure",
    "current_header",
]


class CookieError(RuntimeError):
    """Raised when cookie input is present but unusable."""


def parse_cookie_input(raw: str) -> dict[str, str]:
    """Parse cookie input into a name/value dict.

    Accepts three shapes:

    * a raw Cookie-header value: ``"NID=abc; AEC=def"``
    * a Cookie-header line: ``"Cookie: NID=abc; AEC=def"``
    * a JSON object: ``'{"NID": "abc", "AEC": "def"}'``
    """
    text = raw.strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CookieError(f"cookie input looks like JSON but failed to parse: {exc}") from exc
        if not isinstance(data, dict):
            raise CookieError("cookie JSON input must be an object of name/value pairs")
        return {str(k): str(v) for k, v in data.items()}
    if text.lower().startswith("cookie:"):
        text = text[len("Cookie:") :]
    parsed: dict[str, str] = {}
    for part in text.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, _, value = part.partition("=")
        name = name.strip()
        if name:
            parsed[name] = value.strip()
    return parsed


_configured_header: str | None = None
_configured = False


def _resolve_raw(cookies: str | None, cookies_file: str | None) -> str | None:
    """Pick the first available cookie source: arg > env > file arg > env file."""
    if cookies:
        return cookies
    env = os.environ.get("GOOGLE_COOKIES")
    if env:
        return env
    file_path = cookies_file or os.environ.get("GOOGLE_COOKIES_FILE")
    if file_path:
        path = Path(file_path).expanduser()
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise CookieError(f"could not read cookie file {path}: {exc}") from exc
    return None


def configure(cookies: str | None = None, cookies_file: str | None = None) -> None:
    """Resolve cookie configuration once at startup (called from main())."""
    global _configured_header, _configured
    raw = _resolve_raw(cookies, cookies_file)
    if raw is None:
        _configured_header = None
    else:
        parsed = parse_cookie_input(raw)
        if not parsed:
            raise CookieError(
                "cookie input was provided but contained no name=value pairs; "
                "pass a raw Cookie-header value ('NID=...; AEC=...') or a JSON object"
            )
        _configured_header = "; ".join(f"{k}={v}" for k, v in parsed.items())
    _configured = True


def current_header() -> str | None:
    """Return the configured Cookie-header string, or None for anonymous access."""
    if not _configured:
        configure()
    return _configured_header