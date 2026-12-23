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
    """Validate an incoming `X-Request-ID` token against safe log/header syntax or generate a fresh UUID."""
    cleaned = (raw_id or "").strip()
    if cleaned and _REQUEST_ID_RE.fullmatch(cleaned):
        return cleaned
    return uuid.uuid4().hex


def sanitize_header_value(value: str) -> str:
    """Strip CR, LF, and NUL bytes from an HTTP header value to prevent CWE-113 header splitting."""
    return value.replace("\r", "").replace("\n", "").replace("\x00", "")


def sanitize_header_pair(name: str, value: str) -> tuple[str, str] | None:
    """Validate an HTTP header name per RFC 9110 and sanitize its value against CR/LF/NUL injection."""
    clean_name = name.strip()
    if not _HEADER_NAME_RE.fullmatch(clean_name):
        return None
    return clean_name, sanitize_header_value(value)


def parse_connection_hop_headers(headers: Mapping[str, str] | list[tuple[str, str]]) -> frozenset[str]:
    """Return RFC 9110 Section 7.6.1 hop-by-hop header names including tokens listed in `Connection`."""
    hop = set(STATIC_HOP_BY_HOP_HEADERS)
    items = list(headers.items()) if isinstance(headers, Mapping) else list(headers)
    for k, v in items:
        if k.strip().lower() == "connection":
            for tok in v.split(","):
                cleaned = tok.strip().lower()
                if cleaned:
                    hop.add(cleaned)
    return frozenset(hop)


def sanitize_request_target(method: str, target: str) -> tuple[str, str]:
    """Validate an HTTP method token and reject control characters in the request target."""
    clean_method = method.strip().upper()
    if not re.fullmatch(r"[A-Z]+", clean_method):
        raise ValueError("Invalid HTTP method.")
    if not target.startswith("/") or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in target):
        raise ValueError("Invalid control character or relative path in request target.")
    return clean_method, target
