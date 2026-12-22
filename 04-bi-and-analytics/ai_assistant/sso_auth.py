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
    default_env: str = "dev",
    default_security_profile: str = "demo",
    require_mfa: bool | None = None,
    allowed_acr: set[str] | frozenset[str] | None = None,
    allowed_amr: set[str] | frozenset[str] | None = None,
) -> tuple[bool, str]:
    r"""Enforce explicit `acr`/`amr` MFA claim checks on verified proxy headers/JWTs when MFA is required."""
    env_mode = os.getenv("EDUOSS_ENV", default_env).strip().lower() or "dev"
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
