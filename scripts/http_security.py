"""Shared RFC 9110 HTTP header, request-ID, and hop-by-hop sanitization helpers."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping

_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

STATIC_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

ALLOWED_PROXY_RESPONSE_HEADERS: dict[str, str] = {
    "accept-ranges": "Accept-Ranges",
    "cache-control": "Cache-Control",
    "content-disposition": "Content-Disposition",
    "content-encoding": "Content-Encoding",
    "content-security-policy": "Content-Security-Policy",
    "content-type": "Content-Type",
    "etag": "ETag",
    "expires": "Expires",
    "last-modified": "Last-Modified",
    "location": "Location",
    "pragma": "Pragma",
    "referrer-policy": "Referrer-Policy",
    "set-cookie": "Set-Cookie",
    "vary": "Vary",
    "www-authenticate": "WWW-Authenticate",
    "x-content-type-options": "X-Content-Type-Options",
    "x-frame-options": "X-Frame-Options",
    "x-request-id": "X-Request-ID",
}


def sanitize_request_id(raw_id: str | None) -> str:
    """Validate an incoming ``X-Request-ID`` token against safe log/header syntax or generate a fresh UUID.

    Args:
        raw_id: Untrusted request ID header value, or ``None`` if absent.

    Returns:
        Validated request ID token, or a newly generated 32-char hex UUID4 string.
    """
    # Accept only bounded alphanumeric/punctuation tokens to prevent log/header injection.
    cleaned = (raw_id or "").strip()
    if cleaned and _REQUEST_ID_RE.fullmatch(cleaned):
        return cleaned
    return uuid.uuid4().hex


def sanitize_header_value(value: str) -> str:
    """Strip CR, LF, and NUL bytes from an HTTP header value to prevent CWE-113 header splitting.

    Args:
        value: Raw HTTP header value string.

    Returns:
        Sanitized header value with CR, LF, and NUL bytes removed.
    """
    return value.replace("\r", "").replace("\n", "").replace("\x00", "")


def sanitize_header_pair(name: str, value: str) -> tuple[str, str] | None:
    """Validate an HTTP header name per RFC 9110 and sanitize its value against CR/LF/NUL injection.

    Args:
        name: Candidate HTTP header field name.
        value: Candidate HTTP header field value.

    Returns:
        Sanitized ``(name, value)`` tuple when ``name`` is a valid RFC 9110 token, else ``None``.
    """
    # Reject invalid RFC 9110 header token names before sanitizing the value.
    clean_name = name.strip()
    if not _HEADER_NAME_RE.fullmatch(clean_name):
        return None
    return clean_name, sanitize_header_value(value)


def parse_connection_hop_headers(headers: Mapping[str, str] | list[tuple[str, str]]) -> frozenset[str]:
    """Return RFC 9110 Section 7.6.1 hop-by-hop header names including tokens listed in ``Connection``.

    Args:
        headers: Incoming HTTP header mapping or list of ``(name, value)`` pairs.

    Returns:
        Frozen set of lowercased hop-by-hop header names that proxies must strip.
    """
    # Start from the RFC 9110 static hop-by-hop set and normalize header pairs for iteration.
    hop = set(STATIC_HOP_BY_HOP_HEADERS)
    items = list(headers.items()) if isinstance(headers, Mapping) else list(headers)
    # Inspect every Connection header case-insensitively to capture connection-specific tokens.
    for k, v in items:
        if k.strip().lower() == "connection":
            # Parse comma-delimited Connection header tokens so dynamic hop-by-hop headers are stripped.
            for tok in v.split(","):
                cleaned = tok.strip().lower()
                if cleaned:
                    hop.add(cleaned)
    # Return immutable frozenset of lowercased hop-by-hop header names for proxy stripping.
    return frozenset(hop)


def sanitize_request_target(method: str, target: str) -> tuple[str, str]:
    """Validate an HTTP method token and reject control characters in the request target.

    Args:
        method: HTTP request method (e.g. ``"GET"`` or ``"POST"``).
        target: Origin-form request target path starting with ``"/"``.

    Returns:
        Tuple of normalized uppercase ``(method, target)``.

    Raises:
        ValueError: If ``method`` is non-alphabetic or ``target`` is not a clean origin-form path.
    """
    # Enforce strict ASCII uppercase alphabetic HTTP method tokens.
    clean_method = method.strip().upper()
    if not re.fullmatch(r"[A-Z]+", clean_method):
        raise ValueError("Invalid HTTP method.")
    # Require origin-form path syntax and block ASCII control/DEL characters against smuggling.
    if not target.startswith("/") or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in target):
        raise ValueError("Invalid control character or relative path in request target.")
    return clean_method, target
