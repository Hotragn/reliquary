"""Request validation for the crypt server. Pure: no filesystem, no sockets.

This module decides whether a request is allowed, given header values, a raw
body and the run's Session_Token. It never reads the Store and never calls the
Restore_Engine. Failure reasons are fixed strings and never echo body content
or the supplied token.
"""

from __future__ import annotations

import hmac
import json
import secrets
from dataclasses import dataclass
from typing import Any, Mapping

TOKEN_HEADER = "X-Reliquary-Session-Token"
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB, Requirement 12.9
REQUIRED_FIELDS = ("paths",)  # body fields every authenticated POST must carry
SESSION_TOKEN_BYTES = 32
_REDACTED = "[redacted]"


def allowed_hosts(port: int) -> set[str]:
    """The Host header values accepted for a server listening on `port`."""
    return {f"127.0.0.1:{port}", f"localhost:{port}"}


def allowed_origins(port: int) -> set[str]:
    """The Origin header values accepted for a server listening on `port`."""
    return {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}


def host_is_allowed(host_header: str | None, port: int) -> bool:
    """True only when the Host header exactly equals an Allowed_Host."""
    return isinstance(host_header, str) and host_header in allowed_hosts(port)


def origin_is_allowed(origin_header: str | None, port: int) -> bool:
    """True only when the Origin header exactly equals an Allowed_Origin."""
    return isinstance(origin_header, str) and origin_header in allowed_origins(port)


def new_session_token() -> str:
    """A fresh random Session_Token: 32 bytes from `secrets`, hex encoded."""
    return secrets.token_hex(SESSION_TOKEN_BYTES)


def tokens_match(supplied: str | None, real: str | None) -> bool:
    """Constant-time equality of two tokens.

    A missing value (None) never matches. Two str values match if and only if
    they are equal. Comparison is on UTF-8 bytes so non-ASCII input cannot
    raise. `validate_post` separately refuses an empty run token.
    """
    if not isinstance(supplied, str) or not isinstance(real, str):
        return False
    # surrogatepass keeps the encoding injective and stops lone surrogates
    # (possible in str values built from undecodable bytes) from raising.
    return hmac.compare_digest(
        supplied.encode("utf-8", "surrogatepass"),
        real.encode("utf-8", "surrogatepass"),
    )


def redact_for_log(line: str, token: str) -> str:
    """Defensive scrub: replace every occurrence of the token in a log line."""
    if not isinstance(line, str):
        return ""
    if not isinstance(token, str) or not token:
        return line
    return line.replace(token, _REDACTED)


@dataclass(frozen=True)
class PostValidationError:
    """A failed POST check. `reason` is a fixed message, safe to show."""

    status: int  # 400, 403, 413, 415
    reason: str


def _header(headers: Mapping[str, str], name: str) -> str | None:
    """Case-insensitive header lookup that tolerates plain dicts."""
    try:
        value = headers.get(name)
    except Exception:
        value = None
    if value is None:
        wanted = name.lower()
        try:
            for key, item in headers.items():
                if isinstance(key, str) and key.lower() == wanted:
                    value = item
                    break
        except Exception:
            value = None
    return value if isinstance(value, str) else None


def _is_json_content_type(value: str | None) -> bool:
    if value is None:
        return False
    media_type = value.split(";", 1)[0].strip().lower()
    return media_type == "application/json"


def validate_post(
    headers: Mapping[str, str], raw_body: bytes, run_token: str, port: int
) -> PostValidationError | dict[str, Any]:
    """Validate an authenticated POST. Returns the parsed body or the first error.

    Checks run in this order and stop at the first failure:
    Origin (403), Content-Type (415), body size over 1 MiB (413),
    Session_Token (403), JSON parse (400), required fields (400).
    """
    if not origin_is_allowed(_header(headers, "Origin"), port):
        return PostValidationError(403, "origin not allowed")

    if not _is_json_content_type(_header(headers, "Content-Type")):
        return PostValidationError(415, "content type must be application/json")

    if len(raw_body) > MAX_BODY_BYTES:
        return PostValidationError(413, "request body is larger than 1 MiB")

    if not run_token or not tokens_match(_header(headers, TOKEN_HEADER), run_token):
        return PostValidationError(403, "session token missing or incorrect")

    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (ValueError, RecursionError):
        return PostValidationError(400, "request body is not valid JSON")

    if not isinstance(body, dict):
        return PostValidationError(400, "request body must be a JSON object")

    for field in REQUIRED_FIELDS:
        if field not in body:
            return PostValidationError(400, f"missing required field: {field}")

    return body
