"""Edge-verified OIDC JWT claim decoding, MFA enforcement, and demo/dev SSO bridges."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlparse

import requests

_REPO_ROOT = Path(__file__).resolve().parents[2]

from eduoss.core.http_security import sanitize_header_value
from eduoss.core.secrets import get_secret
from eduoss.core.clients import login_openmetadata
from eduoss.core.logging import get_logger, log_event

AUTH_LOGGER = get_logger("eduoss.auth")

DEFAULT_MFA_AMR_VALUES = frozenset({"mfa", "otp", "totp", "hwk", "swk", "webauthn", "fido", "sms", "kba"})
DEFAULT_MFA_ACR_VALUES = frozenset(
    {
        "urn:mace:incommon:iap:silver",
        "urn:mace:incommon:iap:bronze",
        "urn:oasis:names:tc:SAML:2.0:ac:classes:TimeSyncToken",
        "phr",
        "phrh",
        "2",
        "loa2",
        "mfa",
    }
)


def decode_jwt_claims_unverified(token: str) -> dict[str, object]:
    r"""Extract payload claims from an edge-verified Bearer JWT without trusting client-spoofed headers."""
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    b64 = parts[1].replace("-", "+").replace("_", "/")
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        raw = base64.b64decode(b64 + pad)
        parsed = json.loads(raw.decode("utf-8"))
        return dict(parsed) if isinstance(parsed, dict) else {}
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return {}


def verify_mfa_claims(
    headers: object,
    *,
    default_env: str = "demo",
    default_security_profile: str = "demo",
    require_mfa: bool | None = None,
    allowed_acr: set[str] | frozenset[str] | None = None,
    allowed_amr: set[str] | frozenset[str] | None = None,
) -> tuple[bool, str]:
    r"""Enforce explicit `acr`/`amr` MFA claim checks on verified proxy headers/JWTs when MFA is required."""
    env_mode = os.getenv("EDUOSS_ENV", default_env).strip().lower() or "demo"
    sec_prof = os.getenv(
        "EDUOSS_SECURITY_PROFILE",
        "standup" if env_mode == "production" else default_security_profile,
    ).strip().lower()
    if require_mfa is None:
        raw_req = os.getenv("EDUOSS_REQUIRE_MFA", "").strip().lower()
        enforced = raw_req in {"1", "true", "yes"} if raw_req else (env_mode == "production" or sec_prof == "standup")
    else:
        enforced = require_mfa
    if not enforced:
        return True, "mfa_not_required"

    valid_acr = {x.strip().lower() for x in (allowed_acr or DEFAULT_MFA_ACR_VALUES) if x.strip()}
    extra_acr = os.getenv("OAUTH2_PROXY_ACR_VALUES", "").strip()
    if extra_acr:
        valid_acr.update(x.strip().lower() for x in re.split(r"[\s,]+", extra_acr) if x.strip())
    valid_amr = {x.strip().lower() for x in (allowed_amr or DEFAULT_MFA_AMR_VALUES) if x.strip()}

    get_hdr = getattr(headers, "get", None)
    if not callable(get_hdr):
        return False, "missing_headers"

    claims: dict[str, object] = {}
    auth_hdr = str(get_hdr("Authorization", "") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        claims = decode_jwt_claims_unverified(auth_hdr[7:].strip())

    acr_candidates: list[str] = []
    hdr_acr = str(get_hdr("X-Auth-Request-Acr", "") or "").strip()
    if hdr_acr:
        acr_candidates.extend(x.strip().lower() for x in re.split(r"[\s,]+", hdr_acr) if x.strip())
    if isinstance(claims.get("acr"), str):
        acr_candidates.append(str(claims["acr"]).strip().lower())

    amr_candidates: list[str] = []
    hdr_amr = str(get_hdr("X-Auth-Request-Amr", "") or "").strip()
    if hdr_amr:
        amr_candidates.extend(x.strip().lower() for x in re.split(r"[\s,]+", hdr_amr) if x.strip())
    raw_amr = claims.get("amr")
    if isinstance(raw_amr, list):
        amr_candidates.extend(str(x).strip().lower() for x in raw_amr if str(x).strip())
    elif isinstance(raw_amr, str):
        amr_candidates.extend(x.strip().lower() for x in re.split(r"[\s,]+", raw_amr) if x.strip())

    if any(c in valid_acr for c in acr_candidates) or any(m in valid_amr for m in amr_candidates):
        return True, "mfa_verified"
    log_event(
        AUTH_LOGGER,
        logging.WARNING,
        "MFA claim verification rejected session",
        acr_count=len(acr_candidates),
        amr_count=len(amr_candidates),
    )
    return False, "Missing required MFA acr/amr claim in OIDC session."


class _SsoRequestHandler(Protocol):
    path: str

    def _is_standup_mode(self) -> bool: ...

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None: ...

    def send_response(self, code: int, message: str | None = None) -> None: ...

    def send_header(self, keyword: str, value: str) -> None: ...

    def end_headers(self) -> None: ...


@dataclass(frozen=True)
class SsoBridgeContext:
    """Explicit runtime configuration for demo/dev SSO bridge routes."""

    eduoss_env: str
    frappe_url: str
    openmetadata_url: str
    minio_console_url: str


def _allow_demo_bridge(handler: _SsoRequestHandler, ctx: SsoBridgeContext) -> bool:
    """Fail closed in sandbox, standup, or production; demo password bridges are demo only."""
    active_env = os.getenv("EDUOSS_ENV", ctx.eduoss_env).strip().lower() or "demo"
    if handler._is_standup_mode() or active_env != "demo":
        handler._send_bytes(
            b'{"error":"Demo SSO password bridge is disabled in standup/production; use native OIDC login."}',
            "application/json",
            HTTPStatus.NOT_FOUND,
        )
        return False
    return True


def _sanitize_relative_redirect(raw_rd: str, *, allow_pattern: str, default: str) -> str:
    """Validate a relative redirect query target against `allow_pattern` (blocks open redirects)."""
    cleaned = raw_rd.replace("\r", "").replace("\n", "")
    match = re.fullmatch(allow_pattern, cleaned)
    if match and not cleaned.startswith("//"):
        return match.group(0).replace(" ", "%20")
    return default


MINIO_LIGHT_THEME_DEFAULT: tuple[str, str] = ("dark-mode", "off")

PLATFORM_LIGHT_THEME_STORAGE_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("dagster-theme", '"Light"'),
    ("_mlflow_dark_mode_toggle_enabled", "false"),
    ("databricks-dark-mode-pref", "light"),
    MINIO_LIGHT_THEME_DEFAULT,
)


def render_local_storage_js(
    *,
    set_items: Sequence[tuple[str, str]] = (),
    default_items: Sequence[tuple[str, str]] = (),
) -> str:
    """Render safe `window.localStorage` assignments (unconditional or default-if-unset)."""
    lines: list[str] = []
    for key, val in set_items:
        lines.append(f"window.localStorage.setItem({json.dumps(key)}, {json.dumps(val)});")
    for key, val in default_items:
        k_js = json.dumps(key)
        lines.append(
            f"if (window.localStorage.getItem({k_js}) === null) {{"
            f" window.localStorage.setItem({k_js}, {json.dumps(val)}); }}"
        )
    return "\n    ".join(lines)


def _send_cookie_redirect(handler: _SsoRequestHandler, set_cookies: list[str], location: str) -> None:
    """Send an HTTP 302 redirect carrying sanitized `Set-Cookie` headers."""
    handler.send_response(HTTPStatus.FOUND)
    for sc in set_cookies:
        handler.send_header("Set-Cookie", sanitize_header_value(sc))
    handler.send_header("Location", sanitize_header_value(location))
    handler.end_headers()


def _send_localstorage_bridge(
    handler: _SsoRequestHandler,
    *,
    location: str,
    set_items: Sequence[tuple[str, str]] = (),
    default_items: Sequence[tuple[str, str]] = (),
    set_cookies: Sequence[str] = (),
) -> None:
    """Send a no-store HTML bridge that hydrates `localStorage`, attaches cookies, and redirects."""
    storage_js = render_local_storage_js(set_items=set_items, default_items=default_items)
    bridge_html = (
        "<!doctype html><html><head><meta charset='utf-8'></head><body>"
        f"<script>try{{{storage_js}}}catch(_e){{}}"
        f"window.location.replace({json.dumps(location)});</script>"
        "</body></html>"
    )
    extra_headers: dict[str, str] = {"Cache-Control": "no-store"}
    if set_cookies:
        extra_headers["Set-Cookie"] = sanitize_header_value(set_cookies[0])
    handler._send_bytes(
        bridge_html.encode("utf-8"),
        "text/html; charset=utf-8",
        extra_headers=extra_headers,
    )


def _bridge_frappe(handler: _SsoRequestHandler, ctx: SsoBridgeContext, role: str) -> None:
    """Authenticate verified portal role to Frappe Helpdesk/Desk and redirect with session cookies."""
    if not _allow_demo_bridge(handler, ctx):
        return
    qs = parse_qs(urlparse(handler.path).query)
    raw_rd = (qs.get("rd") or ["/helpdesk"])[0]
    target_rd = _sanitize_relative_redirect(
        raw_rd,
        allow_pattern=r"/(?:help|helpdesk|app|kanban|hub)(?:/[A-Za-z0-9._~/% -]*)?",
        default="/helpdesk",
    )
    admin_pw = get_secret("FRAPPE_PASSWORD", "admin")
    candidate_creds: dict[str, tuple[tuple[str, str], ...]] = {
        "admin": (("admin@eduoss.local", admin_pw), ("Administrator", admin_pw)),
        "ir_analyst_user": (("ir_analyst@eduoss.local", get_secret("FRAPPE_DEMO_PASSWORD", "analyst")),),
        "provost_user": (("provost_user@eduoss.local", get_secret("FRAPPE_PROVOST_PASSWORD", "provost")),),
        "dean_eng_user": (("dean_eng_user@eduoss.local", get_secret("FRAPPE_DEAN_PASSWORD", "deaneng")),),
    }
    creds_chain = candidate_creds.get(role, candidate_creds["provost_user"])
    set_cookies: list[str] = []
    for usr, pwd in creds_chain:
        try:
            fr_sess = requests.Session()
            fr_res = fr_sess.post(
                f"{ctx.frappe_url}/api/method/login",
                data={"usr": usr, "pwd": pwd},
                timeout=10,
            )
            if fr_res.ok and fr_sess.cookies:
                for c in fr_sess.cookies:
                    set_cookies.append(f"{c.name}={c.value}; Path=/; SameSite=Lax")
                break
        except requests.RequestException:
            continue
    safe_location = "/login" if not set_cookies else target_rd
    _send_cookie_redirect(handler, set_cookies, safe_location)


def _bridge_openmetadata(handler: _SsoRequestHandler, ctx: SsoBridgeContext, role: str) -> None:
    """Authenticate verified portal admin to OpenMetadata and hydrate `om-session` localStorage."""
    if not _allow_demo_bridge(handler, ctx):
        return
    has_gov_access = role == "admin"
    if not has_gov_access:
        try:
            from eduoss.authz.store import lookup_role_definition

            rdef = lookup_role_definition(role)
            has_gov_access = rdef is not None and rdef.permissions.consoles.governance != "none"
        except (OSError, ValueError, RuntimeError):
            has_gov_access = False
    if not has_gov_access:
        handler.send_response(HTTPStatus.FORBIDDEN)
        handler.end_headers()
        return
    if role != "admin":
        _send_cookie_redirect(handler, [], "/signin")
        return
    om_pw = get_secret("OM_ADMIN_PASSWORD", "") or get_secret("OPENMETADATA_ADMIN_PASSWORD", "admin")
    try:
        tokens = login_openmetadata(ctx.openmetadata_url, om_pw, timeout=10)
        if not tokens:
            _send_cookie_redirect(handler, [], "/signin")
            return
        state_json = json.dumps(
            {
                "state": {
                    "oidcIdToken": str(tokens.get("accessToken", "")),
                    "refreshTokenKey": str(tokens.get("refreshToken", "")),
                },
                "version": 0,
            }
        )
        _send_localstorage_bridge(
            handler,
            location="/my-data",
            set_items=(("om-session", state_json),),
        )
    except requests.RequestException:
        _send_cookie_redirect(handler, [], "/signin")


def _bridge_minio(handler: _SsoRequestHandler, ctx: SsoBridgeContext, role: str) -> None:
    """Authenticate verified portal admin to MinIO Console, default Light mode, and redirect."""
    if not _allow_demo_bridge(handler, ctx):
        return
    if role != "admin":
        handler._send_bytes(
            b'{"error":"MinIO Console access requires Admin role."}',
            "application/json",
            HTTPStatus.FORBIDDEN,
        )
        return
    qs = parse_qs(urlparse(handler.path).query)
    raw_rd = (qs.get("rd") or ["/minio/"])[0]
    target_rd = _sanitize_relative_redirect(
        raw_rd,
        allow_pattern=r"/minio(?:/[A-Za-z0-9._~/% -]*)?",
        default="/minio/",
    )
    access_key = (
        get_secret("MINIO_CONSOLE_ACCESS_KEY", "")
        or get_secret("MINIO_ACCESS_KEY", "minioadmin")
    )
    secret_key = (
        get_secret("MINIO_CONSOLE_SECRET_KEY", "")
        or get_secret("MINIO_SECRET_KEY", "change_me_local_minio")
    )
    set_cookies: list[str] = []
    try:
        m_sess = requests.Session()
        m_res = m_sess.post(
            f"{ctx.minio_console_url}/api/v1/login",
            json={"accessKey": access_key, "secretKey": secret_key},
            timeout=10,
        )
        if m_res.ok and m_sess.cookies:
            for c in m_sess.cookies:
                set_cookies.append(f"{c.name}={c.value}; Path=/; HttpOnly; SameSite=Lax")
    except requests.RequestException:
        pass
    _send_localstorage_bridge(
        handler,
        location=target_rd,
        default_items=(MINIO_LIGHT_THEME_DEFAULT,),
        set_cookies=set_cookies,
    )


def handle_sso_bridge(
    handler: _SsoRequestHandler,
    ctx: SsoBridgeContext,
    clean_path: str,
    role: str,
) -> bool:
    """Dispatch `/sso/{frappe,openmetadata,minio}` demo SSO bridges; return `True` if handled."""
    if clean_path in {"/sso/frappe", "/sso/frappe/"}:
        _bridge_frappe(handler, ctx, role)
        return True
    if clean_path in {"/sso/openmetadata", "/sso/openmetadata/"}:
        _bridge_openmetadata(handler, ctx, role)
        return True
    if clean_path in {"/sso/minio", "/sso/minio/"}:
        _bridge_minio(handler, ctx, role)
        return True
    return False
