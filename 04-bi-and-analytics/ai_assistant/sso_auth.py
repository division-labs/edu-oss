"""Edge-verified OIDC JWT claim decoding, MFA enforcement, and demo/dev SSO bridges."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlparse

import requests

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(_REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from http_security import sanitize_header_value
from runtime_secrets import get_secret
from service_clients import login_openmetadata
from structured_log import get_logger, log_event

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
    """Decode the Base64URL payload of an edge-verified Bearer JWT.

    Note:
        Signature verification is assumed to have happened at the trusted
        ingress edge (Caddy + ``oauth2-proxy``). Client-spoofed headers are
        stripped by Caddy before forwarding.

    Args:
        token: Raw JWT string (``header.payload.signature``).

    Returns:
        Decoded JWT claims dict, or ``{}`` on malformed/non-JSON payloads.
    """
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    # JWTs use unpadded URL-safe base64; restore '=' padding to multiples of 4.
    b64 = parts[1].replace("-", "+").replace("_", "/")
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        # Base64-decode claims payload and ensure top-level JSON value is a dict.
        raw = base64.b64decode(b64 + pad)
        parsed = json.loads(raw.decode("utf-8"))
        return dict(parsed) if isinstance(parsed, dict) else {}
    # Fail closed to `{}` on invalid Base64 padding, UTF-8 errors, or bad JSON.
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return {}


def verify_mfa_claims(
    headers: object,
    *,
    default_env: str = "dev",
    default_security_profile: str = "demo",
    require_mfa: bool | None = None,
    allowed_acr: set[str] | frozenset[str] | None = None,
    allowed_amr: set[str] | frozenset[str] | None = None,
) -> tuple[bool, str]:
    """Enforce explicit ``acr``/``amr`` MFA claims on edge-verified sessions.

    INVARIANT: Passing ``--acr-values`` to ``oauth2-proxy`` alone only *requests*
    MFA from the IdP; it does not reject non-MFA tokens if an IdP downgrades.
    In ``standup`` or ``production`` modes, this check fails closed unless an
    accepted MFA ``acr`` or ``amr`` claim is present in proxy headers or JWT.

    Args:
        headers: HTTP header mapping (supports ``.get(name, default)``).
        default_env: Fallback ``EDUOSS_ENV`` when env var is unset.
        default_security_profile: Fallback ``EDUOSS_SECURITY_PROFILE``.
        require_mfa: Optional boolean override for tests.
        allowed_acr: Optional override set of accepted OIDC ``acr`` values.
        allowed_amr: Optional override set of accepted OIDC ``amr`` methods.

    Returns:
        Tuple ``(is_allowed, reason_string)``.
    """
    # Resolve active runtime environment and security profile (`demo` vs `standup`).
    env_mode = os.getenv("EDUOSS_ENV", default_env).strip().lower() or "dev"
    sec_prof = os.getenv(
        "EDUOSS_SECURITY_PROFILE",
        # Production environment implicitly promotes default security profile to `standup`.
        "standup" if env_mode == "production" else default_security_profile,
    ).strip().lower()
    # Enforce MFA automatically in `production`/`standup` unless overridden via env/arg.
    if require_mfa is None:
        raw_req = os.getenv("EDUOSS_REQUIRE_MFA", "").strip().lower()
        # Explicit `EDUOSS_REQUIRE_MFA` overrides the environment/profile default.
        enforced = raw_req in {"1", "true", "yes"} if raw_req else (env_mode == "production" or sec_prof == "standup")
    else:
        enforced = require_mfa
    # Short-circuit in non-MFA demo/dev profiles once enforcement flag resolves False.
    if not enforced:
        return True, "mfa_not_required"

    # Build lowercase allowlists of accepted OIDC `acr` context classes & `amr` methods.
    valid_acr = {x.strip().lower() for x in (allowed_acr or DEFAULT_MFA_ACR_VALUES) if x.strip()}
    extra_acr = os.getenv("OAUTH2_PROXY_ACR_VALUES", "").strip()
    # Merge any campus-specific `OAUTH2_PROXY_ACR_VALUES` configured in `.env`.
    if extra_acr:
        valid_acr.update(x.strip().lower() for x in re.split(r"[\s,]+", extra_acr) if x.strip())
    valid_amr = {x.strip().lower() for x in (allowed_amr or DEFAULT_MFA_AMR_VALUES) if x.strip()}

    # Fail closed if caller did not pass a mapping-like HTTP header object.
    get_hdr = getattr(headers, "get", None)
    if not callable(get_hdr):
        return False, "missing_headers"

    # Decode Bearer JWT payload when present to inspect `acr`/`amr` claims directly.
    claims: dict[str, object] = {}
    auth_hdr = str(get_hdr("Authorization", "") or "").strip()
    if auth_hdr.lower().startswith("bearer "):
        claims = decode_jwt_claims_unverified(auth_hdr[7:].strip())

    # Collect `acr` candidates from oauth2-proxy header and decoded JWT `acr` claim.
    acr_candidates: list[str] = []
    hdr_acr = str(get_hdr("X-Auth-Request-Acr", "") or "").strip()
    if hdr_acr:
        acr_candidates.extend(x.strip().lower() for x in re.split(r"[\s,]+", hdr_acr) if x.strip())
    # Also include `acr` string claim from Bearer JWT if present.
    if isinstance(claims.get("acr"), str):
        acr_candidates.append(str(claims["acr"]).strip().lower())

    # Collect `amr` candidates from oauth2-proxy header and JWT `amr` list/string.
    amr_candidates: list[str] = []
    hdr_amr = str(get_hdr("X-Auth-Request-Amr", "") or "").strip()
    if hdr_amr:
        amr_candidates.extend(x.strip().lower() for x in re.split(r"[\s,]+", hdr_amr) if x.strip())
    # Inspect JWT `amr` claim (may be a JSON array or whitespace/comma-delimited string).
    raw_amr = claims.get("amr")
    # OIDC `amr` is typically a JSON list of strings (`["pwd", "otp"]`), or space-delimited.
    if isinstance(raw_amr, list):
        amr_candidates.extend(str(x).strip().lower() for x in raw_amr if str(x).strip())
    elif isinstance(raw_amr, str):
        amr_candidates.extend(x.strip().lower() for x in re.split(r"[\s,]+", raw_amr) if x.strip())

    # Grant access only when at least one `acr` or `amr` token matches the MFA policy.
    if any(c in valid_acr for c in acr_candidates) or any(m in valid_amr for m in amr_candidates):
        return True, "mfa_verified"
    # Log structured MFA rejection without exposing raw claim tokens in audit logs.
    log_event(
        AUTH_LOGGER,
        logging.WARNING,
        "MFA claim verification rejected session",
        # Record only claim cardinalities for troubleshooting IdP claim mapping.
        acr_count=len(acr_candidates),
        amr_count=len(amr_candidates),
    )
    return False, "Missing required MFA acr/amr claim in OIDC session."


class _SsoRequestHandler(Protocol):
    """Minimal HTTP request-handler protocol required by unified demo SSO bridge handlers."""

    path: str

    def _is_standup_mode(self) -> bool:
        """Return whether the runtime is enforcing standup/production security posture.

        Returns:
            ``True`` when standup/production controls are active.
        """
        ...

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """Write an HTTP response with status, content type, and optional extra headers.

        Args:
            body: Encoded response payload bytes.
            content_type: MIME content-type header value.
            status: HTTP status code (defaults to 200 OK).
            extra_headers: Optional extra HTTP response headers.
        """
        ...

    def send_response(self, code: int, message: str | None = None) -> None:
        """Send an HTTP status line to the client.

        Args:
            code: Numeric HTTP status code.
            message: Optional reason phrase.
        """
        ...

    def send_header(self, keyword: str, value: str) -> None:
        """Write a single HTTP response header.

        Args:
            keyword: Header field name.
            value: Header field value.
        """
        ...

    def end_headers(self) -> None:
        """Finalize response header block."""
        ...


@dataclass(frozen=True)
class SsoBridgeContext:
    """Explicit runtime configuration for demo/dev SSO bridge routes."""

    eduoss_env: str
    frappe_url: str
    openmetadata_url: str
    minio_console_url: str


def _allow_demo_bridge(handler: _SsoRequestHandler, ctx: SsoBridgeContext) -> bool:
    """Fail closed in standup or production; demo password bridges are dev/demo only.

    Args:
        handler: Active HTTP request handler.
        ctx: Runtime SSO bridge configuration.

    Returns:
        ``True`` when demo/dev SSO bridges are permitted, otherwise ``False`` (HTTP 404 sent).
    """
    # Resolve active environment and reject password bridges in standup/production profiles.
    active_env = os.getenv("EDUOSS_ENV", ctx.eduoss_env).strip().lower() or "dev"
    if handler._is_standup_mode() or active_env not in {"demo", "dev"}:
        # Return HTTP 404 JSON instructing operators to use native OIDC login.
        handler._send_bytes(
            b'{"error":"Demo SSO password bridge is disabled in standup/production; use native OIDC login."}',
            # Respond with JSON 404 so demo bridges remain unreachable in production.
            "application/json",
            HTTPStatus.NOT_FOUND,
        )
        return False
    return True


def _sanitize_relative_redirect(raw_rd: str, *, allow_pattern: str, default: str) -> str:
    """Validate a relative redirect query target against ``allow_pattern`` (blocks open redirects).

    Args:
        raw_rd: Untrusted ``?rd=`` redirect query string value.
        allow_pattern: Full-match regular expression for permitted local paths.
        default: Safe fallback path returned when validation fails.

    Returns:
        Sanitized relative path with spaces percent-encoded.
    """
    # Strip CR/LF control characters to prevent HTTP header injection.
    cleaned = raw_rd.replace("\r", "").replace("\n", "")
    match = re.fullmatch(allow_pattern, cleaned)
    # Reject protocol-relative `//host` URLs even if matched by character class.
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
    """Render safe ``window.localStorage`` assignments (unconditional or default-if-unset).

    Args:
        set_items: Key/value pairs written unconditionally into ``localStorage``.
        default_items: Key/value pairs written only when currently absent (``null``).

    Returns:
        Newline-joined JavaScript assignment statements safe for inline ``<script>`` blocks.
    """
    # Accumulate JSON-escaped localStorage assignment statements.
    lines: list[str] = []
    for key, val in set_items:
        lines.append(f"window.localStorage.setItem({json.dumps(key)}, {json.dumps(val)});")
    # Emit guarded defaults so explicit user theme toggles remain respected.
    for key, val in default_items:
        k_js = json.dumps(key)
        # Only set default theme value when the browser key is currently absent (`null`).
        lines.append(
            f"if (window.localStorage.getItem({k_js}) === null) {{"
            f" window.localStorage.setItem({k_js}, {json.dumps(val)}); }}"
        )
    # Join statements with consistent indentation for both Portal and SSO bridge HTML.
    return "\n    ".join(lines)


def _send_cookie_redirect(handler: _SsoRequestHandler, set_cookies: list[str], location: str) -> None:
    """Send an HTTP 302 redirect carrying sanitized ``Set-Cookie`` headers.

    Args:
        handler: Active HTTP request handler.
        set_cookies: List of formatted ``Set-Cookie`` header strings.
        location: Validated target ``Location`` path.
    """
    # Emit HTTP 302 status line and sanitize every forwarded session cookie header.
    handler.send_response(HTTPStatus.FOUND)
    for sc in set_cookies:
        handler.send_header("Set-Cookie", sanitize_header_value(sc))
    # Emit sanitized target `Location` header and close header block.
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
    """Send a no-store HTML bridge that hydrates ``localStorage``, attaches cookies, and redirects.

    Args:
        handler: Active HTTP request handler.
        location: Validated target relative URL for ``window.location.replace``.
        set_items: Unconditional ``localStorage`` entries to write before redirect.
        default_items: Default-if-unset ``localStorage`` entries to seed before redirect.
        set_cookies: Optional sanitized ``Set-Cookie`` headers to attach to the bridge response.
    """
    # Render inline JS localStorage writes followed by immediate client-side navigation.
    storage_js = render_local_storage_js(set_items=set_items, default_items=default_items)
    bridge_html = (
        "<!doctype html><html><head><meta charset='utf-8'></head><body>"
        f"<script>try{{{storage_js}}}catch(_e){{}}"
        f"window.location.replace({json.dumps(location)});</script>"
        "</body></html>"
    )
    # Prevent proxy/browser caching of bridge credentials and attach any backend cookie.
    extra_headers: dict[str, str] = {"Cache-Control": "no-store"}
    if set_cookies:
        extra_headers["Set-Cookie"] = sanitize_header_value(set_cookies[0])
    # Emit the HTML bridge document with no-store and optional Set-Cookie headers.
    handler._send_bytes(
        bridge_html.encode("utf-8"),
        "text/html; charset=utf-8",
        extra_headers=extra_headers,
    )


def _bridge_frappe(handler: _SsoRequestHandler, ctx: SsoBridgeContext, role: str) -> None:
    """Authenticate verified portal role to Frappe Helpdesk/Desk and redirect with session cookies.

    Args:
        handler: Active HTTP request handler.
        ctx: Runtime SSO bridge configuration.
        role: Verified caller RBAC role from edge OIDC headers.
    """
    # Enforce dev/demo-only bridge guard before reading credentials or calling Frappe.
    if not _allow_demo_bridge(handler, ctx):
        return
    # Parse and allowlist-validate requested post-login redirect target (`?rd=`).
    qs = parse_qs(urlparse(handler.path).query)
    raw_rd = (qs.get("rd") or ["/helpdesk"])[0]
    # Permit only local Helpdesk, Desk, Kanban, and EduOSS Hub paths.
    target_rd = _sanitize_relative_redirect(
        raw_rd,
        allow_pattern=r"/(?:helpdesk|app|kanban|eduoss-hub)(?:/[A-Za-z0-9._~/% -]*)?",
        default="/helpdesk",
    )
    # Resolve persona credentials with `Administrator` fallback for `admin` before seeding completes.
    admin_pw = get_secret("FRAPPE_PASSWORD", "admin")
    candidate_creds: dict[str, tuple[tuple[str, str], ...]] = {
        "admin": (("admin@eduoss.local", admin_pw), ("Administrator", admin_pw)),
        "ir_analyst_user": (("ir_analyst@eduoss.local", get_secret("FRAPPE_DEMO_PASSWORD", "analyst")),),
        # Map Provost and Engineering Dean roles to their requester-only Frappe accounts.
        "provost_user": (("provost_user@eduoss.local", get_secret("FRAPPE_PROVOST_PASSWORD", "provost")),),
        "dean_eng_user": (("dean_eng_user@eduoss.local", get_secret("FRAPPE_DEAN_PASSWORD", "deaneng")),),
    }
    creds_chain = candidate_creds.get(role, candidate_creds["provost_user"])
    set_cookies: list[str] = []
    # Attempt each candidate credential pair in order until Frappe issues session cookies.
    for usr, pwd in creds_chain:
        try:
            fr_sess = requests.Session()
            fr_res = fr_sess.post(
                # Authenticate against Frappe's standard session login endpoint.
                f"{ctx.frappe_url}/api/method/login",
                data={"usr": usr, "pwd": pwd},
                timeout=10,
            )
            # Forward all issued session cookies at `Path=/` on first successful login.
            if fr_res.ok and fr_sess.cookies:
                for c in fr_sess.cookies:
                    set_cookies.append(f"{c.name}={c.value}; Path=/; SameSite=Lax")
                break
        # Try next credential pair cleanly on transient Frappe network errors.
        except requests.RequestException:
            continue
    # Fall back to Frappe's native `/login` page only if no backend session cookie was issued.
    safe_location = "/login" if not set_cookies else target_rd
    _send_cookie_redirect(handler, set_cookies, safe_location)


def _bridge_openmetadata(handler: _SsoRequestHandler, ctx: SsoBridgeContext, role: str) -> None:
    """Authenticate verified portal admin to OpenMetadata and hydrate ``om-session`` localStorage.

    Args:
        handler: Active HTTP request handler.
        ctx: Runtime SSO bridge configuration.
        role: Verified caller RBAC role from edge OIDC headers.
    """
    # Enforce dev/demo-only bridge guard and governance RBAC (Dean excluded).
    if not _allow_demo_bridge(handler, ctx):
        return
    # Reject Engineering Dean and unauthorized callers with HTTP 403.
    if role not in {"admin", "ir_analyst_user", "provost_user"}:
        handler.send_response(HTTPStatus.FORBIDDEN)
        handler.end_headers()
        return
    # Send non-admin governance personas directly to OpenMetadata's sign-in view.
    if role != "admin":
        _send_cookie_redirect(handler, [], "/signin")
        return
    # Resolve OpenMetadata admin password and authenticate via shared service client helper.
    om_pw = get_secret("OM_ADMIN_PASSWORD", "") or get_secret("OPENMETADATA_ADMIN_PASSWORD", "admin")
    try:
        tokens = login_openmetadata(ctx.openmetadata_url, om_pw, timeout=10)
        # Fall back to OpenMetadata's sign-in view if no admin email matched.
        if not tokens:
            _send_cookie_redirect(handler, [], "/signin")
            return
        # Serialize JWT + refresh token into OpenMetadata's `om-session` localStorage schema.
        state_json = json.dumps(
            {
                "state": {
                    "oidcIdToken": str(tokens.get("accessToken", "")),
                    "refreshTokenKey": str(tokens.get("refreshToken", "")),
                },
                # Match OpenMetadata 1.5.x persisted session store version.
                "version": 0,
            }
        )
        # Emit HTML bridge that populates `om-session` and navigates straight to `/my-data`.
        _send_localstorage_bridge(
            handler,
            location="/my-data",
            # Write OpenMetadata Zustand session payload unconditionally for admin SSO.
            set_items=(("om-session", state_json),),
        )
    except requests.RequestException:
        # Fall back cleanly to `/signin` when OpenMetadata is restarting or unreachable.
        _send_cookie_redirect(handler, [], "/signin")


def _bridge_minio(handler: _SsoRequestHandler, ctx: SsoBridgeContext, role: str) -> None:
    """Authenticate verified portal admin to MinIO Console, default Light mode, and redirect.

    Args:
        handler: Active HTTP request handler.
        ctx: Runtime SSO bridge configuration.
        role: Verified caller RBAC role from edge OIDC headers.
    """
    # Enforce dev/demo-only bridge guard and Admin-only RBAC for object storage.
    if not _allow_demo_bridge(handler, ctx):
        return
    if role != "admin":
        # Reject non-admin callers with HTTP 403 Forbidden.
        handler._send_bytes(
            b'{"error":"MinIO Console access requires Admin role."}',
            # Respond with JSON 403 for non-admin personas.
            "application/json",
            HTTPStatus.FORBIDDEN,
        )
        return
    # Sanitize optional post-login redirect path strictly under `/minio`.
    qs = parse_qs(urlparse(handler.path).query)
    raw_rd = (qs.get("rd") or ["/minio/"])[0]
    # Validate redirect stays strictly within `/minio/*` to prevent open redirects.
    target_rd = _sanitize_relative_redirect(
        raw_rd,
        allow_pattern=r"/minio(?:/[A-Za-z0-9._~/% -]*)?",
        default="/minio/",
    )
    # Resolve scoped console credentials without ever referencing `MINIO_ROOT_*`.
    access_key = (
        get_secret("MINIO_CONSOLE_ACCESS_KEY", "")
        or get_secret("MINIO_ACCESS_KEY", "minioadmin")
    )
    # Resolve matching secret key via scoped console env or local demo default.
    secret_key = (
        get_secret("MINIO_CONSOLE_SECRET_KEY", "")
        or get_secret("MINIO_SECRET_KEY", "change_me_local_minio")
    )
    # Authenticate via MinIO Console `/api/v1/login` and forward HttpOnly `token` cookie.
    set_cookies: list[str] = []
    try:
        m_sess = requests.Session()
        m_res = m_sess.post(
            # Post JSON credentials to internal MinIO Console REST login endpoint.
            f"{ctx.minio_console_url}/api/v1/login",
            json={"accessKey": access_key, "secretKey": secret_key},
            timeout=10,
        )
        # Forward issued HttpOnly session token cookie scoped to `Path=/`.
        if m_res.ok and m_sess.cookies:
            for c in m_sess.cookies:
                set_cookies.append(f"{c.name}={c.value}; Path=/; HttpOnly; SameSite=Lax")
    # Fall through to `/minio/` login view cleanly if MinIO is momentarily unreachable.
    except requests.RequestException:
        pass
    # Emit no-store HTML bridge with HttpOnly token cookie and default Light theme.
    _send_localstorage_bridge(
        handler,
        location=target_rd,
        # Seed MinIO Console light mode (`dark-mode=off`) if unset in browser storage.
        default_items=(MINIO_LIGHT_THEME_DEFAULT,),
        set_cookies=set_cookies,
    )


def handle_sso_bridge(
    handler: _SsoRequestHandler,
    ctx: SsoBridgeContext,
    clean_path: str,
    role: str,
) -> bool:
    """Dispatch ``/sso/{frappe,openmetadata,minio}`` demo SSO bridges; return ``True`` if handled.

    Args:
        handler: Active HTTP request handler.
        ctx: Runtime SSO bridge configuration.
        clean_path: Request path stripped of query string.
        role: Verified caller RBAC role.

    Returns:
        ``True`` if ``clean_path`` matched a registered SSO bridge route, else ``False``.
    """
    # Dispatch Frappe Helpdesk/Desk/Kanban/Hub cookie SSO bridge.
    if clean_path in {"/sso/frappe", "/sso/frappe/"}:
        _bridge_frappe(handler, ctx, role)
        return True
    # Dispatch OpenMetadata localStorage JWT hydration bridge.
    if clean_path in {"/sso/openmetadata", "/sso/openmetadata/"}:
        _bridge_openmetadata(handler, ctx, role)
        return True
    # Dispatch Admin-only MinIO Console HttpOnly token cookie bridge.
    if clean_path in {"/sso/minio", "/sso/minio/"}:
        _bridge_minio(handler, ctx, role)
        return True
    return False
