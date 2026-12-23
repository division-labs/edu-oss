"""Edge-verified OIDC JWT claim decoding and MFA `acr`/`amr` enforcement."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(_REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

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
