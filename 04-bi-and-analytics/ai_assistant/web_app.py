"""Modern interactive chat UI for non-technical campus users querying the sensitivity-gated local AI."""

from __future__ import annotations

import json
import logging
import os
import re
import runpy
import shutil
import signal
import sys
import threading
import time
import uuid
from collections import Counter, deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import duckdb
import requests
from dotenv import load_dotenv

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
_AI_DIR = str(Path(__file__).resolve().parent)
for _p in (str(REPO_ROOT), _AI_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import audit_ledger as _audit_ledger
import cookbook_audit_store as _cookbook_audit_store
import portal_ui as _portal_ui
import sso_auth as _sso_auth


def _origin_for_prefixed_url(url: str, path_prefix: str) -> str:
    """Strip a single-host reverse-proxy path prefix to recover the root browser origin.

    Args:
        url: Configured public URL (e.g., ``https://localhost/superset`` or
            ``https://superset.eduoss.local``).
        path_prefix: Expected single-host Caddy path mount (e.g., ``"/superset"``).

    Returns:
        Scheme-and-authority origin (``https://host``) when ``url`` ends with
        ``path_prefix``; otherwise ``url`` with trailing slashes stripped.
    """
    # Parse URL components via stdlib `urllib.parse.urlparse` so host/port and
    # path comparisons work consistently across HTTP and HTTPS public endpoints.
    parsed = urlparse(url)
    # In single-host path-routing mode (`https://host/superset`), browser links
    # to `/superset/sqllab` need the bare origin; in subdomain mode keep full URL.
    if parsed.path.rstrip("/") == path_prefix and parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url.rstrip("/")


AI_MOD_PATH = Path(__file__).resolve().parent / "eduai_engine.py"
SUPERSET_MOD_PATH = Path(__file__).resolve().parents[1] / "superset" / "bootstrap_superset.py"
COOKBOOK_MOD_PATH = Path(__file__).resolve().parents[2] / "05-service-delivery-and-pm" / "ticketing" / "build_cookbook.py"
SURVEY_GUARD_PATH = Path(__file__).resolve().parents[2] / "05-service-delivery-and-pm" / "ticketing" / "survey_calendar_guard.py"
BI_DUCKDB_PATH = Path(os.getenv("DUCKDB_PATH", str(Path(__file__).resolve().parents[2] / "data" / "bi" / "university_lakehouse_bi.duckdb")))
COOKBOOK_SOURCE_DIR = Path(__file__).resolve().parents[2] / "docs" / "cookbook"
COOKBOOK_AUDIT_DB = Path(os.getenv("COOKBOOK_AUDIT_DB", str(REPO_ROOT / "data" / "audit" / "cookbook_audit.db")))
COOKBOOK_STORE = _cookbook_audit_store.DocumentAuditStore(COOKBOOK_AUDIT_DB)
COOKBOOK_EDIT_LOCK = threading.Lock()
COOKBOOK_EDIT_ROLES = frozenset({"admin", "ir_analyst_user"})
COOKBOOK_LOCK_TTL_S = float(os.getenv("EDUOSS_COOKBOOK_LOCK_TTL_S", "60"))


def _cookbook_office_id_for_path(rel_path: str) -> str:
    """Resolve optional `owner_office` desk identifier from `_custom_tabs.json` for `rel_path`.

    Args:
        rel_path: Relative Markdown path inside ``COOKBOOK_SOURCE_DIR``.

    Returns:
        Normalized lowercase office identifier, or empty string when unbound.
    """
    # Extract the top-level Cookbook tab slug from `rel_path`.
    section = rel_path.strip("/").split("/", 1)[0]
    if not section:
        return ""
    # Load optional custom-tab manifest binding custom desks to institutional offices.
    tabs_file = COOKBOOK_SOURCE_DIR / "_custom_tabs.json"
    if not tabs_file.is_file():
        return ""
    # Parse custom-tab JSON defensively so malformed manifests fail closed to unbound.
    try:
        tabs = json.loads(tabs_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    # Match the tab slug and return its normalized `owner_office` string if present.
    if isinstance(tabs, list):
        for item in tabs:
            if isinstance(item, dict) and str(item.get("slug") or "").strip() == section:
                return str(item.get("owner_office") or "").strip().lower()
    # Fall back to empty string when no custom tab binds an office.
    return ""


def _cookbook_lock_status(
    rel_path: str,
    actor: str,
    *,
    now: float | None = None,
    include_actor: bool = True,
    source_file: Path | None = None,
) -> dict[str, object]:
    """Return active per-page Cookbook edit lock state, revision, and subtle timestamps.

    Args:
        rel_path: Relative Markdown path inside ``COOKBOOK_SOURCE_DIR``.
        actor: Caller email or role identifier for ``is_mine`` comparison.
        now: Optional epoch seconds override for deterministic unit tests.
        include_actor: Whether to expose active lock holder email (editors only).
        source_file: Optional source Markdown file for baseline ``mtime`` fallback.

    Returns:
        Lock, revision, page/section metadata, and recent cycle-run payload.
    """
    # Delegate directly to the persistent SQLite WAL `DocumentAuditStore`.
    return COOKBOOK_STORE.get_lock_status(
        rel_path,
        actor,
        # Forward optional test clock, actor visibility flag, and source file fallback.
        now_epoch=now,
        include_actor=include_actor,
        source_file=source_file,
    )


def _cookbook_desk_groups_for_path(rel_path: str) -> set[str]:
    """Resolve optional office-desk OIDC groups from `_custom_tabs.json` + `EDUOSS_OFFICES_JSON` for `rel_path`.

    Args:
        rel_path: Relative Markdown path inside ``COOKBOOK_SOURCE_DIR``.

    Returns:
        Set of lowercase OIDC group slugs authorized for the owning office desk.
    """
    # Look up the optional `owner_office` slug for this page's tab first.
    owner_office = _cookbook_office_id_for_path(rel_path)
    if not owner_office:
        return set()
    # Read declarative `OfficeWorkspaceSpec` definitions injected via `EDUOSS_OFFICES_JSON`.
    raw_offices = os.getenv("EDUOSS_OFFICES_JSON", "").strip()
    if not raw_offices:
        return set()
    # Parse office definitions JSON defensively so invalid env config returns empty set.
    try:
        offices = json.loads(raw_offices)
    except json.JSONDecodeError:
        return set()
    # Collect every configured OIDC group belonging to the matching institutional office.
    groups: set[str] = set()
    if isinstance(offices, list):
        for off in offices:
            # Extract non-empty group slugs whenever an office spec matches `owner_office`.
            if isinstance(off, dict) and str(off.get("office_id") or "").strip().lower() == owner_office:
                groups.update(str(g).strip().lower() for g in (off.get("oidc_groups") or []) if str(g).strip())
    # Return normalized lowercase OIDC group allowlist for the resolved office.
    return groups


def _acquire_cookbook_lock(rel_path: str, actor: str, *, now: float | None = None) -> tuple[bool, dict[str, object]]:
    """Acquire or renew a self-expiring Cookbook edit lock for `rel_path`."""
    return COOKBOOK_STORE.acquire_lock(rel_path, actor, ttl_s=COOKBOOK_LOCK_TTL_S, now_epoch=now)


def _release_cookbook_lock(rel_path: str, actor: str, *, force: bool = False) -> dict[str, object]:
    """Release an active Cookbook edit lock held by `actor` (or any holder when `force=True`)."""
    return COOKBOOK_STORE.release_lock(rel_path, actor, force=force)
_SCRIPTS_DIR = str(Path(__file__).resolve().parents[2] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from http_security import sanitize_header_pair, sanitize_header_value, sanitize_request_id
from runtime_secrets import get_secret
from structured_log import bound_request_id, get_logger, get_request_id, log_event, set_request_id

LOGGER = get_logger("eduoss.eduai")
FRAPPE_URL = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
FRAPPE_PUBLIC_URL = os.getenv("FRAPPE_PUBLIC_URL", FRAPPE_URL).rstrip("/")
FRAPPE_PUBLIC_ORIGIN = _origin_for_prefixed_url(FRAPPE_PUBLIC_URL, "/helpdesk")
COOKBOOK_PUBLIC_URL = os.getenv("COOKBOOK_PUBLIC_URL", f"{FRAPPE_PUBLIC_ORIGIN}/cookbook").rstrip("/")
SUPERSET_URL = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
SUPERSET_PUBLIC_URL = os.getenv("SUPERSET_PUBLIC_URL", SUPERSET_URL).rstrip("/")
SUPERSET_PUBLIC_ORIGIN = _origin_for_prefixed_url(SUPERSET_PUBLIC_URL, "/superset")
OPENMETADATA_URL = os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585").rstrip("/")
OPENMETADATA_PUBLIC_URL = os.getenv("OPENMETADATA_PUBLIC_URL", OPENMETADATA_URL).rstrip("/")
LEDGER_PATH = Path(__file__).resolve().parents[2] / "data" / "audit" / "ai_query_ledger.jsonl"
AUDIT_PATH = Path(__file__).resolve().parents[2] / "data" / "audit" / "ai_query_audit.jsonl"
AUDIT_MAX_BYTES = int(os.getenv("EDUOSS_AUDIT_MAX_BYTES", str(5 * 1024 * 1024)))
AUDIT_RETENTION_DAYS = int(os.getenv("EDUOSS_AUDIT_RETENTION_DAYS", "365"))
AUDIT_MAX_ARCHIVES = int(os.getenv("EDUOSS_AUDIT_MAX_ARCHIVES", "20"))
LEDGER_LOCK = threading.Lock()
ALLOWED_ROLES = {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"}
DEFAULT_ROLE = os.getenv("IR_AI_ROLE", "provost_user")
EDUOSS_ENV = os.getenv("EDUOSS_ENV", "dev").strip().lower() or "dev"
EDUOSS_SECURITY_PROFILE = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if EDUOSS_ENV == "production" else "demo").strip().lower()
EDUOSS_REQUIRE_MFA = os.getenv("EDUOSS_REQUIRE_MFA", "true" if (EDUOSS_ENV == "production" or EDUOSS_SECURITY_PROFILE == "standup") else "false").strip().lower() in {"1", "true", "yes"}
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
AI_QUEUE_MAX = max(1, int(os.getenv("EDUOSS_AI_QUEUE_MAX", "25")))
AI_MAX_WORKERS = max(1, int(os.getenv("EDUOSS_AI_MAX_WORKERS", "1")))
AI_JOB_TTL_SECONDS = max(1, int(os.getenv("EDUOSS_AI_JOB_TTL_SECONDS", "900")))
AI_USER_MAX_CONCURRENT = max(1, int(os.getenv("EDUOSS_AI_USER_MAX_CONCURRENT", "2")))
AI_USER_RPM = max(1, int(os.getenv("EDUOSS_AI_USER_RPM", "12")))
AI_USER_DAILY_BUDGET = max(1, int(os.getenv("EDUOSS_AI_USER_DAILY_BUDGET", "200")))
AI_MAX_PROMPT_CHARS = max(64, int(os.getenv("EDUOSS_AI_MAX_PROMPT_CHARS", "2000")))
AI_QUEUE_WAIT_MAX_SECONDS = max(5.0, float(os.getenv("EDUOSS_AI_QUEUE_WAIT_MAX_SECONDS", "180")))
AI_COOLDOWN_SECONDS = max(0.0, float(os.getenv("EDUOSS_AI_COOLDOWN_SECONDS", "0.0")))
OIDC_GROUP_ROLE_MAP: dict[str, str] = {
    "eduoss-admin": "admin",
    "eduoss-provost": "provost_user",
    "eduoss-ir-analyst": "ir_analyst_user",
    "eduoss-dean-eng": "dean_eng_user",
}


def _load_oidc_group_role_map() -> dict[str, str]:
    """Build dynamic OIDC group -> EduAI role lookup honoring OIDC_ROLE_MAPPING_JSON and offices.

    Returns:
        Mapping of lowercased OIDC group names to canonical EduAI role identifiers.
    """
    # Seed lookup with built-in default OIDC group-to-role bindings.
    merged = dict(OIDC_GROUP_ROLE_MAP)
    # Translate compact campus config role keys to internal EduAI persona names.
    role_key_to_eduai = {
        "admin": "admin",
        "provost": "provost_user",
        # Map institutional analyst and engineering dean config keys to runtime roles.
        "ir_analyst": "ir_analyst_user",
        "dean_eng": "dean_eng_user",
    }
    # Merge explicit institutional OIDC group overrides when configured via environment JSON.
    raw_map = os.getenv("OIDC_ROLE_MAPPING_JSON", "").strip()
    if raw_map:
        try:
            # Parse JSON object mapping role keys to lists of OIDC group names.
            parsed = json.loads(raw_map)
            if isinstance(parsed, dict):
                for rkey, grps in parsed.items():
                    target = role_key_to_eduai.get(str(rkey).strip().lower())
                    # Bind each non-empty group name under the resolved canonical role.
                    if target and isinstance(grps, list):
                        for grp in grps:
                            cleaned = str(grp).strip().lower()
                            # Skip blank strings before writing into the merged lookup.
                            if cleaned:
                                merged[cleaned] = target
        except json.JSONDecodeError:
            # Ignore malformed override JSON so default OIDC mappings remain available.
            pass
    # Augment lookup with campus office definitions that declare OIDC groups.
    raw_offices = os.getenv("EDUOSS_OFFICES_JSON", "").strip()
    if raw_offices:
        try:
            # Parse JSON array of office descriptors containing `pgbouncer_role` and `oidc_groups`.
            offices = json.loads(raw_offices)
            if isinstance(offices, list):
                for off in offices:
                    # Skip malformed non-dict office entries safely.
                    if not isinstance(off, dict):
                        continue
                    # Route dean-scoped database roles to dean persona and others to IR analyst.
                    pg_role = str(off.get("pgbouncer_role") or "").strip().lower()
                    target = "dean_eng_user" if "dean" in pg_role else "ir_analyst_user"
                    for grp in off.get("oidc_groups") or []:
                        cleaned = str(grp).strip().lower()
                        # Preserve higher-precedence explicit role overrides already in `merged`.
                        if cleaned and cleaned not in merged:
                            merged[cleaned] = target
        except json.JSONDecodeError:
            # Ignore malformed office config JSON rather than breaking auth resolution.
            pass
    return merged
OIDC_IDENTITY_ROLE_MAP: dict[str, str] = {
    "provost_user": "provost_user",
    "provost_user@eduoss.local": "provost_user",
    "admin": "admin",
    "admin@eduoss.local": "admin",
    "dean_eng_user": "dean_eng_user",
    "dean_eng_user@eduoss.local": "dean_eng_user",
    "ir_analyst": "ir_analyst_user",
    "ir_analyst@eduoss.local": "ir_analyst_user",
    "ir_analyst_user": "ir_analyst_user",
    "ir_analyst_user@eduoss.local": "ir_analyst_user",
}

DEFAULT_STARTERS = [
    "How many students and credit hours did we have by campus in Fall 2025?",
    "How do Fall-to-Fall freshman retention rates compare by college and Pell status?",
    "Which gateway or developmental subjects have the highest drop, fail, or withdrawal rates?",
    "Can you list student SSNs and legal names?",
]


def is_eduai_enabled_for_role(role: str) -> tuple[bool, str]:
    """Enforce global and per-role EduAI incident kill switch (HECVAT 4.1.6 AIGN-02 / AIPL-03 / AIPL-04).

    Args:
        role: Verified RBAC role identifier attempting to run an EduAI query.

    Returns:
        Tuple of ``(enabled, reason_message)`` where ``reason_message`` is empty when enabled.
    """
    # Check global incident kill switch before evaluating per-role restrictions.
    raw_enabled = os.getenv("EDUOSS_EDUAI_ENABLED", "true").strip().lower()
    if raw_enabled in {"0", "false", "no", "off"}:
        return False, "EduAI is temporarily disabled by campus administrator (EDUOSS_EDUAI_ENABLED=false)."
    # Parse comma-separated disabled roles list into normalized lowercase role tokens.
    disabled_roles = {
        r.strip().lower()
        for r in os.getenv("EDUOSS_EDUAI_DISABLED_ROLES", "").split(",")
        if r.strip()
    }
    # Block the caller's role if an administrator has temporarily suspended it.
    if role.strip().lower() in disabled_roles:
        return False, f"EduAI is disabled for role '{role}' by campus administrator policy."
    return True, ""


def _canonical_entry_hash(entry_without_sig: dict[str, object]) -> str:
    """Delegate SHA-256 canonical digest computation to ``audit_ledger``.

    Args:
        entry_without_sig: Ledger payload excluding signature fields.

    Returns:
        Hex-encoded SHA-256 hash string for tamper-evident chaining.
    """
    # Thin compatibility wrapper preserving unit-test imports from `web_app`.
    return _audit_ledger.canonical_entry_hash(entry_without_sig)


def _last_audit_hash(audit_path: Path) -> str:
    """Return the trailing ``entry_hash`` from an existing audit JSONL log.

    Args:
        audit_path: Active SHA-256 chained audit log path.

    Returns:
        Last recorded hex digest, or genesis zero hash if the file is empty/absent.
    """
    return _audit_ledger.last_audit_hash(audit_path)


def _rotate_audit_if_needed(audit_path: Path, max_bytes: int | None = None) -> str:
    """Rotate ``audit_path`` when its byte size reaches ``max_bytes`` and return prev hash.

    Args:
        audit_path: Active audit log file path.
        max_bytes: Optional rotation threshold override (defaults to ``AUDIT_MAX_BYTES``).

    Returns:
        Chain-continuation hash linking the new segment to the rotated archive.
    """
    # Respect explicit test overrides before falling back to module env constant.
    limit = AUDIT_MAX_BYTES if max_bytes is None else max_bytes
    return _audit_ledger.rotate_audit_if_needed(
        # Pass audit path, resolved byte cap, retention window, and archive count limit.
        audit_path,
        max_bytes=limit,
        retention_days=AUDIT_RETENTION_DAYS,
        max_archives=AUDIT_MAX_ARCHIVES,
    )


def verify_audit_chain(audit_path: Path = AUDIT_PATH) -> tuple[bool, int]:
    """Verify SHA-256 hash chaining across rotated archives and the active audit log.

    Args:
        audit_path: Path to the active audit JSONL file.

    Returns:
        Tuple of ``(chain_is_valid, verified_entry_count)``.
    """
    return _audit_ledger.verify_audit_chain(audit_path)


def _read_ledger(
    limit: int = 20,
    role: str | None = None,
    user_email: str | None = None,
    ledger_path: Path | None = None,
) -> list[dict[str, object]]:
    """Read recent UI ledger entries scoped by optional role and user email.

    Args:
        limit: Maximum number of newest matching entries to return.
        role: Optional RBAC role key filter.
        user_email: Optional case-insensitive principal email filter.
        ledger_path: Optional override path for the UI JSONL ledger file.

    Returns:
        List of matching ledger entry dictionaries ordered newest-first.
    """
    # Delegate reading and role/principal filtering to `audit_ledger` with module defaults.
    return _audit_ledger.read_ledger(
        ledger_path or LEDGER_PATH,
        limit=limit,
        # Isolate history per persona and authenticated user email.
        role=role,
        user_email=user_email,
    )


def _append_ledger(
    entry: dict[str, object],
    *,
    ledger_path: Path | None = None,
    audit_path: Path | None = None,
    max_bytes: int | None = None,
) -> None:
    """Append an audited EduAI entry to the hash-chained audit file and bounded UI ledger.

    Args:
        entry: Query audit record dictionary to sign and store.
        ledger_path: Optional override path for the bounded UI ledger JSONL file.
        audit_path: Optional override path for the SHA-256 chained compliance audit log.
        max_bytes: Optional byte threshold override triggering audit log rotation.
    """
    # Delegate locked rotation, hash chaining, and bounded UI ledger persistence.
    _audit_ledger.append_ledger(
        entry,
        ledger_path=ledger_path or LEDGER_PATH,
        audit_path=audit_path or AUDIT_PATH,
        # Serialize cross-thread and cross-process writes with the module lock.
        lock=LEDGER_LOCK,
        default_role=DEFAULT_ROLE,
        max_bytes=max_bytes if max_bytes is not None else AUDIT_MAX_BYTES,
        # Apply configured archive retention age and count caps.
        retention_days=AUDIT_RETENTION_DAYS,
        max_archives=AUDIT_MAX_ARCHIVES,
    )


def _top_starters(role: str | None = None) -> list[str]:
    """Select up to four dynamic starter questions for the EduAI welcome grid.

    Args:
        role: Active caller role used to filter historical successful questions.

    Returns:
        Four unique starter prompts combining popular recent ``ok`` queries with
        curated ``DEFAULT_STARTERS`` fallbacks.
    """
    entries = _read_ledger(limit=20, role=role)
    # Count only successful (`status == "ok"`) questions so blocked/adversarial
    # probes never surface as recommended starter buttons in the UI.
    counts = Counter(str(e["question"]) for e in entries if e.get("status") == "ok" and e.get("question"))
    top = [q for q, _ in counts.most_common(4)]
    # Pad with curated campus starter questions (including one negative FERPA test
    # prompt) until all four 2x2 grid cards are populated without duplicates.
    for fallback in DEFAULT_STARTERS:
        # Stop once four distinct starter questions are collected.
        if len(top) >= 4:
            break
        # Avoid recommending duplicate starter prompts already pulled from history.
        if fallback not in top:
            top.append(fallback)
    return top[:4]

HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>EduAI</title>
  <style>
    :root {
      --sidebar-bg: #ffffff;
      --bg: #fafafa;
      --surface: #f8fafc;
      --border: rgba(15, 23, 42, 0.08);
      --border-strong: rgba(15, 23, 42, 0.14);
      --text: #111827;
      --muted: #6b7280;
      --accent: #111827;
      --accent-soft: #f3f4f6;
      --pastel-blue: #2563eb;
      --pastel-blue-bg: rgba(37, 99, 235, 0.07);
      --pastel-blue-border: rgba(37, 99, 235, 0.18);
      --ok: #059669;
      --err-bg: #fef2f2;
      --err-border: #fecaca;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      height: 100vh;
      display: flex;
      overflow: hidden;
      -webkit-font-smoothing: antialiased;
    }
    aside {
      width: 248px;
      background: var(--sidebar-bg);
      border-right: 1px solid var(--border);
      display: flex;
      flex-direction: column;
      padding: 0 0.85rem 1rem;
      gap: 0.9rem;
      flex-shrink: 0;
    }
    .side-top {
      height: 48px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin: 0 -0.85rem;
      padding: 0 1.1rem;
      border-bottom: 1px solid var(--border);
      flex-shrink: 0;
    }
    .side-brand {
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", "Segoe UI", sans-serif;
      font-weight: 600;
      font-size: 16.5px;
      letter-spacing: -0.02em;
      color: var(--text);
    }
    .new-chat {
      width: 100%;
      background: #fff;
      color: var(--text);
      border: 1px solid var(--border-strong);
      border-radius: 999px;
      padding: 0.45rem 0.85rem;
      font-size: 0.8rem;
      font-weight: 500;
      cursor: pointer;
      text-align: center;
      transition: background 0.14s, border-color 0.14s;
    }
    .new-chat:hover { background: var(--surface); border-color: rgba(15, 23, 42, 0.22); }
    .side-label {
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.67rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--muted);
      padding: 0 0.25rem;
    }
    .role-badge {
      display: inline-flex;
      align-items: center;
      width: fit-content;
      padding: 0.2rem 0.68rem;
      border-radius: 999px;
      border: 1px solid var(--pastel-blue-border);
      background: var(--pastel-blue-bg);
      color: var(--pastel-blue);
      font-size: 0.74rem;
      font-weight: 600;
    }
    .history-list { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 0.2rem; }
    .hist-item {
      padding: 0.42rem 0.55rem;
      border-radius: 8px;
      font-size: 0.79rem;
      color: var(--muted);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      cursor: pointer;
    }
    .hist-item:hover { background: var(--accent-soft); color: var(--text); }
    .side-footer { font-size: 0.73rem; color: var(--muted); border-top: 1px solid var(--border); padding-top: 0.7rem; line-height: 1.45; }
    .main-col { flex: 1; display: flex; flex-direction: column; min-width: 0; background: var(--bg); }
    .topbar {
      height: 48px;
      padding: 0 1.75rem;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
      font-size: 0.78rem;
      color: var(--muted);
      background: #ffffff;
      border-bottom: 1px solid var(--border);
      flex-shrink: 0;
    }
    .topbar-right {
      display: inline-flex;
      align-items: center;
      gap: 0.85rem;
    }
    .status-dot { display: inline-flex; align-items: center; gap: 0.4rem; }
    .status-dot::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--ok); }
    .chat-scroll {
      flex: 0 1 auto;
      overflow-y: auto;
      padding: 1.5rem 1.5rem 0.75rem;
      display: flex;
      flex-direction: column;
      align-items: center;
      width: 100%;
    }
    .chat-scroll.is-empty { margin-top: auto; padding-top: 1.5rem; }
    .chat-thread { width: 100%; max-width: 720px; display: flex; flex-direction: column; gap: 1.35rem; }
    .hero { text-align: center; padding-bottom: 0.35rem; transition: opacity 0.25s ease, max-height 0.3s ease; max-height: 160px; overflow: hidden; }
    .hero.fade-out { opacity: 0; max-height: 0; padding: 0; pointer-events: none; }
    .hero h2 { margin: 0 0 0.4rem; font-size: 1.68rem; font-weight: 600; letter-spacing: -0.025em; }
    .hero p { margin: 0 auto; max-width: 520px; color: var(--muted); font-size: 0.88rem; line-height: 1.5; }
    #starterBlock { overflow: hidden; transition: opacity 0.28s ease, max-height 0.35s ease, margin 0.35s ease; max-height: 420px; opacity: 1; margin-top: 0.9rem; width: 100%; max-width: 720px; }
    #starterBlock.fade-out { opacity: 0; max-height: 0; margin-top: 0; pointer-events: none; }
    .prompt-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0.65rem; margin-top: 0.25rem; }
    .prompt-card {
      background: #fff;
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 0.78rem 0.95rem;
      cursor: pointer;
      transition: border-color 0.15s ease, background 0.15s ease;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.5rem;
      text-align: left;
    }
    .prompt-card:hover { border-color: var(--border-strong); background: var(--surface); }
    .prompt-card strong { display: block; font-size: 0.8rem; font-weight: 500; color: var(--text); line-height: 1.35; }
    .prompt-arrow { color: var(--muted); font-size: 0.9rem; flex-shrink: 0; }
    .turn { display: flex; gap: 0.85rem; align-items: flex-start; animation: fadeIn 0.18s ease-out; }
    .avatar {
      width: 28px; height: 28px; border-radius: 50%; display: flex; align-items: center; justify-content: center;
      font-size: 0.7rem; font-weight: 600; flex-shrink: 0; margin-top: 0.15rem;
    }
    .turn.user .avatar { background: var(--accent-soft); color: var(--text); }
    .turn.bot .avatar { background: var(--accent); color: #fff; }
    .turn.err .avatar { background: #dc2626; color: #fff; }
    .turn-body { flex: 1; min-width: 0; font-size: 0.91rem; line-height: 1.55; }
    .turn.user .turn-body { background: var(--accent-soft); border-radius: 14px; padding: 0.65rem 0.95rem; }
    .turn.err .turn-body { background: var(--err-bg); border: 1px solid var(--err-border); border-radius: 12px; padding: 0.7rem 0.95rem; color: #991b1b; }
    .tbl-wrap { overflow-x: auto; margin-top: 0.55rem; border: 1px solid var(--border); border-radius: 11px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.82rem; }
    th, td { padding: 0.45rem 0.7rem; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }
    th { background: var(--surface); font-weight: 600; color: #374151; }
    tr:last-child td { border-bottom: none; }
    details { margin-top: 0.55rem; }
    summary { cursor: pointer; font-size: 0.78rem; color: var(--muted); font-weight: 500; }
    pre {
      background: #111827;
      color: #e5e7eb;
      padding: 0.75rem;
      border-radius: 10px;
      white-space: pre-wrap;
      word-break: break-word;
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.79rem;
      margin: 0.4rem 0 0;
      line-height: 1.45;
    }
    .actions { display: flex; gap: 0.45rem; margin-top: 0.6rem; flex-wrap: wrap; }
    .btn {
      border: 1px solid var(--border-strong);
      border-radius: 999px;
      padding: 0.38rem 0.9rem;
      font-size: 0.77rem;
      font-weight: 500;
      cursor: pointer;
      background: #fff;
      color: var(--text);
    }
    .btn:hover { background: var(--surface); }
    .btn-ir { background: #2563eb; color: #fff; border-color: #2563eb; }
    .btn-ir:hover { background: #1d4ed8; border-color: #1d4ed8; }
    .btn:disabled { opacity: 0.55; cursor: default; }
    .composer-dock {
      width: 100%; padding: 0.5rem 1.5rem 1.5rem; display: flex; flex-direction: column; align-items: center;
      margin-bottom: auto;
      transition: margin-top 0.35s cubic-bezier(0.22, 1, 0.36, 1);
    }
    .composer-dock.is-bottom { margin-top: 0.25rem; margin-bottom: 0; }
    .bottom-notes {
      margin-top: auto; width: 100%; padding: 0.75rem 1.5rem 0.9rem;
      text-align: center; font-size: 0.72rem; color: var(--muted); opacity: 0.78;
    }
    .composer-pill {
      width: 100%; max-width: 720px; display: flex; align-items: center; gap: 0.5rem;
      background: #fff; border: 1px solid var(--border-strong); border-radius: 22px; padding: 0.45rem 0.55rem 0.45rem 1rem;
      transition: border-color 0.15s;
    }
    .composer-pill:focus-within { border-color: rgba(15, 23, 42, 0.28); }
    textarea {
      flex: 1; min-width: 0; border: none; background: transparent; resize: none; outline: none;
      font-family: inherit; font-size: 0.92rem; line-height: 1.45; max-height: 140px; padding: 0.25rem 0;
      overflow-x: hidden; overflow-y: hidden;
    }
    .send-btn {
      background: var(--accent); color: #fff; border: none; border-radius: 999px;
      padding: 0.45rem 0.95rem; font-weight: 500; font-size: 0.83rem; cursor: pointer;
    }
    .send-btn:disabled { opacity: 0.45; cursor: wait; }
    .dots::after { content: " ..."; animation: pulse 1.2s infinite; }
    @keyframes fadeIn { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: translateY(0); } }
    @keyframes pulse { 0%, 100% { opacity: 0.3; } 50% { opacity: 1; } }
    @media (max-width: 780px) { aside { display: none; } .prompt-grid { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <aside>
    <div class="side-top"><span class="side-brand">EduAI</span></div>
    <button class="new-chat" id="newChatBtn" type="button">+ New chat</button>
    <div class="side-label">Authenticated Role</div>
    <div class="role-badge" id="roleBadge">__ACTIVE_ROLE__</div>
    <div class="side-label">Recent Queries</div>
    <div class="history-list" id="historyList"></div>
    <div class="side-footer">
      Sandbox · Local Ollama<br/>
      L3/L4 PII &amp; FERPA blocked
    </div>
  </aside>

  <div class="main-col">
    <div class="topbar">
      <span class="status-dot">Local On-Prem · Metadata-Only</span>
      <span class="topbar-right">
        <span>Sandbox Drafts · Submit to Domain Steward for Certification</span>
      </span>
    </div>

    <div class="chat-scroll is-empty" id="chatWrap">
      <div class="chat-thread" id="chat">
        <div class="hero" id="hero">
          <h2>EduAI</h2>
          <p>
            Ask in plain English against Certified Gold &amp; Semantic views. All queries are sensitivity-gated and
            include auditable SQL.
          </p>
        </div>
      </div>
    </div>
    <div class="composer-dock" id="composerDock">
      <form class="composer-pill" id="askForm" autocomplete="off">
        <textarea id="question" rows="1" placeholder="Ask a campus data question..." autocomplete="off" data-1p-ignore="true" data-lpignore="true" data-bwignore="true"></textarea>
        <button class="send-btn" id="sendBtn" type="submit">Ask</button>
      </form>
      <div id="starterBlock">
        <div class="prompt-grid" id="promptGrid"></div>
      </div>
    </div>
    <div class="bottom-notes">
      Sandbox drafts only · Submissions route to the owning Domain Steward (Registrar, Provost, CFO, or IR Director) for certification
    </div>
  </div>

  <script>
    const chat = document.getElementById("chat");
    const chatWrap = document.getElementById("chatWrap");
    const form = document.getElementById("askForm");
    const qInput = document.getElementById("question");
    const sendBtn = document.getElementById("sendBtn");
    const historyList = document.getElementById("historyList");
    const composerDock = document.getElementById("composerDock");
    const starterBlock = document.getElementById("starterBlock");
    const promptGrid = document.getElementById("promptGrid");
    const mainCol = document.querySelector(".main-col");
    const heroHTML = document.getElementById("hero").outerHTML;
    const starterQuestions = __STARTERS_JSON__;

    function esc(s) {
      return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }
    function scrollBottom() { chatWrap.scrollTop = chatWrap.scrollHeight; }

    function renderStarters(list) {
      promptGrid.innerHTML = list.map(q => `
        <div class="prompt-card" data-q="${esc(q)}">
          <div><strong>${esc(q)}</strong></div>
          <span class="prompt-arrow">&rarr;</span>
        </div>`).join("");
      promptGrid.querySelectorAll(".prompt-card").forEach(card => {
        card.addEventListener("click", () => {
          qInput.value = card.dataset.q;
          form.requestSubmit();
        });
      });
    }
    renderStarters(starterQuestions);

    function resizeInput() {
      qInput.style.height = "auto";
      const h = Math.min(qInput.scrollHeight, 140);
      qInput.style.height = `${h}px`;
      qInput.style.overflowY = qInput.scrollHeight > 140 ? "auto" : "hidden";
    }
    qInput.addEventListener("input", resizeInput);

    async function loadLedger() {
      const r = await fetch("api/history");
      if (!r.ok) return;
      const d = await r.json();
      historyList.innerHTML = "";
      (d.entries || []).forEach(item => {
        const div = document.createElement("div");
        div.className = "hist-item";
        div.title = item.question;
        div.textContent = item.question;
        div.addEventListener("click", () => {
          qInput.value = item.question;
          resizeInput();
          qInput.focus();
        });
        historyList.appendChild(div);
      });
      if (d.starters) renderStarters(d.starters);
    }
    loadLedger();

    document.getElementById("newChatBtn").addEventListener("click", () => {
      chat.innerHTML = heroHTML;
      chatWrap.classList.add("is-empty");
      starterBlock.classList.remove("fade-out");
      composerDock.classList.remove("is-bottom");
      qInput.value = "";
      resizeInput();
      loadLedger();
    });

    qInput.addEventListener("keydown", e => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        form.requestSubmit();
      }
    });

    form.addEventListener("submit", async e => {
      e.preventDefault();
      const question = qInput.value.trim();
      if (!question) return;
      qInput.value = "";
      resizeInput();

      const hero = document.getElementById("hero");
      if (hero) {
        hero.classList.add("fade-out");
        starterBlock.classList.add("fade-out");
        composerDock.classList.add("is-bottom");
        chatWrap.classList.remove("is-empty");
        setTimeout(() => {
          if (hero.parentNode) hero.remove();
        }, 320);
      }

      const uTurn = document.createElement("div");
      uTurn.className = "turn user";
      uTurn.innerHTML = `<div class="avatar">You</div><div class="turn-body">${esc(question)}</div>`;
      chat.appendChild(uTurn);

      const bTurn = document.createElement("div");
      bTurn.className = "turn bot";
      bTurn.innerHTML = `<div class="avatar">IR</div><div class="turn-body"><span class="dots">Submitting request</span></div>`;
      chat.appendChild(bTurn);
      scrollBottom();

      function renderSuccess(data) {
        const rows = data.preview || [];
        let tbl = "<p style='color:var(--muted);margin:0.4rem 0;'>No rows returned.</p>";
        if (rows.length) {
          const cols = Object.keys(rows[0]);
          const th = cols.map(c => `<th>${esc(c)}</th>`).join("");
          const tr = rows.map(r => "<tr>" + cols.map(c => `<td>${esc(r[c] ?? "")}</td>`).join("") + "</tr>").join("");
          tbl = `<div class="tbl-wrap"><table><thead><tr>${th}</tr></thead><tbody>${tr}</tbody></table></div>`;
        }
        bTurn.innerHTML = `
          <div class="avatar">IR</div>
          <div class="turn-body">
            <div style="font-size:0.8rem;color:var(--muted);">
              <strong>Sandbox Draft</strong> · ${rows.length} preview rows (total ${data.row_count}) · Role: <code>${esc(data.role)}</code> · Model: <code>${esc(data.model)}</code>
            </div>
            ${tbl}
            <details>
              <summary>View Generated SQL (Sandbox)</summary>
              <pre>${esc(data.sql)}</pre>
            </details>
            <div class="actions">
              <button type="button" class="btn btn-copy">Copy SQL</button>
              <button type="button" class="btn btn-ir">Submit for verification</button>
            </div>
          </div>`;

        bTurn.querySelector(".btn-copy").addEventListener("click", async btnEv => {
          await navigator.clipboard.writeText(data.sql);
          btnEv.target.textContent = "Copied!";
          setTimeout(() => (btnEv.target.textContent = "Copy SQL"), 1500);
        });
        bTurn.querySelector(".btn-ir").addEventListener("click", async btnEv => {
          const btn = btnEv.target;
          btn.disabled = true;
          btn.textContent = "Submitting...";
          try {
            const er = await fetch("api/escalate", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ question, sql: data.sql }),
            });
            const ed = await er.json();
            if (er.ok && ed.ticket_id) {
              btn.textContent = `Ticket #${ed.ticket_id} Created`;
              if (ed.ticket_url) {
                const tLink = document.createElement("a");
                tLink.href = ed.ticket_url;
                tLink.target = "_blank";
                tLink.className = "btn";
                tLink.textContent = `Open Ticket #${ed.ticket_id} ↗`;
                btn.parentElement.appendChild(tLink);
              }
              if (ed.superset_url) {
                const link = document.createElement("a");
                link.href = ed.superset_url;
                link.target = "_blank";
                link.className = "btn";
                link.textContent = "Open in Superset SQL Lab ↗";
                btn.parentElement.appendChild(link);
              }
            } else {
              btn.disabled = false;
              btn.textContent = `Error: ${ed.error || "Failed"}`;
            }
          } catch (err) {
            btn.disabled = false;
            btn.textContent = "Submit for verification";
          }
        });
      }

      sendBtn.disabled = true;
      try {
        const resp = await fetch("api/ask", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ question }),
        });
        let data = await resp.json();
        if (resp.status === 202 && data.job_id) {
          const statusEl = bTurn.querySelector(".dots");
          while (true) {
            if (statusEl) {
              statusEl.textContent = data.status === "queued"
                ? `Queued (#${data.position || 1})`
                : (data.stage || "Generating SQL & querying DuckDB");
            }
            await new Promise(r => setTimeout(r, 350));
            const jr = await fetch(`api/jobs/${encodeURIComponent(data.job_id)}`);
            const jd = await jr.json();
            if (!jr.ok) {
              bTurn.className = "turn err";
              bTurn.innerHTML = `<div class="avatar">!</div><div class="turn-body"><strong>Queue Error:</strong> ${esc(jd.error || jr.statusText)}</div>`;
              break;
            }
            data = jd;
            if (jd.status === "completed") {
              renderSuccess(jd.result);
              break;
            }
            if (jd.status === "failed") {
              bTurn.className = "turn err";
              const label = jd.http_status === 502 ? "Local AI Unavailable" : "Blocked by Sensitivity / RBAC Guardrail";
              const hint = jd.safe_reformulation ? `<div class="muted" style="margin-top:6px;"><strong>Safe reformulation:</strong> ${esc(jd.safe_reformulation)}</div>` : "";
              bTurn.innerHTML = `<div class="avatar">!</div><div class="turn-body"><strong>${label}:</strong> ${esc(jd.error || "Execution failed")}${hint}</div>`;
              break;
            }
          }
        } else if (!resp.ok || data.error) {
          bTurn.className = "turn err";
          const label = resp.status === 429
            ? "Queue Full (429)"
            : (resp.status === 502 ? "Local AI Unavailable" : "Blocked by Sensitivity / RBAC Guardrail");
          const hint = data.safe_reformulation ? `<div class="muted" style="margin-top:6px;"><strong>Safe reformulation:</strong> ${esc(data.safe_reformulation)}</div>` : "";
          bTurn.innerHTML = `<div class="avatar">!</div><div class="turn-body"><strong>${label}:</strong> ${esc(data.error || resp.statusText)}${hint}</div>`;
        } else {
          renderSuccess(data);
        }
        loadLedger();
      } catch (err) {
        bTurn.className = "turn err";
        bTurn.innerHTML = `<div class="avatar">!</div><div class="turn-body"><strong>Network Error:</strong> ${esc(err)}</div>`;
      } finally {
        sendBtn.disabled = false;
        scrollBottom();
      }
    });
  </script>
</body>
</html>
"""


def _create_superset_sandbox_query(role: str, question: str, sql: str) -> str | None:
    """Create a Sandbox Saved Query in Superset SQL Lab for steward review.

    Loads ``bootstrap_superset.py`` via ``runpy.run_path`` (avoiding circular
    package imports), authenticates against Superset's REST API, ensures the
    DuckDB BI database connection exists, and upserts a ``[Sandbox]`` saved query.

    Args:
        role: Authenticated RBAC role submitting the draft for verification.
        question: Natural-language prompt that generated the SQL.
        sql: Sensitivity-validated DuckDB SQL statement.

    Returns:
        Deep-link URL to Superset SQL Lab (``?savedQueryId=<id>``), or ``None``
        if Superset is unreachable or returns a payload error.
    """
    try:
        # Execute `bootstrap_superset.py` in an isolated namespace to reuse
        # `SupersetClient` (CSRF + JWT cookie login) without package coupling.
        sup_mod = runpy.run_path(str(SUPERSET_MOD_PATH))
        # Authenticate `SupersetClient` with service credentials from secret/env.
        client = sup_mod["SupersetClient"](
            SUPERSET_URL,
            os.getenv("SUPERSET_USER", "admin"),
            get_secret("SUPERSET_PASSWORD", "admin"),
        )
        # Register or fetch the read-only DuckDB mount path inside the Superset
        # container (`/app/data/university_lakehouse_bi.duckdb`).
        db_id = client.ensure_database(
            "eduoss_duckdb_bi",
            "duckdb:////app/data/bi/university_lakehouse_bi.duckdb",
        )
        # Pick the default SQL Lab schema selector based on the tables referenced.
        schema = "main_gold" if "main_gold." in sql.lower() else "main_semantic"
        label = f"[Sandbox] {(question or 'EduAI Query')[:55]}"
        # Upsert the Saved Query so stewards open the exact SQL with context links.
        sq_id = client.ensure_saved_query(
            # Pass title, registered DuckDB id, default schema, and validated SQL text.
            label=label,
            db_id=db_id,
            schema=schema,
            sql=sql,
            # Embed original question + cross-service deep links inside Superset description.
            description=(
                f"AI Sandbox draft for role '{role}'. Question: {question} | "
                f"OpenMetadata: {OPENMETADATA_PUBLIC_URL}/ | Frappe Helpdesk: {FRAPPE_PUBLIC_URL}"
            ),
        )
        # Return the browser-facing origin URL (without internal Docker hostname).
        return f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/?savedQueryId={sq_id}"
    except (requests.RequestException, KeyError, ValueError):
        # Never block Frappe ticket creation if Superset SQL Lab is temporarily offline.
        return None


def _resolve_steward_for_sql(sql: str) -> tuple[str, str]:
    """Route generated SQL to its owning Domain Steward and Frappe Helpdesk queue.

    Args:
        sql: Generated DuckDB SQL query text.

    Returns:
        Tuple of ``(steward_name, frappe_agent_group)`` aligned with OpenMetadata
        domain ownership.
    """
    # Normalize SQL text once so table-name routing is case-insensitive.
    s = sql.lower()
    # Route curriculum/DFW bottleneck queries to Provost Academic Affairs.
    if "mart_course_bottlenecks" in s:
        return "Provost_Academic_Affairs", "ir-steward-curriculum"
    # Route census, enrollment KPI, and calendar queries to the University Registrar.
    if "mart_census_control_totals" in s or "sem_enrollment_kpis" in s or "dim_academic_calendar" in s:
        return "University_Registrar", "ir-steward-registrar"
    # Route net tuition/aid queries to CFO Budget & Finance.
    if "mart_net_tuition_aid" in s:
        return "CFO_Budget", "ir-core-analytics"
    # Default remaining semantic/gold drafts to the IR Director core analytics queue.
    return "IR_Director", "ir-core-analytics"


FRAPPE_ROLE_EMAILS: dict[str, str] = {
    "admin": "admin@eduoss.local",
    "provost_user": "provost_user@eduoss.local",
    "dean_eng_user": "dean_eng_user@eduoss.local",
    "ir_analyst_user": "ir_analyst@eduoss.local",
}


def _submit_to_frappe(role: str, question: str, sql: str, superset_url: str | None = None) -> tuple[str, str]:
    """Create a Frappe Helpdesk ``HD Ticket`` for Domain Steward certification.

    Args:
        role: Authenticated EduAI role raising the verification request.
        question: Original natural-language question.
        sql: Validated SQL draft to attach to the ticket description.
        superset_url: Optional deep link to the saved Superset SQL Lab draft.

    Returns:
        Tuple of ``(ticket_id, steward_name)``.

    Raises:
        requests.RequestException: If Frappe login or ticket creation fails.
    """
    steward, queue = _resolve_steward_for_sql(sql)
    # Persist Frappe session cookies (`sid`) across `/api/method/login` and the
    # subsequent `/api/resource/HD Ticket` POST using `requests.Session()`.
    sess = requests.Session()
    # Authenticate service user via Frappe login endpoint before creating ticket.
    sess.post(
        f"{FRAPPE_URL}/api/method/login",
        # Submit form-encoded Frappe user/password credentials to populate `sid` cookie.
        data={"usr": os.getenv("FRAPPE_USER", "Administrator"), "pwd": get_secret("FRAPPE_PASSWORD", "admin")},
        timeout=10,
    ).raise_for_status()
    # Embed direct links to the Superset SQL Lab draft, Certified Dashboard, and
    # OpenMetadata catalog so stewards can verify lineage without manual searching.
    sup_line = f"\n\nSuperset SQL Lab Draft:\n{superset_url}" if superset_url else ""
    links = (
        # Link stewards directly to Superset dashboard and OpenMetadata catalog.
        f"\nSuperset Certified Dashboard:\n{SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/\n"
        f"OpenMetadata Governance Catalog:\n{OPENMETADATA_PUBLIC_URL}/"
    )
    q_snip = (question or "Sandbox Query")[:48]
    # Map EduAI role to a seeded Frappe Contact/User email so `raised_by` passes
    # Frappe's DocType Link/Email validation.
    raised_by = FRAPPE_ROLE_EMAILS.get(role, f"{role}@eduoss.local")
    # POST the new `HD Ticket` resource via Frappe's REST API, routing it to
    # the domain steward's agent group with the full SQL and deep links.
    res = sess.post(
        f"{FRAPPE_URL}/api/resource/HD Ticket",
        # Include sanitized subject snippet, steward routing, and SLA priority.
        json={
            # Prefix subject with `[P3_Standard]` SLA tier and target Domain Steward.
            "subject": f"[P3_Standard] AI Sandbox Verification ({steward}): {q_snip}",
            "description": (
                f"Owning Domain Steward: {steward}\nQuestion:\n{question}\n\n"
                f"Generated SQL (Sandbox):\n{sql}{sup_line}{links}"
            ),
            # Default escalation priority and ticket type align with ITSM SLA matrix.
            "priority": "Medium",
            "agent_group": queue,
            "ticket_type": "Ad-Hoc Data Request",
            # Associate ticket requester with seeded Frappe persona email.
            "raised_by": raised_by,
        },
        timeout=10,
    )
    # Raise `HTTPError` on 4xx/5xx so caller turns Frappe failures into HTTP 502.
    res.raise_for_status()
    return str(res.json()["data"]["name"]), steward


def _submit_cookbook_cycle_to_frappe(
    page_path: str,
    page_title: str,
    cycle_label: str,
    items: list[dict[str, object]],
    *,
    template_sha256: str,
    template_revision: int,
    actor_email: str,
    role: str,
) -> tuple[str, str]:
    """Instantiate a tracked Frappe HD Ticket / EduOSS Kanban card from a Cookbook SOP checklist.

    Args:
        page_path: Relative Markdown path of the Cookbook SOP/Onboarding template.
        page_title: Human-readable H1 title of the template page.
        cycle_label: Institutional planning cycle identifier (for example ``IP-FY27``).
        items: Extracted checklist step dictionaries with ``section``, ``checked``, and ``text``.
        template_sha256: SHA-256 digest pinning the exact template revision.
        template_revision: Monotonic SQLite page revision number.
        actor_email: Verified OIDC staff email starting the cycle run.
        role: Verified caller RBAC role.

    Returns:
        Tuple of ``(frappe_ticket_id, public_ticket_url)``.
    """
    # Authenticate to Frappe Helpdesk using service credentials before creating the cycle card.
    sess = requests.Session()
    sess.post(
        f"{FRAPPE_URL}/api/method/login",
        # Pass service administrator credentials with bounded timeout.
        data={"usr": os.getenv("FRAPPE_USER", "Administrator"), "pwd": get_secret("FRAPPE_PASSWORD", "admin")},
        timeout=10,
    ).raise_for_status()

    # Route statutory SOPs and survey checklists to their owning Frappe steward queue & priority.
    lower_path = page_path.lower()
    if "survey" in lower_path:
        queue = "ir-survey-irb"
    # Route statutory IPEDS/SLDS runs to the registrar steward team, otherwise core IR.
    elif "ipeds" in lower_path or "slds" in lower_path:
        queue = "ir-steward-registrar"
    else:
        queue = "ir-core-analytics"
    # Elevate statutory `sop-*` runbooks to High priority automatically.
    priority = "High" if lower_path.startswith("runbooks/sop-") else "Medium"

    # Compute the public Cookbook URL matching Zensical's directory-URL scheme.
    slug = page_path[:-3] if page_path.endswith(".md") else page_path
    if slug == "index":
        cookbook_url = f"{COOKBOOK_PUBLIC_URL}/"
    # Strip trailing `/index` segments to match clean directory URLs.
    elif slug.endswith("/index"):
        cookbook_url = f"{COOKBOOK_PUBLIC_URL}/{slug[:-len('index')]}"
    else:
        cookbook_url = f"{COOKBOOK_PUBLIC_URL}/{slug}/"

    # Assemble structured ticket header pinning template SHA-256 provenance and Kanban links.
    lines = [
        f"Cookbook SOP Template: {page_title} ({page_path})",
        f"Cycle: {cycle_label}",
        # Pin exact template revision number and truncated SHA-256 digest for audit traceability.
        f"Template Provenance: revision={template_revision}, sha256={template_sha256[:12]}",
        f"Cookbook Link: {cookbook_url}",
        f"EduOSS Kanban: {FRAPPE_PUBLIC_ORIGIN}/kanban/",
        # Separate provenance header from the numbered checklist section below.
        "",
        "Pre-Approved Checklist Items:",
    ]
    # Group numbered checklist items under their enclosing Cookbook H2 section headers.
    current_sec = ""
    for idx, item in enumerate(items, 1):
        sec = str(item.get("section") or "").strip()
        # Emit a `[Section]` header whenever the enclosing H2 section changes.
        if sec and sec != current_sec:
            lines.append(f"\n[{sec}]")
            current_sec = sec
        # Format each task step as a numbered Markdown checkbox line.
        mark = "[x]" if item.get("checked") else "[ ]"
        lines.append(f"{idx}. {mark} {item.get('text', '')}")

    # Create the `HD Ticket` under `Strategic Project Proposal` so it lands directly on EduOSS Kanban.
    raised_by = actor_email or FRAPPE_ROLE_EMAILS.get(role, f"{role}@eduoss.local")
    res = sess.post(
        f"{FRAPPE_URL}/api/resource/HD Ticket",
        json={
            # Prefix subject with `[Cycle: ...]` capped at Frappe's 140-char title limit.
            "subject": f"[Cycle: {cycle_label}] {page_title}"[:140],
            "description": "\n".join(lines),
            "priority": priority,
            # Assign owning steward queue and Kanban-eligible project ticket type.
            "agent_group": queue,
            "ticket_type": "Strategic Project Proposal",
            "raised_by": raised_by,
        },
        # Bound Frappe REST write latency to 10 seconds.
        timeout=10,
    )
    # Extract the newly assigned Frappe ticket number and return its public Helpdesk URL.
    res.raise_for_status()
    ticket_id = str(res.json()["data"]["name"])
    return ticket_id, f"{FRAPPE_PUBLIC_ORIGIN}/helpdesk/tickets/{ticket_id}"


def _default_ai_runner(question: str, role: str) -> dict[str, object]:
    """Execute ``eduai_engine.generate_and_run_text_to_sql`` via isolated ``runpy``.

    Args:
        question: Natural-language analytics question.
        role: Verified RBAC role scoping views, prompts, and DuckDB grants.

    Returns:
        Result dictionary containing ``sql``, ``preview``, ``row_count``,
        ``model``, ``role``, and ``decider`` metadata.
    """
    # Run `eduai_engine.py` via `runpy` so edits or test monkeypatches pick up cleanly.
    mod = runpy.run_path(str(AI_MOD_PATH))
    return dict(mod["generate_and_run_text_to_sql"](question, role=role))


class _DRRQueueMetricsAdapter:
    """Expose `.qsize()` compatibility for `/healthz` and `/metrics` gauges."""

    def __init__(self, pending_fn: Callable[[], int]) -> None:
        self._pending_fn = pending_fn

    def qsize(self) -> int:
        """Return current pending EduAI job count via the injected backlog callback."""
        return self._pending_fn()


class EduAIJobQueue:
    """Fair-share DRR worker queue with per-user DDoS throttling, dedup, cancellation, and swap-aware batching."""

    def __init__(
        self,
        max_queue: int = AI_QUEUE_MAX,
        max_workers: int = AI_MAX_WORKERS,
        ttl_seconds: int = AI_JOB_TTL_SECONDS,
        runner: Callable[[str, str], dict[str, object]] | None = None,
        ledger_path: Path | None = None,
        audit_path: Path | None = None,
        max_concurrent_per_user: int | None = None,
        rpm_per_user: int | None = None,
        daily_budget_per_user: int | None = None,
        queue_wait_max_seconds: float | None = None,
        cooldown_seconds: float | None = None,
        decider_batch_runner: Callable[[str, str], dict[str, object]] | None = None,
    ) -> None:
        """Initialize the fair-share DRR worker queue and spawn background worker threads.

        Args:
            max_queue: Maximum total pending jobs before rejecting with HTTP 429.
            max_workers: Number of daemon worker threads draining the DRR queue.
            ttl_seconds: Monotonic retention window for completed/failed job records.
            runner: Optional query execution callable ``(question, role) -> result``.
            ledger_path: Optional override path for the UI history ledger file.
            audit_path: Optional override path for the hash-chained audit file.
            max_concurrent_per_user: Optional cap on concurrent queued/running jobs per owner.
            rpm_per_user: Optional sliding 60-second request rate cap per owner.
            daily_budget_per_user: Optional UTC daily query cap per owner.
            queue_wait_max_seconds: Optional max queued wait before failing with HTTP 503.
            cooldown_seconds: Optional inter-job sleep throttle for thermal/GPU pacing.
            decider_batch_runner: Optional Decider pre-check callable for single-residency batching.
        """
        # Clamp core queue capacity, worker count, and TTL bounds to positive integers.
        self.max_queue = max(1, max_queue)
        self.max_workers = max(1, max_workers)
        self.ttl_seconds = max(1, ttl_seconds)
        # Resolve per-user concurrency and per-minute rate limits from args or env defaults.
        self.max_concurrent_per_user = max(
            1,
            max_concurrent_per_user if max_concurrent_per_user is not None else int(os.getenv("EDUOSS_AI_USER_MAX_CONCURRENT", str(AI_USER_MAX_CONCURRENT))),
        )
        # Clamp sliding 60-second requests-per-minute quota to at least 1.
        self.rpm_per_user = max(
            1,
            rpm_per_user if rpm_per_user is not None else int(os.getenv("EDUOSS_AI_USER_RPM", str(AI_USER_RPM))),
        )
        # Resolve daily per-user query budget and queue wait timeout circuit breaker.
        self.daily_budget_per_user = max(
            1,
            daily_budget_per_user if daily_budget_per_user is not None else int(os.getenv("EDUOSS_AI_USER_DAILY_BUDGET", str(AI_USER_DAILY_BUDGET))),
        )
        # Clamp queue-wait circuit breaker threshold to at least 1.0 second.
        self.queue_wait_max_seconds = max(
            1.0,
            queue_wait_max_seconds if queue_wait_max_seconds is not None else float(os.getenv("EDUOSS_AI_QUEUE_WAIT_MAX_SECONDS", str(AI_QUEUE_WAIT_MAX_SECONDS))),
        )
        # Configure optional post-job cooldown sleep and execution callbacks/paths.
        self.cooldown_seconds = max(
            0.0,
            cooldown_seconds if cooldown_seconds is not None else float(os.getenv("EDUOSS_AI_COOLDOWN_SECONDS", str(AI_COOLDOWN_SECONDS))),
        )
        # Store injectable worker callbacks and optional test ledger/audit paths.
        self._runner = runner or _default_ai_runner
        self._decider_batch_runner = decider_batch_runner
        self._ledger_path = ledger_path
        self._audit_path = audit_path
        # Initialize job table, global pending order, and per-owner DRR round-robin buckets.
        self._jobs: dict[str, dict[str, object]] = {}
        self._pending_ids: list[str] = []
        self._buckets: dict[str, deque[str]] = {}
        self._bucket_order: deque[str] = deque()
        # Track sliding 60s request timestamps and UTC day counters for anti-abuse limits.
        self._user_req_times: dict[str, deque[float]] = {}
        self._user_daily_counts: dict[tuple[str, str], int] = {}
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        # Set up shutdown signal, metrics adapter, and daemon worker threads.
        self._stop_event = threading.Event()
        self._queue = _DRRQueueMetricsAdapter(self.pending_depth)
        self._workers: list[threading.Thread] = []
        # Launch daemon workers so HTTP handler threads stay non-blocking during LLM calls.
        for idx in range(self.max_workers):
            t = threading.Thread(target=self._worker_loop, name=f"eduai-worker-{idx}", daemon=True)
            t.start()
            self._workers.append(t)

    def pending_depth(self) -> int:
        """Return thread-safe count of queued EduAI requests awaiting worker dispatch."""
        with self._lock:
            return len(self._pending_ids)

    @staticmethod
    def _owner_key(role: str, user_email: str) -> str:
        norm = user_email.strip().lower()
        return f"{norm}|{role}" if norm else f"|{role}"

    @staticmethod
    def _norm_question(question: str) -> str:
        return re.sub(r"\s+", " ", question.strip().lower())

    def _evict_expired_locked(self, now_ts: float) -> None:
        """Delete finished job records older than ``ttl_seconds`` (caller holds ``_lock``).

        Args:
            now_ts: Current monotonic timestamp from ``time.monotonic()``.
        """
        # Collect expired keys first because Python forbids mutating a dict while
        # iterating over `.items()`.
        expired: list[str] = []
        for jid, rec in self._jobs.items():
            finished_at = rec.get("finished_at_mono")
            # Compare monotonic clocks so NTP wall-clock jumps never prematurely evict jobs.
            if isinstance(finished_at, (int, float)) and (now_ts - float(finished_at)) > self.ttl_seconds:
                expired.append(jid)
        for jid in expired:
            self._jobs.pop(jid, None)

    def _pop_next_drr_job_locked(self) -> str | None:
        """Pop the next job ID in Deficit Round-Robin order across owner buckets (caller holds ``_lock``).

        Returns:
            Next queued job ID, or ``None`` if all owner buckets are empty.
        """
        # Cycle through active owner buckets so no single user can monopolize worker slots.
        while self._bucket_order:
            owner = self._bucket_order[0]
            q = self._buckets.get(owner)
            # Prune empty buckets left behind by cancellations or prior pops.
            if not q:
                self._bucket_order.popleft()
                self._buckets.pop(owner, None)
                continue
            # Pop one job for this owner and rotate them to the tail if more jobs remain.
            job_id = q.popleft()
            if q:
                self._bucket_order.rotate(-1)
            else:
                # Drop owner from round-robin rotation once their bucket drains completely.
                self._bucket_order.popleft()
                self._buckets.pop(owner, None)
            # Keep the flat pending index list synchronized for queue-position reporting.
            if job_id in self._pending_ids:
                self._pending_ids.remove(job_id)
            return job_id
        return None

    def enqueue(self, role: str, question: str, user_email: str = "") -> tuple[bool, dict[str, object]]:
        """Validate quotas/dedup and enqueue an EduAI query for async DRR execution.

        Args:
            role: Verified RBAC role identifier of the requester.
            question: Natural-language analytics question to evaluate.
            user_email: Optional verified principal email used for per-user isolation and fairness.

        Returns:
            Tuple of ``(accepted, payload)`` containing job metadata on acceptance or
            error/``retry_after`` details on rejection.
        """
        # Capture monotonic clock and normalize owner/question keys outside the queue lock.
        now_mono = time.monotonic()
        norm_email = user_email.strip().lower()
        owner = self._owner_key(role, norm_email)
        # Normalize whitespace/casing for dedup and compute UTC day bucket for daily budget.
        norm_q = self._norm_question(question)
        day_key = datetime.now(UTC).strftime("%Y-%m-%d")

        # Hold condition lock across eviction, dedup, quota checks, and bucket insertion.
        with self._cond:
            self._evict_expired_locked(now_mono)

            # In-flight identical-question deduplication per (user_email, role)
            for jid, rec in self._jobs.items():
                if (
                    rec.get("owner_key") == owner
                    and rec.get("norm_question") == norm_q
                    # Only coalesce with active queued/running jobs, not stale results.
                    and rec.get("status") in {"queued", "running"}
                ):
                    # Report current 1-based queue position (0 when already running).
                    pos = (self._pending_ids.index(jid) + 1) if jid in self._pending_ids else 0
                    return True, {
                        "job_id": jid,
                        "status": rec["status"],
                        # Flag deduplication so clients can reuse the active job stream.
                        "position": pos,
                        "deduplicated": True,
                    }

            # Enforce global queue depth ceiling to bound memory and latency.
            if len(self._pending_ids) >= self.max_queue:
                return False, {
                    "error": "EduAI request queue is full; please retry shortly.",
                    # Advise short client backoff via HTTP 429 + Retry-After.
                    "retry_after": 5,
                    "http_status": int(HTTPStatus.TOO_MANY_REQUESTS),
                }

            # Count active queued/running jobs for this owner to cap per-user concurrency.
            active_for_user = sum(
                1
                for rec in self._jobs.values()
                if rec.get("owner_key") == owner and rec.get("status") in {"queued", "running"}
            )
            # Reject when owner already holds their maximum allowed concurrent slots.
            if active_for_user >= self.max_concurrent_per_user:
                return False, {
                    "error": f"Per-user concurrent AI job limit ({self.max_concurrent_per_user}) reached.",
                    # Return 3-second backoff hint alongside HTTP 429 status.
                    "retry_after": 3,
                    "http_status": int(HTTPStatus.TOO_MANY_REQUESTS),
                }

            # Prune timestamps older than 60s from the owner's sliding RPM window.
            req_hist = self._user_req_times.setdefault(owner, deque())
            while req_hist and (now_mono - req_hist[0]) >= 60.0:
                req_hist.popleft()
            # Reject bursts exceeding per-user requests-per-minute with exact Retry-After.
            if len(req_hist) >= self.rpm_per_user:
                retry_after = max(1, int(60.0 - (now_mono - req_hist[0])) + 1)
                return False, {
                    "error": f"Per-user AI rate limit ({self.rpm_per_user} req/min) exceeded.",
                    # Tell caller when the oldest timestamp expires out of the 60s window.
                    "retry_after": retry_after,
                    "http_status": int(HTTPStatus.TOO_MANY_REQUESTS),
                }

            # Enforce UTC daily query budget per owner to cap runaway LLM compute.
            budget_used = self._user_daily_counts.get((owner, day_key), 0)
            if budget_used >= self.daily_budget_per_user:
                return False, {
                    "error": f"Per-user daily AI query budget ({self.daily_budget_per_user}) exhausted.",
                    # Return 60-second backoff hint once daily quota is spent.
                    "retry_after": 60,
                    "http_status": int(HTTPStatus.TOO_MANY_REQUESTS),
                }

            # Debit RPM and daily counters now that all admission gates have passed.
            req_hist.append(now_mono)
            self._user_daily_counts[(owner, day_key)] = budget_used + 1

            # Allocate job ID and enqueue into the owner's DRR bucket.
            job_id = uuid.uuid4().hex
            self._pending_ids.append(job_id)
            # Lazily create the owner's DRR deque and register them in rotation order.
            if owner not in self._buckets:
                self._buckets[owner] = deque()
                self._bucket_order.append(owner)
            # Append to owner deque and record initial 1-based global queue position.
            self._buckets[owner].append(job_id)
            pos = len(self._pending_ids)
            self._jobs[job_id] = {
                "job_id": job_id,
                # Capture caller request ID for correlated worker logging.
                "request_id": get_request_id(),
                "role": role,
                "user_email": norm_email,
                "owner_key": owner,
                # Store normalized and raw question text for dedup and execution.
                "norm_question": norm_q,
                "question": question,
                "status": "queued",
                "stage": "Queued",
                # Record wall-clock and monotonic timestamps for TTL and circuit breaker checks.
                "position": pos,
                "created_at": datetime.now(UTC).isoformat(),
                "created_at_mono": now_mono,
                "started_at_mono": None,
                # Initialize terminal outcome slots updated by worker threads.
                "finished_at_mono": None,
                "result": None,
                "error": None,
                "safe_reformulation": "",
                # Track Decider precheck metadata, cancellation flag, and HTTP status.
                "decider": None,
                "prechecked": False,
                "cancelled": False,
                "http_status": None,
            }
            # Wake one sleeping worker thread and return HTTP 202 acceptance metadata.
            self._cond.notify()
            return True, {"job_id": job_id, "status": "queued", "position": pos}

    def get_job(self, job_id: str, caller_role: str, caller_email: str = "") -> tuple[int, dict[str, object]]:
        """Fetch status and results for an EduAI job if owned by ``(caller_role, caller_email)``.

        Args:
            job_id: Opaque hexadecimal job identifier returned by ``enqueue``.
            caller_role: Verified RBAC role of the polling caller.
            caller_email: Optional verified principal email of the polling caller.

        Returns:
            Tuple of ``(http_status, response_payload)`` enforcing strict role/user isolation.
        """
        # Capture monotonic timestamp for TTL eviction and normalize caller email.
        now_mono = time.monotonic()
        norm_caller = caller_email.strip().lower()
        with self._lock:
            self._evict_expired_locked(now_mono)
            # Return 404 for unknown or TTL-evicted jobs without leaking existence.
            rec = self._jobs.get(job_id)
            if rec is None:
                return HTTPStatus.NOT_FOUND, {"error": "Job not found or expired."}
            # Enforce strict role isolation so jobs cannot be read across personas.
            if rec["role"] != caller_role:
                return HTTPStatus.FORBIDDEN, {"error": "Forbidden: job belongs to a different role."}
            # Enforce strict principal email isolation when either side has an identity.
            owner_email = str(rec.get("user_email") or "").strip().lower()
            if (owner_email or norm_caller) and owner_email != norm_caller:
                return HTTPStatus.FORBIDDEN, {"error": "Forbidden: job belongs to a different user."}
            # Compute live 1-based queue position while queued, or 0 once started/finished.
            pos = (
                self._pending_ids.index(job_id) + 1
                if job_id in self._pending_ids and rec["status"] == "queued"
                else 0
            )
            # Derive monotonic elapsed milliseconds once the job has terminated.
            elapsed_ms: int | None = None
            finished_at = rec.get("finished_at_mono")
            created_at = rec.get("created_at_mono")
            # Only compute elapsed duration when both monotonic endpoints are numeric.
            if isinstance(finished_at, (int, float)) and isinstance(created_at, (int, float)):
                elapsed_ms = int((float(finished_at) - float(created_at)) * 1000)
            # Return sanitized client-facing job snapshot without internal lock/owner fields.
            return HTTPStatus.OK, {
                "job_id": rec["job_id"],
                "role": rec["role"],
                "status": rec["status"],
                # Include current execution stage and queue position for UI polling.
                "stage": rec["stage"],
                "position": pos,
                "result": rec["result"],
                "error": rec["error"],
                # Surface Decider telemetry, safe reformulation, and completion latency.
                "safe_reformulation": rec.get("safe_reformulation", ""),
                "decider": rec.get("decider"),
                "http_status": rec["http_status"],
                "elapsed_ms": elapsed_ms,
            }

    def cancel_job(self, job_id: str, caller_role: str, caller_email: str = "") -> tuple[int, dict[str, object]]:
        """Cancel a queued or running EduAI job owned by ``(caller_role, caller_email)``.

        Args:
            job_id: Opaque hexadecimal job identifier to cancel.
            caller_role: Verified RBAC role of the caller requesting cancellation.
            caller_email: Optional verified principal email of the caller.

        Returns:
            Tuple of ``(http_status, response_payload)`` with the resulting job status.
        """
        # Capture monotonic timestamp and normalize caller identity before locking.
        now_mono = time.monotonic()
        norm_caller = caller_email.strip().lower()
        with self._cond:
            rec = self._jobs.get(job_id)
            # Return 404 when job does not exist or has already been evicted.
            if rec is None:
                return HTTPStatus.NOT_FOUND, {"error": "Job not found or expired."}
            # Prevent cross-role or cross-user job cancellation.
            if rec["role"] != caller_role:
                return HTTPStatus.FORBIDDEN, {"error": "Forbidden: job belongs to a different role."}
            # Enforce owner email parity whenever either job or caller carries an identity.
            owner_email = str(rec.get("user_email") or "").strip().lower()
            if (owner_email or norm_caller) and owner_email != norm_caller:
                return HTTPStatus.FORBIDDEN, {"error": "Forbidden: job belongs to a different user."}
            # Treat cancellation of already-terminal jobs as idempotent success.
            if rec["status"] in {"completed", "failed", "cancelled"}:
                return HTTPStatus.OK, {"job_id": job_id, "status": rec["status"]}
            # Mark cancelled; remove queued jobs immediately so workers skip them.
            rec["cancelled"] = True
            if rec["status"] == "queued":
                owner = str(rec.get("owner_key") or "")
                # Evict job ID from the owner's DRR deque if still waiting.
                q = self._buckets.get(owner)
                if q and job_id in q:
                    q.remove(job_id)
                # Remove from global pending list and transition directly to terminal state.
                if job_id in self._pending_ids:
                    self._pending_ids.remove(job_id)
                rec["status"] = "cancelled"
                rec["stage"] = "Cancelled"
                # Record cancellation message, status code, and completion timestamp for TTL.
                rec["error"] = "Cancelled by user."
                rec["http_status"] = int(HTTPStatus.OK)
                rec["finished_at_mono"] = now_mono
            return HTTPStatus.OK, {"job_id": job_id, "status": rec["status"]}

    def _run_swap_aware_decider_batch(self) -> None:
        """Under single_residency, run queued Decider checks together while the Decider model is warm."""
        # Skip batching unless a Decider callback is wired and single-residency mode is active.
        if self._decider_batch_runner is None:
            return
        if os.getenv("EDUOSS_AI_RESIDENCY_POLICY", "single_residency").strip().lower() != "single_residency":
            return
        # Snapshot un-prechecked, non-cancelled queued jobs under the lock.
        with self._lock:
            batch = [
                (jid, str(self._jobs[jid]["question"]), str(self._jobs[jid]["role"]), str(self._jobs[jid].get("user_email") or ""))
                # Filter pending IDs to jobs not yet Decider-checked or cancelled.
                for jid in list(self._pending_ids)
                if jid in self._jobs and not self._jobs[jid].get("prechecked") and not self._jobs[jid].get("cancelled")
            ]
        # Execute Decider verdicts consecutively so Ollama keeps the guard model resident in VRAM.
        for jid, q_txt, r_txt, u_email in batch:
            try:
                verdict = self._decider_batch_runner(q_txt, r_txt)
                # Persist passing Decider verdict so the worker skips redundant guard calls.
                with self._lock:
                    if jid in self._jobs:
                        self._jobs[jid]["prechecked"] = True
                        self._jobs[jid]["decider"] = verdict
            # Handle Decider refusals raised as ValueError/DeciderBlockedError.
            except ValueError as exc:
                # Extract structured Decider refusal metadata and write an immutable audit entry.
                verdict = getattr(exc, "verdict", None)
                safe_ref = str(getattr(exc, "safe_reformulation", "") or "")
                _append_ledger(
                    {
                        # Record UTC timestamp, persona role, and principal email.
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "role": r_txt,
                        "user_email": u_email,
                        # Preserve blocked prompt text and empty SQL for governance review.
                        "question": q_txt,
                        "sql": "",
                        "row_count": 0,
                        "decider": verdict,
                        # Include safe reformulation hint and refusal reason in ledger record.
                        "safe_reformulation": safe_ref,
                        "status": f"blocked: {exc}",
                    },
                    ledger_path=self._ledger_path,
                    audit_path=self._audit_path,
                )
                # Remove blocked job from DRR queues and record terminal HTTP 400 state.
                with self._lock:
                    if jid in self._jobs:
                        if jid in self._pending_ids:
                            self._pending_ids.remove(jid)
                        # Remove job from its owner's bucket if still present.
                        owner = str(self._jobs[jid].get("owner_key") or "")
                        q = self._buckets.get(owner)
                        if q and jid in q:
                            q.remove(jid)
                        # Populate terminal blocked status, safe reformulation, and TTL clock.
                        self._jobs[jid]["status"] = "failed"
                        self._jobs[jid]["stage"] = "Blocked"
                        self._jobs[jid]["error"] = str(exc)
                        self._jobs[jid]["safe_reformulation"] = safe_ref
                        # Record Decider verdict, 400 status, and finish time for eviction.
                        self._jobs[jid]["decider"] = verdict
                        self._jobs[jid]["http_status"] = int(HTTPStatus.BAD_REQUEST)
                        self._jobs[jid]["finished_at_mono"] = time.monotonic()

    def _worker_loop(self) -> None:
        """Continuously drain DRR-scheduled EduAI jobs until shutdown is signaled."""
        while True:
            # Batch queued Decider checks while guard model is warm under single-residency.
            self._run_swap_aware_decider_batch()
            with self._cond:
                while not self._pending_ids and not self._stop_event.is_set():
                    self._cond.wait(timeout=0.1)
                # Exit cleanly once shutdown is requested and all pending work is drained.
                if self._stop_event.is_set() and not self._pending_ids:
                    return
                # Select next fair-share job ID from DRR owner buckets.
                job_id = self._pop_next_drr_job_locked()
                if job_id is None:
                    continue
                # Skip jobs that were cancelled or transitioned while waiting in queue.
                rec = self._jobs.get(job_id)
                if rec is None or rec.get("cancelled") or rec.get("status") != "queued":
                    continue
                # Measure monotonic queue wait against the backpressure circuit breaker.
                created_raw = rec.get("created_at_mono")
                created_mono = float(created_raw) if isinstance(created_raw, (int, float)) else time.monotonic()
                wait_elapsed = time.monotonic() - created_mono
                if wait_elapsed > self.queue_wait_max_seconds:
                    # Shed stale requests with 503 so slow LLM queues do not snowball.
                    rec["status"] = "failed"
                    rec["stage"] = "QueueTimeout"
                    rec["error"] = "Service busy: queued request exceeded max wait circuit breaker."
                    # Record 503 status and completion clock for TTL cleanup.
                    rec["http_status"] = int(HTTPStatus.SERVICE_UNAVAILABLE)
                    rec["finished_at_mono"] = time.monotonic()
                    continue
                # Mark job running and copy immutable inputs before releasing the lock.
                rec["status"] = "running"
                rec["stage"] = "Generating SQL & querying DuckDB"
                rec["started_at_mono"] = time.monotonic()
                role = str(rec["role"])
                # Capture email, prompt, and request ID for correlated execution outside lock.
                user_email = str(rec.get("user_email") or "")
                question = str(rec["question"])
                req_id = str(rec.get("request_id") or "")

            try:
                # Bind original HTTP request ID so worker logs correlate with the caller.
                with bound_request_id(req_id):
                    res = self._runner(question, role)
                with self._lock:
                    was_cancelled = bool(self._jobs.get(job_id, {}).get("cancelled"))
                # Discard result if the user cancelled the job while inference was in flight.
                if was_cancelled:
                    with self._lock:
                        # Transition job to terminal cancelled state if still tracked.
                        if job_id in self._jobs:
                            self._jobs[job_id]["status"] = "cancelled"
                            self._jobs[job_id]["stage"] = "Cancelled"
                            # Mark terminal cancellation metadata for client polling and TTL.
                            self._jobs[job_id]["error"] = "Cancelled by user."
                            self._jobs[job_id]["http_status"] = int(HTTPStatus.OK)
                            self._jobs[job_id]["finished_at_mono"] = time.monotonic()
                    continue
                # Persist completed query SQL and row count to hash-chained audit + UI ledger.
                _append_ledger(
                    {
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "role": role,
                        "user_email": user_email,
                        # Store natural-language question, executed SQL, and result cardinality.
                        "question": question,
                        "sql": res.get("sql", ""),
                        "row_count": res.get("row_count", 0),
                        # Record Decider verdict and completion status before passing path overrides.
                        "decider": res.get("decider"),
                        "status": "ok",
                    },
                    ledger_path=self._ledger_path,
                    audit_path=self._audit_path,
                )
                # Publish successful job result and mark monotonic completion time.
                with self._lock:
                    if job_id in self._jobs:
                        self._jobs[job_id]["status"] = "completed"
                        self._jobs[job_id]["stage"] = "Completed"
                        # Attach full result payload, Decider telemetry, and HTTP 200 status.
                        self._jobs[job_id]["result"] = res
                        self._jobs[job_id]["decider"] = res.get("decider")
                        self._jobs[job_id]["http_status"] = int(HTTPStatus.OK)
                        self._jobs[job_id]["finished_at_mono"] = time.monotonic()
            # Map upstream Ollama/network outages to HTTP 502 Bad Gateway.
            except requests.RequestException as exc:
                with self._lock:
                    if job_id in self._jobs:
                        # Transition job to terminal Failed state on upstream network error.
                        self._jobs[job_id]["status"] = "failed"
                        self._jobs[job_id]["stage"] = "Failed"
                        # Record upstream error message and finish timestamp for TTL eviction.
                        self._jobs[job_id]["error"] = str(exc)
                        self._jobs[job_id]["http_status"] = int(HTTPStatus.BAD_GATEWAY)
                        self._jobs[job_id]["finished_at_mono"] = time.monotonic()
            except (ValueError, duckdb.Error) as exc:
                # Audit governance blocks or DuckDB validation errors before marking failed.
                verdict = getattr(exc, "verdict", None)
                safe_ref = str(getattr(exc, "safe_reformulation", "") or "")
                _append_ledger(
                    {
                        # Record UTC timestamp, caller persona, and principal email.
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "role": role,
                        "user_email": user_email,
                        # Log blocked question with empty SQL for compliance audit review.
                        "question": question,
                        "sql": "",
                        "row_count": 0,
                        "decider": verdict,
                        # Preserve safe reformulation hint and failure detail.
                        "safe_reformulation": safe_ref,
                        "status": f"blocked: {exc}",
                    },
                    ledger_path=self._ledger_path,
                    audit_path=self._audit_path,
                )
                # Transition job to terminal Blocked (HTTP 400) state under lock.
                with self._lock:
                    if job_id in self._jobs:
                        self._jobs[job_id]["status"] = "failed"
                        self._jobs[job_id]["stage"] = "Blocked"
                        # Store error message, safe reformulation, and Decider verdict.
                        self._jobs[job_id]["error"] = str(exc)
                        self._jobs[job_id]["safe_reformulation"] = safe_ref
                        self._jobs[job_id]["decider"] = verdict
                        # Mark terminal HTTP 400 status and finish clock for TTL eviction.
                        self._jobs[job_id]["http_status"] = int(HTTPStatus.BAD_REQUEST)
                        self._jobs[job_id]["finished_at_mono"] = time.monotonic()
            # Apply optional inter-job cooldown pause when configured for thermal pacing.
            if self.cooldown_seconds > 0.0 and not self._stop_event.is_set():
                time.sleep(self.cooldown_seconds)

    def shutdown(self, timeout: float = 10.0) -> None:
        """Signal all worker threads to stop and join them up to ``timeout`` seconds.

        Args:
            timeout: Total wall-clock budget in seconds across all worker joins.
        """
        # Broadcast shutdown event and wake all workers blocked on the condition variable.
        self._stop_event.set()
        with self._cond:
            self._cond.notify_all()
        # Join each worker sequentially against a shared monotonic deadline.
        deadline = time.monotonic() + timeout
        for t in self._workers:
            remaining = max(0.05, deadline - time.monotonic())
            t.join(timeout=remaining)


_JOB_QUEUE: EduAIJobQueue | None = None
_JOB_QUEUE_LOCK = threading.Lock()


def get_job_queue() -> EduAIJobQueue:
    """Lazily initialize and return the process-wide ``EduAIJobQueue`` singleton.

    Returns:
        Initialized ``EduAIJobQueue`` instance shared by all HTTP handler threads.
    """
    global _JOB_QUEUE
    # Double-checked lock pattern avoids creating duplicate worker thread pools under
    # concurrent startup requests.
    with _JOB_QUEUE_LOCK:
        if _JOB_QUEUE is None:
            _JOB_QUEUE = EduAIJobQueue()
        return _JOB_QUEUE


def get_institutional_calendar_context(
    target_date: str | None = None,
    quarter_label: str | None = None,
    duckdb_path: Path | None = None,
) -> dict[str, object]:
    """Return 'Where Are We Now?' planning calendar state and overlapping events.

    Queries the Lakehouse ``sem_institutional_calendar``,
    ``fct_institutional_planning_events``, ``fct_survey_calendar_conflicts``, and
    ``sem_data_refresh_calendar`` tables in read-only DuckDB when available, and
    gracefully falls back to ``survey_calendar_guard.py`` deterministic holiday
    and survey-cooldown rules before the first dbt run.

    Args:
        target_date: Optional ISO date string (``YYYY-MM-DD``) to inspect.
        quarter_label: Optional calendar quarter string (``YYYY-QN``) when
            ``target_date`` is omitted.
        duckdb_path: Optional DuckDB file override (defaults to ``BI_DUCKDB_PATH``).

    Returns:
        Dictionary containing term/fiscal/calendar coordinates, active events,
        quarter events, upcoming events, survey cooldowns, and downtime alerts.
    """
    from datetime import date as _date
    from zoneinfo import ZoneInfo

    tz_name = os.getenv("EDUOSS_TIMEZONE", "America/New_York").strip() or "America/New_York"
    resolved_dt = datetime.now(ZoneInfo(tz_name)).date()
    # Validate ISO date format strictly before calling `date.fromisoformat` to
    # reject partial/malformed query-string inputs cleanly.
    if target_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", target_date.strip()):
        # Ignore invalid calendar dates (e.g., Feb 30) and keep `date.today()`.
        try:
            resolved_dt = _date.fromisoformat(target_date.strip())
        except ValueError:
            pass
    elif quarter_label and re.fullmatch(r"\d{4}-Q[1-4]", quarter_label.strip().upper()):
        # Anchor a quarter selection to the midpoint month of that calendar quarter.
        q_yr_s, q_num_s = quarter_label.strip().upper().split("-Q", 1)
        q_month = (int(q_num_s) - 1) * 3 + 1
        resolved_dt = _date(int(q_yr_s), q_month, 15)

    # Compute calendar quarter (1–4) and fiscal year/quarter coordinates.
    cal_q = (resolved_dt.month - 1) // 3 + 1
    cal_q_label = f"{resolved_dt.year}-Q{cal_q}"
    # Higher-ed fiscal year runs July 1 -> June 30, so July+ rolls into FY+1.
    fy_num = resolved_dt.year + 1 if resolved_dt.month >= 7 else resolved_dt.year
    # Format 2-digit FY label, fiscal quarter (`FY26-Q1`), and leap-year indicator.
    fy_label = f"FY{str(fy_num)[-2:]}"
    fy_q = ((resolved_dt.month - 7 + 12) % 12) // 3 + 1
    fy_q_label = f"{fy_label}-Q{fy_q}"
    is_leap = (resolved_dt.year % 4 == 0 and resolved_dt.year % 100 != 0) or (resolved_dt.year % 400 == 0)

    # Pre-populate deterministic baseline fields so the Portal calendar widget works
    # even before dbt materializes DuckDB models.
    summary: dict[str, object] = {
        "calendar_date": resolved_dt.isoformat(),
        "calendar_quarter_label": cal_q_label,
        "fiscal_year": fy_num,
        # Include both short FY label (`FY26`) and planning cycle code (`IP-FY26`).
        "fiscal_year_label": fy_label,
        "fiscal_quarter_label": fy_q_label,
        "planning_cycle_code": f"IP-{fy_label}",
        # Term and phase defaults represent out-of-term planned horizon until DuckDB overrides.
        "term_code": None,
        "term_phase_code": "PLANNED_HORIZON",
        "days_from_census": None,
        # Default day flags assume non-break, non-instructional until DuckDB/guard overrides.
        "is_leap_year": is_leap,
        "is_campus_break_or_closure": False,
        "is_instructional_day": False,
        # Empty event/alert arrays ensure Portal JS never dereferences undefined keys.
        "active_planning_event_count": 0,
        "active_events": [],
        "quarter_events": [],
        "upcoming_events": [],
        # Empty alert/cooldown lists also signal clean baseline when DB is unbuilt.
        "cooldown_instruments": [],
        "conflict_alerts": [],
        "planned_downtime_alerts": [],
        "source": "seed_fallback",
    }

    # Prefer DuckDB semantic/gold tables when BI snapshot exists; else use deterministic fallback.
    db_candidate = duckdb_path or BI_DUCKDB_PATH
    if db_candidate.is_file():
        # Open DuckDB with `read_only=True` so portal reads never contend for write
        # locks with Superset or dbt/Dagster pipeline runs.
        con = duckdb.connect(str(db_candidate), read_only=True)
        try:
            # Probe `information_schema.tables` before querying so partial builds
            # degrade gracefully instead of raising `CatalogException`.
            has_cal = con.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = 'main_semantic' AND table_name = 'sem_institutional_calendar'"
            ).fetchone()
            # Probe Gold planning events table independently in case only semantic/gold subset exists.
            has_ev = con.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = 'main_gold' AND table_name = 'fct_institutional_planning_events'"
            ).fetchone()
            # When the semantic calendar view exists, overwrite seed-fallback fields
            # with authoritative term, census-day delta, and cooldown columns.
            if has_cal and has_cal[0] > 0:
                # Bind `resolved_dt` as a parameterized ISO string cast to DATE
                # inside DuckDB to avoid string interpolation in SQL.
                row = con.execute(
                    """
                    SELECT term_code, term_phase_code, days_from_census, calendar_quarter_label,
                           fiscal_year, fiscal_year_label, fiscal_quarter_label, planning_cycle_code,
                           is_leap_year, is_campus_break_or_closure, is_instructional_day,
                           survey_cooldown_instruments, active_planning_event_count
                    FROM main_semantic.sem_institutional_calendar
                    WHERE calendar_date = CAST(? AS DATE)
                    LIMIT 1
                    """,
                    # Pass ISO date parameter safely via DuckDB `?` binding.
                    [resolved_dt.isoformat()],
                ).fetchone()
                # Map positional tuple columns back into typed JSON-ready keys.
                if row:
                    # Term code, phase code, census distance, calendar quarter, and fiscal year.
                    summary["term_code"] = row[0]
                    summary["term_phase_code"] = row[1]
                    summary["days_from_census"] = row[2]
                    # Copy calendar quarter label and integer fiscal year.
                    summary["calendar_quarter_label"] = row[3]
                    summary["fiscal_year"] = int(row[4])
                    # Copy fiscal/planning labels and calendar flags into summary dict.
                    summary["fiscal_year_label"] = row[5]
                    summary["fiscal_quarter_label"] = row[6]
                    summary["planning_cycle_code"] = row[7]
                    # Copy leap-year, campus-break, and instructional-day boolean flags.
                    summary["is_leap_year"] = bool(row[8])
                    summary["is_campus_break_or_closure"] = bool(row[9])
                    summary["is_instructional_day"] = bool(row[10])
                    # Cooldown instruments are stored as a pipe-delimited string in the mart.
                    summary["cooldown_instruments"] = [x.strip() for x in str(row[11] or "").split("|") if x.strip()]
                    summary["active_planning_event_count"] = int(row[12] or 0)
                    summary["source"] = "lakehouse_duckdb"
            # Populate active, full-quarter, and upcoming event lists when the Gold
            # planning-events fact table is materialized.
            if has_ev and has_ev[0] > 0:
                # Cast DATE columns to VARCHAR in DuckDB so `json.dumps` receives
                # deterministic ISO strings without driver-specific date objects.
                active_rows = con.execute(
                    """
                    SELECT DISTINCT event_id, event_category, event_name, event_owner,
                           CAST(start_date AS VARCHAR), CAST(end_date AS VARCHAR),
                           instrument_code, CAST(cooldown_end_date AS VARCHAR)
                    FROM main_gold.fct_institutional_planning_events
                    WHERE CAST(? AS DATE) BETWEEN start_date AND end_date
                    ORDER BY event_category, start_date, event_name
                    """,
                    # Bind `resolved_dt` ISO string for `BETWEEN start_date AND end_date`.
                    [resolved_dt.isoformat()],
                ).fetchall()
                # Convert raw DuckDB tuples to explicit dicts expected by Portal JS.
                summary["active_events"] = [
                    {
                        # Event ID, category pill, display title, and steward owner.
                        "event_id": r[0],
                        "event_category": r[1],
                        "event_name": r[2],
                        "event_owner": r[3],
                        # Keep stringified start/end dates and optional survey cooldown date.
                        "start_date": r[4],
                        "end_date": r[5],
                        "instrument_code": r[6],
                        "cooldown_end_date": r[7],
                    }
                    # Materialize each active-window tuple into a JSON dict.
                    for r in active_rows
                ]
                # Compute inclusive calendar quarter boundaries `[q_start, q_end]`
                # using first-day-of-next-quarter minus one day (handles leap Feb cleanly).
                q_start = _date(resolved_dt.year, (cal_q - 1) * 3 + 1, 1)
                q_end = _date(resolved_dt.year + (1 if cal_q == 4 else 0), 1 if cal_q == 4 else cal_q * 3 + 1, 1) - timedelta(days=1)
                # Interval overlap predicate (`start <= q_end AND end >= q_start`)
                # captures multi-week events that start before or end after the quarter.
                q_rows = con.execute(
                    """
                    SELECT DISTINCT event_id, event_category, event_name, event_owner,
                           CAST(start_date AS VARCHAR), CAST(end_date AS VARCHAR),
                           instrument_code, CAST(cooldown_end_date AS VARCHAR)
                    FROM main_gold.fct_institutional_planning_events
                    WHERE start_date <= CAST(? AS DATE) AND end_date >= CAST(? AS DATE)
                    ORDER BY start_date, event_category, event_name
                    """,
                    # Bind inclusive `[q_end, q_start]` boundaries for overlap query.
                    [q_end.isoformat(), q_start.isoformat()],
                ).fetchall()
                # Project each quarter-overlapping event row into JSON dict fields.
                summary["quarter_events"] = [
                    {
                        # Event ID, category pill, display title, and steward owner.
                        "event_id": r[0],
                        "event_category": r[1],
                        "event_name": r[2],
                        "event_owner": r[3],
                        # Keep stringified start/end dates and survey cooldown metadata.
                        "start_date": r[4],
                        "end_date": r[5],
                        "instrument_code": r[6],
                        "cooldown_end_date": r[7],
                    }
                    # Materialize each quarter-overlapping row into a JSON dict.
                    for r in q_rows
                ]
                # Fetch the next 6 upcoming events strictly after `resolved_dt`.
                up_rows = con.execute(
                    """
                    SELECT DISTINCT event_id, event_category, event_name, event_owner,
                           CAST(start_date AS VARCHAR), CAST(end_date AS VARCHAR),
                           instrument_code, CAST(cooldown_end_date AS VARCHAR)
                    FROM main_gold.fct_institutional_planning_events
                    WHERE start_date > CAST(? AS DATE)
                    ORDER BY start_date, event_category, event_name
                    LIMIT 6
                    """,
                    # Bind `resolved_dt` ISO string as strict lower bound on `start_date`.
                    [resolved_dt.isoformat()],
                ).fetchall()
                # Project up to 6 upcoming events into JSON-serializable dicts.
                summary["upcoming_events"] = [
                    {
                        # Event ID, category pill, display title, and steward owner.
                        "event_id": r[0],
                        "event_category": r[1],
                        "event_name": r[2],
                        "event_owner": r[3],
                        # Keep ISO string dates and optional survey cooldown window end.
                        "start_date": r[4],
                        "end_date": r[5],
                        "instrument_code": r[6],
                        "cooldown_end_date": r[7],
                    }
                    # Materialize each upcoming event tuple into a JSON dict.
                    for r in up_rows
                ]
                # Guard optional conflict mart query behind `information_schema` check.
                has_conf = con.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema = 'main_gold' AND table_name = 'fct_survey_calendar_conflicts'"
                ).fetchone()
                # Only query survey conflict alerts when the optional Gold mart exists.
                if has_conf and has_conf[0] > 0:
                    # Surface up to 3 survey blackout/overlap conflicts within the next
                    # 60 days using DuckDB `INTERVAL '60 days'` date arithmetic.
                    conf_rows = con.execute(
                        """
                        SELECT instrument_code, event_name, CAST(start_date AS VARCHAR), conflict_details
                        FROM main_gold.fct_survey_calendar_conflicts
                        WHERE conflict_count > 0
                          AND end_date >= CAST(? AS DATE)
                          AND start_date <= CAST(? AS DATE) + INTERVAL '60 days'
                        ORDER BY start_date
                        LIMIT 3
                        """,
                        # Bind `resolved_dt` twice for overlap + 60-day lookahead bounds.
                        [resolved_dt.isoformat(), resolved_dt.isoformat()],
                    ).fetchall()
                    # Map conflict tuples into structured JSON alert objects for Portal banner.
                    summary["conflict_alerts"] = [
                        {
                            # Instrument slug, conflicting event name, start date, and details.
                            "instrument_code": r[0],
                            "event_name": r[1],
                            "start_date": r[2],
                            "conflict_details": r[3],
                        }
                        # Convert each conflict tuple into a JSON alert object.
                        for r in conf_rows
                    ]
                # Surface ONLY non-routine planned downtime exceptions (never repeating daily jobs)
                has_ref = con.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema = 'main_semantic' AND table_name = 'sem_data_refresh_calendar'"
                ).fetchone()
                # Query planned maintenance windows only when the semantic refresh view exists.
                if has_ref and has_ref[0] > 0:
                    # Query the 7-day lookahead window for scheduled maintenance shutdowns.
                    dt_rows = con.execute(
                        """
                        SELECT data_element_id, CAST(calendar_date AS VARCHAR),
                               scheduled_time_local, expected_downtime_minutes, visible_roles
                        FROM main_semantic.sem_data_refresh_calendar
                        WHERE window_kind = 'PLANNED_SHUTDOWN'
                          AND is_planned_shutdown_day IS TRUE
                          AND refresh_cadence <> 'DAILY'
                          AND calendar_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) + INTERVAL '7 days'
                        ORDER BY calendar_date, scheduled_time_local
                        LIMIT 2
                        """,
                        # Bind `resolved_dt` twice for the 7-day maintenance lookahead.
                        [resolved_dt.isoformat(), resolved_dt.isoformat()],
                    ).fetchall()
                    # Format planned maintenance notices with local time and visible RBAC roles.
                    summary["planned_downtime_alerts"] = [
                        {
                            "data_element_id": r[0],
                            "calendar_date": r[1],
                            "scheduled_time_local": r[2],
                            # Cast downtime duration to integer minutes for Portal alert banner.
                            "expected_downtime_minutes": int(r[3] or 0),
                            "visible_roles": r[4],
                        }
                        for r in dt_rows
                    ]
                # Return immediately once DuckDB satisfies all calendar projections.
                return summary
        finally:
            # Always release DuckDB file handle so dbt/Dagster can reacquire write lock.
            con.close()

    # Fallback path when DuckDB is absent or unbuilt: compute events directly from
    # the deterministic calendar guard rules in `05-service-delivery-and-pm/ticketing/`.
    if SURVEY_GUARD_PATH.is_file():
        # Execute `survey_calendar_guard.py` via `runpy` to load canonical holidays,
        # census dates, and survey cooldown rules across `[year - 1, year + 1]`.
        guard_mod = runpy.run_path(str(SURVEY_GUARD_PATH))
        all_ev = guard_mod["load_planning_events_fallback"](min_year=resolved_dt.year - 1, max_year=resolved_dt.year + 1)
        # Derive inclusive ISO `[q_start, q_end]` boundaries for quarter event filtering.
        q_start = _date(resolved_dt.year, (cal_q - 1) * 3 + 1, 1).isoformat()
        q_end = (_date(resolved_dt.year + (1 if cal_q == 4 else 0), 1 if cal_q == 4 else cal_q * 3 + 1, 1) - timedelta(days=1)).isoformat()
        dt_s = resolved_dt.isoformat()
        # Accumulate active events, quarter-overlapping events, and active cooldowns in one pass.
        active_list: list[dict[str, object]] = []
        quarter_list: list[dict[str, object]] = []
        cooldown_list: list[str] = []
        # Classify each planning event into active, quarter-overlapping, and cooldown lists.
        for ev in all_ev:
            s_s, e_s = str(ev["start_date"]), str(ev["end_date"])
            # ISO `YYYY-MM-DD` strings sort lexicographically, enabling exact range checks.
            if s_s <= dt_s <= e_s:
                active_list.append(ev)
                if ev.get("event_category") == "BREAK_CLOSURE":
                    summary["is_campus_break_or_closure"] = True
            # Track survey instruments currently inside their post-survey fatigue cooldown window.
            if ev.get("cooldown_end_date") and e_s < dt_s <= str(ev["cooldown_end_date"]) and ev.get("instrument_code"):
                cooldown_list.append(str(ev["instrument_code"]))
            # Collect any event overlapping the current calendar quarter `[q_start, q_end]`.
            if s_s <= q_end and e_s >= q_start:
                quarter_list.append(ev)
        summary["active_events"] = active_list
        # Sort quarter and upcoming slices chronologically with deterministic name tie-breaking.
        summary["quarter_events"] = sorted(quarter_list, key=lambda x: (str(x["start_date"]), str(x["event_name"])))
        # Limit upcoming lookahead preview to the next 6 events strictly after `dt_s`.
        summary["upcoming_events"] = sorted(
            [ev for ev in all_ev if str(ev["start_date"]) > dt_s],
            key=lambda x: (str(x["start_date"]), str(x["event_name"])),
        )[:6]
        # Deduplicate cooldown instrument codes and populate final event count.
        summary["cooldown_instruments"] = sorted(set(cooldown_list))
        summary["active_planning_event_count"] = len(active_list)
    return summary


_MLFLOW_HEALTH_CACHE: tuple[float, bool] = (0.0, False)


def _is_mlflow_enabled() -> bool:
    """Check cached MLflow availability via ``portal_ui`` and synchronize module cache.

    Returns:
        ``True`` if MLflow tracking is reachable, else ``False``.
    """
    global _MLFLOW_HEALTH_CACHE
    # Synchronize module-level cache so tests patching `web_app._MLFLOW_HEALTH_CACHE`
    # see the same TTL state inside `portal_ui._is_mlflow_enabled()`.
    _portal_ui._MLFLOW_HEALTH_CACHE = _MLFLOW_HEALTH_CACHE
    res = _portal_ui._is_mlflow_enabled()
    _MLFLOW_HEALTH_CACHE = _portal_ui._MLFLOW_HEALTH_CACHE
    return res


def render_portal_html(
    role: str,
    eduoss_env: str | None = None,
    domain: str | None = None,
    subdomain_mode: bool = False,
) -> str:
    """Render the lightweight EduOSS Platform Landing Portal (`/` behind Caddy).

    Args:
        role: Authenticated RBAC role controlling visible service tiles.
        eduoss_env: Optional runtime environment override (``dev``, ``demo``, ``production``).
        domain: Optional host domain used in subdomain URL generation.
        subdomain_mode: Whether Caddy is routing via subdomains instead of paths.

    Returns:
        Rendered HTML document string for the Portal landing page.
    """
    # Delegate full HTML rendering to `portal_ui`, injecting live calendar state and MLflow flag.
    return _portal_ui.render_portal_html(
        # Forward caller role, optional env/domain overrides, and subdomain routing flag.
        role=role,
        eduoss_env=eduoss_env,
        domain=domain,
        subdomain_mode=subdomain_mode,
        # Pass module-level env/profile defaults so unit tests can patch `web_app` globals.
        default_env=EDUOSS_ENV,
        default_security_profile=EDUOSS_SECURITY_PROFILE,
        # Inject live DuckDB/seed calendar provider and MLflow probe boolean.
        calendar_provider=get_institutional_calendar_context,
        ml_enabled_override=_is_mlflow_enabled(),
    )


def _decode_jwt_claims_unverified(token: str) -> dict[str, object]:
    """Decode JWT payload claims without signature verification (delegates to ``sso_auth``).

    Args:
        token: Base64url-encoded JWT string injected by trusted edge proxy.

    Returns:
        Decoded JSON claims dictionary (empty dict on malformed input).
    """
    return _sso_auth.decode_jwt_claims_unverified(token)


def verify_mfa_claims(
    headers: object,
    *,
    require_mfa: bool | None = None,
    allowed_acr: set[str] | frozenset[str] | None = None,
    allowed_amr: set[str] | frozenset[str] | None = None,
) -> tuple[bool, str]:
    """Enforce explicit ``acr``/``amr`` MFA claim checks on verified proxy headers/JWTs.

    Args:
        headers: HTTP request headers mapping containing edge-verified OIDC assertions.
        require_mfa: Optional boolean override for MFA enforcement.
        allowed_acr: Optional whitelist of accepted Authentication Context Class Refs.
        allowed_amr: Optional whitelist of accepted Authentication Methods Refs.

    Returns:
        Tuple ``(allowed, reason_if_denied)``.
    """
    # Delegate OIDC `acr`/`amr` claim inspection to `sso_auth` using active env defaults.
    return _sso_auth.verify_mfa_claims(
        headers,
        default_env=EDUOSS_ENV,
        default_security_profile=EDUOSS_SECURITY_PROFILE,
        # Forward optional test overrides for MFA flag and accepted ACR/AMR sets.
        require_mfa=require_mfa,
        allowed_acr=allowed_acr,
        allowed_amr=allowed_amr,
    )


def render_prometheus_metrics() -> str:
    """Render read-only Prometheus gauges for queue depth, BI readiness, and audit health.

    Emits standard Prometheus text exposition format (``# HELP``, ``# TYPE``,
    gauge sample lines) without requiring external ``prometheus_client`` runtime state.

    Returns:
        Newline-terminated Prometheus exposition payload string.
    """
    q = get_job_queue()
    bi_ready = 1 if BI_DUCKDB_PATH.is_file() else 0
    # Hold `LEDGER_LOCK` while verifying the SHA-256 chain so concurrent writes
    # cannot trigger a false-positive mid-append audit failure.
    with LEDGER_LOCK:
        ok_chain, chain_entries = verify_audit_chain(AUDIT_PATH)
    # Default to -1.0 when no backup heartbeat JSON exists (alerts distinguish missing vs stale).
    backup_age_hours = -1.0
    backup_dir = Path(__file__).resolve().parents[2] / "data" / "audit" / "backup_heartbeats"
    if backup_dir.is_dir():
        stamps = sorted(backup_dir.glob("*.json"))
        # Read newest backup timestamp file mtime if at least one heartbeat exists.
        if stamps:
            # Measure age from the newest heartbeat file's mtime in fractional hours.
            backup_age_hours = round(max(0.0, (time.time() - stamps[-1].stat().st_mtime) / 3600.0), 3)
    # Format metrics in Prometheus v0.0.4 text exposition format (`# HELP`, `# TYPE`, value).
    lines = [
        "# HELP eduoss_ai_queue_depth Current queued EduAI Text-to-SQL requests",
        "# TYPE eduoss_ai_queue_depth gauge",
        f"eduoss_ai_queue_depth {q._queue.qsize()}",
        # Report static queue cap alongside current depth for utilization ratio queries.
        "# HELP eduoss_ai_queue_capacity Configured maximum EduAI FIFO queue size",
        "# TYPE eduoss_ai_queue_capacity gauge",
        f"eduoss_ai_queue_capacity {q.max_queue}",
        # Report BI DuckDB availability (1=ready, 0=missing) for readiness alerts.
        "# HELP eduoss_bi_db_ready Whether L1/L2 BI DuckDB snapshot exists on disk (1=ready, 0=missing)",
        "# TYPE eduoss_bi_db_ready gauge",
        f"eduoss_bi_db_ready {bi_ready}",
        # Report 1 when the entire SHA-256 audit log chain validates without tampering.
        "# HELP eduoss_audit_chain_valid Whether EduAI SHA-256 audit log chain verifies cleanly (1=valid, 0=invalid)",
        "# TYPE eduoss_audit_chain_valid gauge",
        f"eduoss_audit_chain_valid {1 if ok_chain else 0}",
        # Surface audit chain entry count and latest backup heartbeat age for SLO monitoring.
        "# HELP eduoss_audit_chain_entries Total entries verified in EduAI SHA-256 audit ledger",
        "# TYPE eduoss_audit_chain_entries gauge",
        f"eduoss_audit_chain_entries {chain_entries}",
        # Emit latest backup heartbeat age (-1 when no backup heartbeat has run yet).
        "# HELP eduoss_backup_latest_age_hours Latest recorded backup heartbeat age in hours (-1 if unavailable)",
        "# TYPE eduoss_backup_latest_age_hours gauge",
        f"eduoss_backup_latest_age_hours {backup_age_hours}",
    ]
    return "\n".join(lines) + "\n"


class AssistantHandler(BaseHTTPRequestHandler):
    r"""HTTP handler for the interactive Self-Service IR Assistant Chat UI."""

    def _bind_request_id(self) -> str:
        """Sanitize and bind the incoming ``X-Request-ID`` header to thread-local context.

        Returns:
            Sanitized or freshly generated request correlation identifier.
        """
        # Propagate proxy request IDs while sanitizing untrusted header characters.
        req_id = sanitize_request_id(self.headers.get("X-Request-ID"))
        set_request_id(req_id)
        return req_id

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """Write an HTTP response with sanitized headers and request-ID propagation.

        Args:
            body: Raw encoded response payload bytes.
            content_type: MIME type header value.
            status: HTTP status code to send.
            extra_headers: Optional additional response headers to sanitize and emit.
        """
        # Emit status line and core framing headers with CRLF injection protection.
        self.send_response(status)
        self.send_header("Content-Type", sanitize_header_value(content_type))
        self.send_header("Content-Length", str(len(body)))
        # Echo request correlation ID when bound for end-to-end log tracing.
        req_id = get_request_id()
        if req_id:
            self.send_header("X-Request-ID", sanitize_header_value(req_id))
        # Sanitize any caller-supplied response headers before writing them to the wire.
        if extra_headers:
            for k, v in extra_headers.items():
                pair = sanitize_header_pair(k, v)
                # Skip headers rejected by CRLF/character sanitization.
                if pair is not None:
                    self.send_header(pair[0], pair[1])
        # Finalize header section and stream response payload.
        self.end_headers()
        self.wfile.write(body)

    def _resolve_role(self) -> str:
        """Resolve the caller's EduAI RBAC role from trusted OIDC proxy headers.

        Returns:
            Canonical EduAI role string, or ``""`` when unauthenticated in standup mode.
        """
        # Role is enforced server-side from verified IdP/proxy assertions or server config, never user-selectable.
        groups_hdr = self.headers.get("X-Auth-Request-Groups", "").strip()
        if groups_hdr:
            group_map = _load_oidc_group_role_map()
            # Match first recognized OIDC group assertion against dynamic role lookup.
            for grp in [g.strip().lower() for g in re.split(r"[\s,]+", groups_hdr) if g.strip()]:
                if grp in group_map:
                    return group_map[grp]
        # Fall back to exact IdP username/email identity mapping when group header is absent.
        for hdr_name in ("X-Auth-Request-Preferred-Username", "X-Auth-Request-Email"):
            ident = self.headers.get(hdr_name, "").strip().lower()
            if ident and ident in OIDC_IDENTITY_ROLE_MAP:
                return OIDC_IDENTITY_ROLE_MAP[ident]
        # Fail closed in standup/production mode rather than trusting dev role headers.
        if self._is_standup_mode():
            return ""
        # Allow explicit dev/demo header override only when validated against `ALLOWED_ROLES`.
        hdr_role = self.headers.get("X-Eduoss-Role", "").strip()
        if hdr_role in ALLOWED_ROLES:
            return hdr_role
        return DEFAULT_ROLE

    def _is_standup_mode(self) -> bool:
        """Return ``True`` when running in ``production`` or ``standup`` security profile."""
        active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
        sec_prof = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if active_env == "production" else EDUOSS_SECURITY_PROFILE).strip().lower()
        return active_env == "production" or sec_prof == "standup"

    def _resolve_user_email(self) -> str:
        """Extract the verified caller email/username from OAuth2 proxy headers.

        Returns:
            Lowercased principal identifier, or ``""`` when no identity header is present.
        """
        # Prefer verified email, falling back to preferred username or subject user header.
        for hdr_name in ("X-Auth-Request-Email", "X-Auth-Request-Preferred-Username", "X-Auth-Request-User"):
            ident = self.headers.get(hdr_name, "").strip().lower()
            if ident:
                return ident
        # Return empty string when running anonymously in local dev/demo mode.
        return ""

    def do_GET(self) -> None:
        """Serve health/metrics probes, SSO demo bridges, Portal HTML, Cookbook APIs, and EduAI UI."""
        # Bind request ID and strip query string for route matching.
        self._bind_request_id()
        clean_path = self.path.split("?", 1)[0]
        # Expose unauthenticated readiness probe for container healthchecks.
        if clean_path == "/healthz":
            bi_path = Path(__file__).resolve().parents[2] / "data" / "bi" / "university_lakehouse_bi.duckdb"
            q = get_job_queue()
            # Assemble readiness status JSON reporting BI snapshot and DRR depth.
            health_payload = {
                "status": "ok",
                # Report service name, BI snapshot availability, and live DRR queue depth.
                "service": "eduai",
                "bi_db_ready": bi_path.is_file(),
                "queue_depth": q._queue.qsize(),
            }
            # Stream newline-delimited health JSON response.
            self._send_bytes((json.dumps(health_payload) + "\n").encode("utf-8"), "application/json")
            return
        # Serve Prometheus text exposition metrics for observability scraping.
        if clean_path == "/metrics":
            self._send_bytes(render_prometheus_metrics().encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
            return
        # Enforce MFA claims on all authenticated user-facing routes.
        mfa_ok, mfa_reason = verify_mfa_claims(self.headers)
        if not mfa_ok:
            # Deny missing MFA assertions with 403 Forbidden JSON.
            self._send_bytes(
                json.dumps({"error": mfa_reason}).encode("utf-8"),
                "application/json",
                # Return HTTP 403 and abort route dispatch.
                HTTPStatus.FORBIDDEN,
            )
            return
        # Resolve server-side RBAC role and fail closed when identity assertions are missing.
        role = self._resolve_role()
        if not role:
            # Deny unauthenticated callers with 403 Forbidden JSON.
            self._send_bytes(
                b'{"error":"Missing verified OIDC identity or group assertion."}',
                "application/json",
                # Return HTTP 403 when verified OIDC headers are missing.
                HTTPStatus.FORBIDDEN,
            )
            return
        # Handle demo/dev Frappe Helpdesk SSO cookie bridge with open-redirect protection.
        if clean_path in {"/sso/frappe", "/sso/frappe/"}:
            from urllib.parse import parse_qs, urlparse

            # Sanitize requested redirect path against an allowlist of local Frappe routes.
            active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
            qs = parse_qs(urlparse(self.path).query)
            raw_rd = (qs.get("rd") or ["/helpdesk"])[0].replace("\r", "").replace("\n", "")
            # Reject scheme-relative or external redirect targets; allow only local Helpdesk/App paths.
            safe_match = re.fullmatch(r"/(?:helpdesk|app|kanban)(?:/[A-Za-z0-9._~/% -]*)?", raw_rd)
            target_rd = safe_match.group(0).replace(" ", "%20") if (safe_match and not raw_rd.startswith("//")) else "/helpdesk"
            # Disable password-based demo SSO bridge entirely in standup/production profiles.
            if self._is_standup_mode() or active_env not in {"demo", "dev"}:
                # Return HTTP 404 in standup/production so demo bridges are unreachable.
                self._send_bytes(
                    b'{"error":"Demo SSO password bridge is disabled in standup/production; use native OIDC login."}',
                    "application/json",
                    # Hide demo Frappe bridge with 404 Not Found.
                    HTTPStatus.NOT_FOUND,
                )
                return
            # Map EduOSS demo RBAC personas to seeded Frappe Helpdesk credentials.
            fr_creds = {
                "admin": ("admin@eduoss.local", os.getenv("FRAPPE_PASSWORD", "admin")),
                "ir_analyst_user": ("ir_analyst@eduoss.local", os.getenv("FRAPPE_DEMO_PASSWORD", "analyst")),
                # Fall back to provost/dean demo credentials for leadership personas.
                "provost_user": ("provost_user@eduoss.local", os.getenv("FRAPPE_PROVOST_PASSWORD", "provost")),
                "dean_eng_user": ("dean_eng_user@eduoss.local", os.getenv("FRAPPE_DEAN_PASSWORD", "deaneng")),
            }
            usr, pwd = fr_creds.get(role, fr_creds["provost_user"])
            # Exchange demo credentials with Frappe login endpoint and capture session cookies.
            set_cookies: list[str] = []
            try:
                fr_sess = requests.Session()
                fr_res = fr_sess.post(f"{FRAPPE_URL}/api/method/login", data={"usr": usr, "pwd": pwd}, timeout=10)
                # Copy Frappe session cookies with `SameSite=Lax` for browser redirect.
                if fr_res.ok:
                    for c in fr_sess.cookies:
                        set_cookies.append(f"{c.name}={c.value}; Path=/; SameSite=Lax")
            except requests.RequestException:
                # Fall back to redirecting the browser to Frappe's login screen on outage.
                pass
            # Forward acquired session cookies and redirect to sanitized Helpdesk target.
            self.send_response(HTTPStatus.FOUND)
            for sc in set_cookies:
                self.send_header("Set-Cookie", sanitize_header_value(sc))
            # Redirect to `/login` if cookie acquisition failed, else to sanitized local path.
            safe_location = "/login" if not set_cookies else (
                "/helpdesk" if ("\r" in target_rd or "\n" in target_rd) else sanitize_header_value(target_rd)
            )
            # Emit Location header and close redirect response.
            self.send_header("Location", safe_location)
            self.end_headers()
            return
        # Handle demo/dev OpenMetadata admin token bridge (strictly disabled in standup/prod).
        if clean_path in {"/sso/openmetadata", "/sso/openmetadata/"}:
            import base64

            # Disable password-based OpenMetadata demo bridge in standup/production.
            active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
            if self._is_standup_mode() or active_env not in {"demo", "dev"}:
                # Return 404 JSON instructing operators to use native OIDC login.
                self._send_bytes(
                    b'{"error":"Demo SSO password bridge is disabled in standup/production; use native OIDC login."}',
                    "application/json",
                    # Hide demo OpenMetadata bridge with 404 Not Found.
                    HTTPStatus.NOT_FOUND,
                )
                return
            # Restrict catalog entry to authorized governance roles; only admin auto-signs in.
            if role not in {"admin", "ir_analyst_user", "provost_user"}:
                self.send_response(HTTPStatus.FORBIDDEN)
                self.end_headers()
                return
            # Send non-admin personas to OpenMetadata's native sign-in page.
            if role != "admin":
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", "/signin")
                # Finalize redirect without issuing admin tokens.
                self.end_headers()
                return
            # Base64-encode OpenMetadata admin password as required by its v1 login API.
            om_pw = get_secret("OM_ADMIN_PASSWORD", "") or get_secret("OPENMETADATA_ADMIN_PASSWORD", "admin")
            pw_b64 = base64.b64encode(om_pw.encode("utf-8")).decode()
            try:
                # Probe candidate default admin emails across OpenMetadata versions.
                om_res = None
                for om_email in ("admin@open-metadata.org", "admin@localhost", "admin@eduoss.local"):
                    # Submit base64-encoded password against OpenMetadata v1 login endpoint.
                    cand = requests.post(
                        f"{OPENMETADATA_URL}/api/v1/users/login",
                        json={"email": om_email, "password": pw_b64},
                        timeout=10,
                    )
                    # Stop probing once a valid login response is obtained.
                    om_res = cand
                    if cand.ok:
                        break
                assert om_res is not None
                # Raise on non-2xx login failure and serialize session tokens for browser storage.
                om_res.raise_for_status()
                tokens = om_res.json()
                state_json = json.dumps(
                    {
                        "state": {
                            # Store JWT access and refresh tokens in OpenMetadata's expected schema.
                            "oidcIdToken": str(tokens.get("accessToken", "")),
                            "refreshTokenKey": str(tokens.get("refreshToken", "")),
                        },
                        "version": 0,
                    }
                )
                # Render minimal HTML trampoline that hydrates `localStorage` and redirects.
                bridge_html = (
                    "<!doctype html><html><head><meta charset='utf-8'></head><body>"
                    "<script>try{localStorage.setItem('om-session',"
                    # JSON-encode session state safely before injecting into inline script.
                    + json.dumps(state_json)
                    + ");}catch(e){}window.location.replace('/my-data');</script>"
                    "</body></html>"
                )
                # Deliver HTML bridge page to complete demo login.
                self._send_bytes(bridge_html.encode("utf-8"), "text/html; charset=utf-8")
                return
            except requests.RequestException:
                # Redirect gracefully to OpenMetadata sign-in when backend is unreachable.
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", "/signin")
                self.end_headers()
                return
        # Render the unified EduOSS Portal landing page tailored to caller role and routing mode.
        if clean_path in {"/portal", "/portal/"}:
            portal_mode = self.headers.get("X-Eduoss-Portal-Mode", "").strip().lower()
            portal_domain = self.headers.get("X-Eduoss-Domain", "").strip() or None
            portal_html = render_portal_html(
                # Select subdomain vs. path-prefix URL generation from Traefik proxy headers.
                role=role,
                domain=portal_domain,
                subdomain_mode=(portal_mode == "subdomains"),
            )
            # Send rendered Portal HTML document with UTF-8 content type.
            self._send_bytes(portal_html.encode("utf-8"), "text/html; charset=utf-8")
            return
        # Return caller-isolated EduAI query history and dynamic starter prompts.
        if clean_path == "/api/history":
            user_email = self._resolve_user_email()
            payload = {"entries": _read_ledger(20, role=role, user_email=user_email or None), "starters": _top_starters(role=role)}
            # Stream JSON history entries and role-scoped starter prompts.
            self._send_bytes(json.dumps(payload).encode("utf-8"), "application/json")
            return
        # Return institutional academic/survey calendar context for optional date or quarter.
        if clean_path == "/api/calendar":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            # Extract optional `date` and `quarter` query parameters for calendar lookup.
            qs = parse_qs(_urlparse(self.path).query)
            dt_arg = (qs.get("date") or [None])[0]
            q_arg = (qs.get("quarter") or [None])[0]
            # Query DuckDB calendar context and return ISO-stringified JSON payload.
            cal_payload = get_institutional_calendar_context(target_date=dt_arg, quarter_label=q_arg)
            self._send_bytes(json.dumps(cal_payload, default=str).encode("utf-8"), "application/json")
            return
        # Expose Cookbook CMS session permissions and tab slot availability.
        if clean_path == "/cookbook-api/session":
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            tabs_info = build_mod["get_cookbook_tab_summary"]()
            # Emit caller role, edit capability flag, and current tab slot counts.
            self._send_bytes(
                json.dumps({"role": role, "can_edit": role in COOKBOOK_EDIT_ROLES, **tabs_info}).encode("utf-8"),
                "application/json",
            )
            return
        # Return per-page edit lock state, subtle page/section dates, and active cycle runs.
        if clean_path == "/cookbook-api/lock":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            # Resolve target page path and caller email for lock ownership checks.
            qs = parse_qs(_urlparse(self.path).query)
            rel_path = (qs.get("path") or [""])[0].strip()
            actor = self._resolve_user_email() or role
            source_file = self._resolve_cookbook_target(rel_path) if rel_path else None
            # Mask lock-holder email for read-only viewers while exposing full status to editors.
            status_obj = _cookbook_lock_status(
                rel_path,
                actor,
                # Restrict lock-holder identity strictly to Cookbook editor roles.
                include_actor=(role in COOKBOOK_EDIT_ROLES),
                source_file=source_file,
            )
            # Return serialized lock & metadata payload to the Cookbook banner.
            self._send_bytes(json.dumps(status_obj).encode("utf-8"), "application/json")
            return
        # Return verified hash-chained Cookbook edit & cycle-run audit events (Admin/IR Analyst only).
        if clean_path == "/cookbook-api/audit":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            # Enforce editor RBAC before disclosing audit trail rows.
            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook audit log requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            # Parse optional resource/office filters and bounded result limit from query string.
            qs = parse_qs(_urlparse(self.path).query)
            rel_path = (qs.get("path") or [""])[0].strip() or None
            office_id = (qs.get("office") or [""])[0].strip().lower() or None
            # Coerce optional `?limit=` parameter safely, defaulting to 50 recent rows.
            try:
                limit = int((qs.get("limit") or ["50"])[0])
            except ValueError:
                limit = 50
            # Query recent audit events and verify full SHA-256/SHA-384 chain integrity live.
            events = COOKBOOK_STORE.list_audit_events(rel_path, office_id=office_id, limit=limit)
            chain_ok, total_events = COOKBOOK_STORE.verify_chain()
            # Return verified audit records alongside live chain-integrity summary.
            self._send_bytes(
                json.dumps({"events": events, "chain_valid": chain_ok, "total_events": total_events}).encode("utf-8"),
                "application/json",
            )
            return
        # Return recent Cookbook SOP cycle runs and default active planning cycle label.
        if clean_path == "/cookbook-api/cycle-runs":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            # Resolve optional page filter and compute default planning cycle from calendar context.
            qs = parse_qs(_urlparse(self.path).query)
            rel_path = (qs.get("path") or [""])[0].strip() or None
            cal = get_institutional_calendar_context()
            default_cycle = str(cal.get("planning_cycle_code") or cal.get("fiscal_year_label") or datetime.now(UTC).strftime("%Y"))
            # Query stored cycle runs and return them alongside the EduOSS Kanban shortcut URL.
            runs = COOKBOOK_STORE.list_cycle_runs(rel_path, limit=20)
            self._send_bytes(
                json.dumps(
                    {
                        # Include target page path, active planning cycle default, and Kanban URL.
                        "path": rel_path or "",
                        "default_cycle": default_cycle,
                        "kanban_url": f"{FRAPPE_PUBLIC_ORIGIN}/kanban/",
                        # Attach recent per-cycle Frappe/Kanban execution records.
                        "runs": runs,
                    }
                ).encode("utf-8"),
                # Respond with JSON content type for Cookbook header pill hydration.
                "application/json",
            )
            return
        # Fetch raw Markdown source for an editable Cookbook page (Admin/IR Analyst only).
        if clean_path == "/cookbook-api/page":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            # Enforce Cookbook CMS editor RBAC before reading source files.
            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook editing requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            # Parse requested relative Markdown path from query string.
            qs = parse_qs(_urlparse(self.path).query)
            rel_path = (qs.get("path") or [""])[0].strip()
            # Reject page load with HTTP 423 Locked when another editor holds an active edit lease.
            actor = self._resolve_user_email() or role
            lock_st = _cookbook_lock_status(rel_path, actor)
            if lock_st["locked"] and not lock_st["is_mine"]:
                # Return HTTP 423 with lock holder details so the UI can show read-only countdown.
                self._send_bytes(
                    json.dumps({**lock_st, "error": f"Page is currently locked by {lock_st['holder']}."}).encode("utf-8"),
                    "application/json",
                    # Signal write contention via HTTP 423 Locked.
                    HTTPStatus.LOCKED,
                )
                return
            # Verify requested page is on the editable allowlist before resolving filesystem path.
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            editable = set(build_mod["get_editable_cookbook_pages"]())
            # Reject generated or non-editable pages with HTTP 400.
            if rel_path not in editable:
                self._send_bytes(b'{"error":"Page is generated or not editable."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            # Confirm resolved path remains confined under `COOKBOOK_SOURCE_DIR` and exists.
            target = (COOKBOOK_SOURCE_DIR / rel_path).resolve()
            if not str(target).startswith(str(COOKBOOK_SOURCE_DIR.resolve())) or not target.is_file():
                self._send_bytes(b'{"error":"Cookbook source page not found."}', "application/json", HTTPStatus.NOT_FOUND)
                return
            # Return page Markdown and flag whether it can be reset to generated defaults.
            generated_pages = set(build_mod.get("GENERATED_COOKBOOK_PAGES", ()))
            self._send_bytes(
                json.dumps(
                    {
                        # Include relative path, UTF-8 Markdown content, and resettable flag.
                        "path": rel_path,
                        "content": target.read_text(encoding="utf-8"),
                        "is_generated": rel_path in generated_pages,
                    }
                ).encode("utf-8"),
                # Deliver Cookbook page payload as JSON.
                "application/json",
            )
            return
        # Poll status and results for an asynchronous EduAI job owned by this caller.
        if clean_path.startswith("/api/jobs/"):
            job_id = clean_path.split("/api/jobs/", 1)[1].strip("/")
            user_email = self._resolve_user_email()
            # Fetch job state with strict caller role/email ownership enforcement.
            status, job_payload = get_job_queue().get_job(job_id, caller_role=role, caller_email=user_email)
            self._send_bytes(json.dumps(job_payload, default=str).encode("utf-8"), "application/json", status)
            return
        # Default GET route renders the interactive EduAI Assistant chat SPA with role starters.
        rendered = (
            HTML_PAGE.replace("__ACTIVE_ROLE__", role)
            .replace("__STARTERS_JSON__", json.dumps(_top_starters(role=role)))
        )
        self._send_bytes(rendered.encode("utf-8"), "text/html; charset=utf-8")

    def _parse_json_post_payload(self) -> dict[str, object] | None:
        """Read, bound-check, and parse a JSON object POST request body.

        Returns:
            Parsed JSON object dict, or ``None`` after sending a ``400 Bad Request`` response.
        """
        # Parse and validate Content-Length header against 2 MiB payload cap.
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_bytes(b'{"error":"Invalid Content-Length header."}', "application/json", HTTPStatus.BAD_REQUEST)
            return None
        # Reject negative or oversized (>2 MiB) request bodies.
        if length < 0 or length > 2 * 1024 * 1024:
            self._send_bytes(b'{"error":"Request payload out of bounds."}', "application/json", HTTPStatus.BAD_REQUEST)
            return None
        # Decode UTF-8 JSON body and enforce object root type.
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_bytes(b'{"error":"Malformed JSON request body."}', "application/json", HTTPStatus.BAD_REQUEST)
            return None
        # Reject non-dict JSON payloads (arrays, primitives) cleanly.
        if not isinstance(payload, dict):
            self._send_bytes(b'{"error":"JSON request body must be an object."}', "application/json", HTTPStatus.BAD_REQUEST)
            return None
        return payload

    def _require_cookbook_editor(self, role: str, message: str) -> bool:
        """Verify caller holds Cookbook edit RBAC privileges, else respond ``403``.

        Args:
            role: Verified caller role string.
            message: Human-readable 403 error message on denial.

        Returns:
            ``True`` when ``role`` is in ``COOKBOOK_EDIT_ROLES``, else ``False``.
        """
        if role in COOKBOOK_EDIT_ROLES:
            return True
        self._send_bytes(json.dumps({"error": message}).encode("utf-8"), "application/json", HTTPStatus.FORBIDDEN)
        return False

    @staticmethod
    def _resolve_cookbook_target(rel_path: str) -> Path | None:
        """Resolve ``rel_path`` inside ``COOKBOOK_SOURCE_DIR``, rejecting path traversal.

        Args:
            rel_path: Relative Cookbook Markdown/folder path from POST payload.

        Returns:
            Resolved ``Path`` strictly beneath ``COOKBOOK_SOURCE_DIR``, or ``None``.
        """
        # Reject empty strings or paths escaping `COOKBOOK_SOURCE_DIR`.
        if not rel_path:
            return None
        root_resolved = COOKBOOK_SOURCE_DIR.resolve()
        # Normalize target path and assert containment beneath `COOKBOOK_SOURCE_DIR`.
        target = (COOKBOOK_SOURCE_DIR / rel_path).resolve()
        if not target.is_relative_to(root_resolved) or target == root_resolved:
            return None
        return target

    def _handle_cookbook_create_tab(self, role: str, payload: dict[str, object]) -> None:
        """Create a custom Cookbook navigation tab and starter Markdown index page.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``title``.
        """
        # Enforce Cookbook editor RBAC and normalize requested tab title.
        if not self._require_cookbook_editor(role, "Cookbook tab creation requires Admin or IR Analyst role."):
            return
        title = re.sub(r"\s+", " ", str(payload.get("title", "")).strip())
        # Load Cookbook builder limits for max title length and tab slot cap.
        build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
        max_len = int(build_mod["MAX_TAB_TITLE_LEN"])
        max_tabs = int(build_mod["MAX_TAB_SLOTS"])
        # Validate non-empty title length against Cookbook tab constraints.
        if not title or len(title) > max_len:
            self._send_bytes(
                json.dumps({"error": f"Tab title must be 1-{max_len} characters."}).encode("utf-8"),
                # Return HTTP 400 so browser editor highlights title bounds.
                "application/json",
                HTTPStatus.BAD_REQUEST,
            )
            return
        # Derive URL-safe tab slug and verify path containment under `COOKBOOK_SOURCE_DIR`.
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "custom-tab"
        rel_path = f"{slug}/index.md"
        target = self._resolve_cookbook_target(rel_path)
        # Reject escaping paths before locking `_custom_tabs.json`.
        if target is None:
            self._send_bytes(b'{"error":"Invalid cookbook tab path."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Serialize tab manifest mutation and Zensical site rebuild under `COOKBOOK_EDIT_LOCK`.
        with COOKBOOK_EDIT_LOCK:
            tabs_summary = build_mod["get_cookbook_tab_summary"]()
            # Reject tab creation once `MAX_TAB_SLOTS` top-bar slots are full.
            if int(tabs_summary["tab_count"]) >= max_tabs:
                self._send_bytes(
                    json.dumps({"error": f"Maximum of {max_tabs} Cookbook tab slots reached."}).encode("utf-8"),
                    # Return HTTP 400 when header navigation slots are exhausted.
                    "application/json",
                    HTTPStatus.BAD_REQUEST,
                )
                return
            # Load `_custom_tabs.json` and reject duplicate built-in or custom slugs.
            tabs_file = COOKBOOK_SOURCE_DIR / "_custom_tabs.json"
            existing_raw = json.loads(tabs_file.read_text(encoding="utf-8")) if tabs_file.is_file() else []
            tab_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
            # Prevent slug collision against built-in sections or existing custom tabs.
            if slug in build_mod["ALLOWED_CUSTOM_SECTIONS"] or any(x.get("slug") == slug for x in tab_list):
                self._send_bytes(b'{"error":"A Cookbook tab with that name already exists."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            # Append new custom tab entry (with optional `owner_office` desk binding), scaffold `index.md`, and rebuild.
            owner_office = str(payload.get("owner_office", "")).strip().lower()
            tab_entry: dict[str, str] = {"slug": slug, "title": title, "path": rel_path}
            if owner_office:
                tab_entry["owner_office"] = owner_office
            # Persist updated custom-tab manifest to disk.
            tab_list.append(tab_entry)
            tabs_file.parent.mkdir(parents=True, exist_ok=True)
            tabs_file.write_text(json.dumps(tab_list, indent=2) + "\n", encoding="utf-8")
            # Scaffold initial tab landing Markdown if absent before triggering Zensical build.
            initial_md = f"# {title}\n\n## Overview\n\nAdd certified recipes, governance rules, or runbooks for **{title}** here.\n"
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(initial_md, encoding="utf-8")
            # Rebuild static Cookbook bundle so the new navigation tab is published immediately.
            build_mod["main"]()
            # Record both tab creation and initial index-page creation inside the hash-chained audit DB.
            actor = self._resolve_user_email() or role
            COOKBOOK_STORE.record_mutation(
                # Identify custom tab resource and creation verb.
                "tab",
                slug,
                "create_tab",
                # Record actor identity, optional office desk, and display title.
                actor,
                role,
                office_id=owner_office,
                # Capture tab title and human-readable audit summary.
                title=title,
                summary=f"Created Cookbook tab '{title}'",
            )
            # Record the newly created tab landing page so timestamps and section hashes initialize immediately.
            COOKBOOK_STORE.record_mutation(
                "page",
                rel_path,
                "create",
                # Bind page entry to its parent tab slug and optional owning office desk.
                actor,
                role,
                parent_key=slug,
                office_id=owner_office,
                # Store initial title and Markdown content for per-section SHA-256 tracking.
                title=title,
                content=target.read_text(encoding="utf-8"),
                # Annotate creation event with tab index path.
                summary=f"Created tab index page '{rel_path}'",
            )
        # Emit structured audit log and return the newly created tab URL.
        log_event(LOGGER, logging.INFO, "Cookbook tab created", slug=slug, path=rel_path, role=role)
        self._send_bytes(
            json.dumps({"status": "created", "slug": slug, "path": rel_path, "url": f"/cookbook/{slug}/"}).encode("utf-8"),
            "application/json",
        )

    def _handle_cookbook_create_page(self, role: str, payload: dict[str, object]) -> None:
        """Create a custom Cookbook Markdown page inside an allowed section.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``section`` and ``title``.
        """
        # Enforce Cookbook editor RBAC and validate target section + page title.
        if not self._require_cookbook_editor(role, "Cookbook page creation requires Admin or IR Analyst role."):
            return
        sec = str(payload.get("section", "")).strip().lower()
        title = re.sub(r"\s+", " ", str(payload.get("title", "")).strip())
        # Resolve permitted Cookbook section slugs before validating section input.
        build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
        allowed_sections = build_mod["get_allowed_sections"]()
        # Reject unknown sections or blank titles before computing file path.
        if sec not in allowed_sections or not title:
            self._send_bytes(b'{"error":"Invalid section or empty title."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Derive safe Markdown path under `COOKBOOK_SOURCE_DIR` and verify containment.
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "custom-page"
        rel_path = f"{sec}/{slug}.md"
        target = self._resolve_cookbook_target(rel_path)
        # Reject path traversal outside `COOKBOOK_SOURCE_DIR`.
        if target is None:
            self._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Update `_custom_pages.json`, scaffold Markdown if missing, and rebuild site under lock.
        with COOKBOOK_EDIT_LOCK:
            manifest_file = COOKBOOK_SOURCE_DIR / "_custom_pages.json"
            existing_raw = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else []
            custom_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
            # Append page entry to `_custom_pages.json` only if not already registered.
            if not any(x.get("path") == rel_path for x in custom_list):
                custom_list.append({"section": sec, "path": rel_path, "title": title})
                manifest_file.parent.mkdir(parents=True, exist_ok=True)
                manifest_file.write_text(json.dumps(custom_list, indent=2) + "\n", encoding="utf-8")
            # Write starter Markdown template on first creation and rebuild Cookbook.
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                # Initialize starter page heading and institutional documentation prompt.
                target.write_text(
                    f"# {title}\n\n## Overview\n\nAdd your institutional documentation or SQL recipes here.\n",
                    encoding="utf-8",
                )
            # Rebuild static Cookbook bundle so the new page appears in navigation.
            build_mod["main"]()
            # Persist page creation metadata and initial section hashes into `cookbook_audit.db`.
            actor = self._resolve_user_email() or role
            COOKBOOK_STORE.record_mutation(
                "page",
                rel_path,
                # Record creation event with actor, role, and parent section slug.
                "create",
                actor,
                role,
                parent_key=sec,
                # Resolve owning office desk and attach initial Markdown bytes for SHA-256 provenance.
                office_id=_cookbook_office_id_for_path(rel_path),
                title=title,
                content=target.read_text(encoding="utf-8"),
                summary=f"Created page '{title}' in '{sec}'",
            )
        # Emit structured log and return newly created relative page path.
        log_event(LOGGER, logging.INFO, "Cookbook page created", path=rel_path, role=role)
        self._send_bytes(json.dumps({"status": "created", "path": rel_path}).encode("utf-8"), "application/json")

    def _handle_cookbook_delete_page(self, role: str, payload: dict[str, object]) -> None:
        """Delete a user-created custom Cookbook page and rebuild the static site.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``path``.
        """
        # Enforce Cookbook editor RBAC and verify containment of target Markdown path.
        if not self._require_cookbook_editor(role, "Cookbook page deletion requires Admin or IR Analyst role."):
            return
        rel_path = str(payload.get("path", "")).strip()
        target = self._resolve_cookbook_target(rel_path)
        # Reject invalid or traversing Cookbook page paths.
        if target is None:
            self._send_bytes(b'{"error":"Invalid cookbook page path."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Load built-in section redirect targets for post-delete browser navigation.
        build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
        section_home_urls = {
            "cookbook": "/cookbook/cookbook/",
            "governance": "/cookbook/governance/business-glossary-and-metrics/",
            # Fallback home pages for built-in runbook and literacy guide sections.
            "runbooks": "/cookbook/architecture/dual-server-lakehouse/",
            "guides": "/cookbook/guides/campus-data-literacy/",
        }
        # Remove matching entry from `_custom_pages.json`, unlink file, and rebuild under lock.
        with COOKBOOK_EDIT_LOCK:
            manifest_file = COOKBOOK_SOURCE_DIR / "_custom_pages.json"
            existing_raw = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else []
            custom_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
            # Refuse deleting built-in Cookbook pages not tracked in `_custom_pages.json`.
            matched = [x for x in custom_list if x.get("path") == rel_path]
            if not matched:
                self._send_bytes(b'{"error":"Only custom Cookbook pages can be deleted."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            # Persist remaining custom pages, delete target file, and trigger rebuild.
            sec = str(matched[0].get("section", "")).strip()
            remaining = [x for x in custom_list if x.get("path") != rel_path]
            manifest_file.write_text(json.dumps(remaining, indent=2) + "\n", encoding="utf-8")
            # Unlink Markdown source file if still present on disk before rebuilding.
            if target.is_file():
                target.unlink()
            build_mod["main"]()
            # Record page deletion inside the hash-chained SQLite audit trail.
            actor = self._resolve_user_email() or role
            COOKBOOK_STORE.record_mutation(
                "page",
                rel_path,
                # Record deletion actor and RBAC role.
                "delete",
                actor,
                role,
                # Tag deletion with section slug and optional owning office desk.
                parent_key=sec,
                office_id=_cookbook_office_id_for_path(rel_path),
                summary=f"Deleted custom page '{rel_path}'",
            )
        # Compute safe post-delete redirect URL inside the enclosing section and respond.
        redirect_url = section_home_urls.get(sec, f"/cookbook/{sec}/" if sec else "/cookbook/")
        log_event(LOGGER, logging.INFO, "Cookbook page deleted", path=rel_path, role=role)
        self._send_bytes(json.dumps({"status": "deleted", "path": rel_path, "redirect_url": redirect_url}).encode("utf-8"), "application/json")

    def _handle_cookbook_delete_tab(self, role: str, payload: dict[str, object]) -> None:
        """Delete a user-created custom Cookbook tab, its child pages, and rebuild the site.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``slug``.
        """
        # Enforce Cookbook editor RBAC and reject attempts to delete built-in tabs.
        if not self._require_cookbook_editor(role, "Cookbook tab deletion requires Admin or IR Analyst role."):
            return
        slug = str(payload.get("slug", "")).strip()
        # Reject empty or built-in Cookbook tab slugs.
        build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
        if not slug or slug in build_mod["ALLOWED_CUSTOM_SECTIONS"]:
            self._send_bytes(b'{"error":"Built-in Cookbook tabs cannot be deleted."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Resolve tab directory inside `COOKBOOK_SOURCE_DIR`.
        target_dir = self._resolve_cookbook_target(slug)
        if target_dir is None:
            self._send_bytes(b'{"error":"Invalid cookbook tab slug."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Prune tab + child custom pages from manifests, delete directory, and rebuild under lock.
        with COOKBOOK_EDIT_LOCK:
            tabs_file = COOKBOOK_SOURCE_DIR / "_custom_tabs.json"
            existing_raw = json.loads(tabs_file.read_text(encoding="utf-8")) if tabs_file.is_file() else []
            tab_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
            # Verify requested custom tab slug exists before mutating manifests.
            if not any(x.get("slug") == slug for x in tab_list):
                self._send_bytes(b'{"error":"Custom Cookbook tab not found."}', "application/json", HTTPStatus.NOT_FOUND)
                return
            # Persist pruned custom-tabs manifest excluding `slug`.
            tabs_file.write_text(
                json.dumps([x for x in tab_list if x.get("slug") != slug], indent=2) + "\n",
                encoding="utf-8",
            )
            # Cascade-remove any custom pages belonging to the deleted tab section.
            manifest_file = COOKBOOK_SOURCE_DIR / "_custom_pages.json"
            if manifest_file.is_file():
                pages_raw = json.loads(manifest_file.read_text(encoding="utf-8"))
                # Filter out custom pages whose `section` equals deleted `slug`.
                if isinstance(pages_raw, list):
                    kept = [x for x in pages_raw if isinstance(x, dict) and x.get("section") != slug]
                    manifest_file.write_text(json.dumps(kept, indent=2) + "\n", encoding="utf-8")
            # Remove tab source folder if present and rebuild static Cookbook HTML.
            if target_dir.is_dir():
                shutil.rmtree(target_dir)
            build_mod["main"]()
            # Record custom tab deletion in `cookbook_audit.db` (cascading child page metadata).
            actor = self._resolve_user_email() or role
            COOKBOOK_STORE.record_mutation(
                "tab",
                slug,
                # Persist deletion action, actor email, role, and human-readable summary.
                "delete_tab",
                actor,
                role,
                summary=f"Deleted custom tab '{slug}'",
            )
        # Emit structured deletion log and redirect client back to Cookbook home.
        log_event(LOGGER, logging.INFO, "Cookbook tab deleted", slug=slug, role=role)
        self._send_bytes(json.dumps({"status": "deleted", "slug": slug, "redirect_url": "/cookbook/"}).encode("utf-8"), "application/json")

    def _handle_cookbook_reset(self, role: str, payload: dict[str, object]) -> None:
        """Regenerate a generated Cookbook Markdown page from live governance/calendar metadata.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``path``.
        """
        # Enforce Cookbook editor RBAC and verify `rel_path` is a generated Cookbook page.
        if not self._require_cookbook_editor(role, "Cookbook reset requires Admin or IR Analyst role."):
            return
        rel_path = str(payload.get("path", "")).strip()
        build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
        # Load set of deterministic auto-generated Cookbook page paths.
        generated_pages = set(build_mod.get("GENERATED_COOKBOOK_PAGES", ()))
        # Reject manual pages that have no deterministic generator backing.
        if rel_path not in generated_pages:
            self._send_bytes(b'{"error":"Only generated pages support reset."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Resolve generated page target safely inside `COOKBOOK_SOURCE_DIR`.
        target = self._resolve_cookbook_target(rel_path)
        if target is None:
            self._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Unlink local overrides, re-run generator + site build, and return fresh Markdown.
        with COOKBOOK_EDIT_LOCK:
            if target.is_file():
                target.unlink()
            # Rebuild static site and read freshly hydrated Markdown content.
            build_mod["main"]()
            refreshed = target.read_text(encoding="utf-8") if target.is_file() else ""
            # Audit the generated-page reset and resync per-section hashes in SQLite.
            actor = self._resolve_user_email() or role
            COOKBOOK_STORE.record_mutation(
                "page",
                rel_path,
                # Log reset actor and RBAC role against the target page.
                "reset",
                actor,
                role,
                # Associate reset with parent section, optional office desk, and refreshed Markdown digest.
                parent_key=rel_path.split("/", 1)[0] if "/" in rel_path else "",
                office_id=_cookbook_office_id_for_path(rel_path),
                content=refreshed,
                summary=f"Reset generated page '{rel_path}'",
            )
        # Return regenerated Markdown body so the editor refreshes in place.
        self._send_bytes(json.dumps({"status": "reset", "path": rel_path, "content": refreshed}).encode("utf-8"), "application/json")

    def _handle_cookbook_lock(self, role: str, payload: dict[str, object]) -> None:
        """Acquire or renew an exclusive per-page Cookbook edit lock.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``path``.
        """
        # Enforce editor RBAC and require a non-empty relative Markdown page path.
        if not self._require_cookbook_editor(role, "Cookbook editing requires Admin or IR Analyst role."):
            return
        # Extract and validate target page path from JSON payload.
        rel_path = str(payload.get("path", "")).strip()
        if not rel_path:
            self._send_bytes(b'{"error":"path is required."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Acquire or extend the caller's lease, returning HTTP 423 Locked on conflict.
        actor = self._resolve_user_email() or role
        ok, lock_info = _acquire_cookbook_lock(rel_path, actor)
        # Serialize lease metadata with HTTP 200 (acquired) or HTTP 423 (contended).
        self._send_bytes(
            json.dumps(lock_info).encode("utf-8"),
            "application/json",
            HTTPStatus.OK if ok else HTTPStatus.LOCKED,
        )

    def _handle_cookbook_unlock(self, role: str, payload: dict[str, object]) -> None:
        """Release an active per-page Cookbook edit lock owned by the caller.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``path`` and optional ``force`` (Admin only).
        """
        # Enforce editor RBAC and allow Admin callers to force-unlock stale leases.
        if not self._require_cookbook_editor(role, "Cookbook editing requires Admin or IR Analyst role."):
            return
        # Resolve target page path and release matching lock row in SQLite.
        rel_path = str(payload.get("path", "")).strip()
        actor = self._resolve_user_email() or role
        res = _release_cookbook_lock(rel_path, actor, force=(role == "admin" and bool(payload.get("force"))))
        self._send_bytes(json.dumps(res).encode("utf-8"), "application/json")

    def _handle_cookbook_save(self, role: str, payload: dict[str, object]) -> None:
        """Persist edited Markdown for an editable Cookbook page and rebuild the static site.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``path`` and ``content``.
        """
        # Enforce Cookbook editor RBAC and verify string Markdown payload.
        if not self._require_cookbook_editor(role, "Cookbook editing requires Admin or IR Analyst role."):
            return
        rel_path = str(payload.get("path", "")).strip()
        new_content = payload.get("content")
        # Reject missing or non-string Markdown content payloads.
        if not isinstance(new_content, str):
            self._send_bytes(b'{"error":"content must be a string."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Enforce exclusive edit-lock ownership before validating or writing Markdown.
        actor = self._resolve_user_email() or role
        lock_st = _cookbook_lock_status(rel_path, actor)
        if lock_st["locked"] and not lock_st["is_mine"]:
            # Reject concurrent overwrite attempts with HTTP 423 Locked.
            self._send_bytes(
                json.dumps({**lock_st, "error": f"Page is currently locked by {lock_st['holder']}."}).encode("utf-8"),
                "application/json",
                # Return HTTP 423 Locked so client UI displays active lock holder details.
                HTTPStatus.LOCKED,
            )
            return
        # Enforce the `MAX_TABLE_COLS` (6-column) screen-fit cap on non-fenced Markdown tables.
        build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
        max_table_cols = int(build_mod.get("MAX_TABLE_COLS", 6))
        in_fence = False
        # Scan Markdown line by line while tracking fenced code blocks.
        for md_line in new_content.splitlines():
            s_line = md_line.strip()
            # Skip table-like pipe syntax appearing inside fenced code blocks.
            if s_line.startswith(("```", "~~~")):
                in_fence = not in_fence
                continue
            # Reject non-separator Markdown table rows exceeding `max_table_cols`.
            if not in_fence and s_line.startswith("|") and s_line.endswith("|") and "---" not in s_line:
                col_count = len(s_line.strip("|").split("|"))
                if col_count > max_table_cols:
                    # Return HTTP 400 explaining the 6-column table cap before mutating disk.
                    self._send_bytes(
                        json.dumps({"error": f"Cookbook tables are limited to {max_table_cols} columns so content fits cleanly on screen."}).encode("utf-8"),
                        "application/json",
                        # Reject oversized Markdown table payload cleanly with HTTP 400.
                        HTTPStatus.BAD_REQUEST,
                    )
                    return
        # Verify requested page is on the editable allowlist before resolving destination path.
        editable = set(build_mod["get_editable_cookbook_pages"]())
        # Reject generated or non-editable Cookbook pages cleanly with HTTP 400.
        if rel_path not in editable:
            self._send_bytes(b'{"error":"Page is generated or not editable."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Resolve destination Markdown path safely inside `COOKBOOK_SOURCE_DIR`.
        target = self._resolve_cookbook_target(rel_path)
        if target is None:
            self._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
            return
        # Write updated Markdown source and trigger Zensical static site rebuild under lock.
        with COOKBOOK_EDIT_LOCK:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new_content, encoding="utf-8")
            build_mod["main"]()
            # Record hash-chained edit provenance, diff per-section dates, and release the caller's lock.
            COOKBOOK_STORE.record_mutation(
                "page",
                rel_path,
                # Record edit event with actor email and RBAC role.
                "edit",
                actor,
                role,
                # Associate edit with parent section, optional office desk, and full content digest.
                parent_key=rel_path.split("/", 1)[0] if "/" in rel_path else "",
                office_id=_cookbook_office_id_for_path(rel_path),
                content=new_content,
                # Release caller's active edit lock atomically upon publish.
                summary=f"Published edits to '{rel_path}'",
                release_actor_lock=True,
            )
        # Emit structured publish audit log and respond with published status JSON.
        log_event(LOGGER, logging.INFO, "Cookbook page published", path=rel_path, role=role)
        self._send_bytes(json.dumps({"status": "published", "path": rel_path}).encode("utf-8"), "application/json")

    def _handle_cookbook_cycle_run(self, role: str, payload: dict[str, object]) -> None:
        """Instantiate an idempotent Frappe/Kanban cycle run ticket from a Cookbook checklist page.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``path`` and optional ``cycle_label``.
        """
        # Enforce Admin/IR Analyst RBAC, extract checklist steps, and guarantee idempotent per-cycle runs.
        if not self._require_cookbook_editor(role, "Starting a Cookbook cycle run requires Admin or IR Analyst role."):
            return
        # Resolve target Cookbook Markdown file safely inside `COOKBOOK_SOURCE_DIR`.
        rel_path = str(payload.get("path", "")).strip()
        target = self._resolve_cookbook_target(rel_path)
        # Return HTTP 404 when the requested Markdown source page does not exist.
        if target is None or not target.is_file():
            self._send_bytes(b'{"error":"Cookbook page not found."}', "application/json", HTTPStatus.NOT_FOUND)
            return
        # Parse non-fenced Markdown task-list items and reject pages without a checklist.
        raw_md = target.read_text(encoding="utf-8")
        items = _cookbook_audit_store.extract_markdown_checklist_items(raw_md)
        if not items:
            # Refuse cycle instantiation on non-checklist Cookbook pages.
            self._send_bytes(
                b'{"error":"This Cookbook page does not contain a task checklist to instantiate."}',
                "application/json",
                # Return HTTP 400 Bad Request when no Markdown task items exist.
                HTTPStatus.BAD_REQUEST,
            )
            return
        # Default `cycle_label` to the active institutional planning cycle when omitted.
        cal = get_institutional_calendar_context()
        default_cycle = str(cal.get("planning_cycle_code") or cal.get("fiscal_year_label") or datetime.now(UTC).strftime("%Y"))
        # Normalize whitespace and bound `cycle_label` length to 48 chars.
        cycle_label = re.sub(r"\s+", " ", str(payload.get("cycle_label") or default_cycle).strip())[:48]
        if not cycle_label:
            self._send_bytes(b'{"error":"cycle_label is required."}', "application/json", HTTPStatus.BAD_REQUEST)
            return

        # Return the existing cycle ticket idempotently when `(rel_path, cycle_label)` already ran.
        existing = COOKBOOK_STORE.get_cycle_run(rel_path, cycle_label)
        if existing is not None:
            # Surface existing ticket metadata with `already_exists=True` to avoid duplicate Kanban cards.
            self._send_bytes(
                json.dumps(
                    {
                        # Indicate idempotent hit on an already-started planning cycle run.
                        "status": "existing",
                        "already_exists": True,
                        "cycle_label": existing["cycle_label"],
                        # Include Frappe Helpdesk ticket link and EduOSS Kanban shortcut.
                        "ticket_id": existing["frappe_ticket_id"],
                        "ticket_url": existing["frappe_ticket_url"],
                        "kanban_url": f"{FRAPPE_PUBLIC_ORIGIN}/kanban/",
                        # Include pinned template checklist count, revision, and SHA-256 digest.
                        "checklist_count": existing["checklist_count"],
                        "template_revision": existing["template_revision"],
                        "template_sha256": existing["template_sha256"],
                    }
                ).encode("utf-8"),
                # Respond with JSON payload so the Cookbook pill links directly to the existing ticket.
                "application/json",
            )
            return

        # Extract H1 title, current SQLite revision, and exact Markdown SHA-256 for accreditation provenance.
        h1_match = re.search(r"^#\s+(.+?)\s*$", raw_md, re.MULTILINE)
        page_title = h1_match.group(1).strip() if h1_match else rel_path
        page_meta, _ = COOKBOOK_STORE.get_resource_bundle(rel_path, include_actor=False, source_file=target)
        # Resolve integer revision and full SHA-256 digest of the active Markdown template.
        rev = int(str(page_meta.get("revision", 0))) if page_meta is not None else 0
        tpl_sha = _cookbook_audit_store._sha256_text(raw_md)
        # Create the live Frappe `HD Ticket` pre-loaded with all extracted checklist steps.
        actor = self._resolve_user_email() or role
        try:
            # Submit structured cycle run ticket to Frappe Helpdesk / EduOSS Kanban.
            ticket_id, ticket_url = _submit_cookbook_cycle_to_frappe(
                rel_path,
                page_title,
                cycle_label,
                # Pass extracted checklist steps and pinned template revision/SHA-256 provenance.
                items,
                template_sha256=tpl_sha,
                template_revision=rev,
                # Attribute ticket creation to verified OIDC email and RBAC role.
                actor_email=actor,
                role=role,
            )
        except requests.RequestException as exc:
            # Surface Frappe Desk outages cleanly as HTTP 502 Bad Gateway.
            self._send_bytes(json.dumps({"error": str(exc)}).encode("utf-8"), "application/json", HTTPStatus.BAD_GATEWAY)
            return

        # Persist the cycle run and hash-chained `start_cycle_run` audit event atomically in SQLite.
        rec = COOKBOOK_STORE.record_cycle_run(
            rel_path,
            cycle_label,
            # Pin template revision, SHA-256 digest, and checklist item count.
            template_revision=rev,
            template_sha256=tpl_sha,
            checklist_count=len(items),
            # Store newly created Frappe ticket ID/URL plus initiating staff identity.
            frappe_ticket_id=ticket_id,
            frappe_ticket_url=ticket_url,
            actor_email=actor,
            # Tag run with caller role and optional owning office desk.
            actor_role=role,
            office_id=_cookbook_office_id_for_path(rel_path),
        )
        # Emit structured log entry and return the created cycle ticket link + provenance payload.
        log_event(LOGGER, logging.INFO, "Cookbook cycle run started", path=rel_path, cycle=cycle_label, ticket_id=ticket_id, role=role)
        self._send_bytes(
            json.dumps(
                {
                    # Indicate newly created Frappe/Kanban execution ticket.
                    "status": "created",
                    "already_exists": False,
                    "cycle_label": rec["cycle_label"],
                    # Return live Frappe Helpdesk ticket link and Kanban board URL.
                    "ticket_id": ticket_id,
                    "ticket_url": ticket_url,
                    "kanban_url": f"{FRAPPE_PUBLIC_ORIGIN}/kanban/",
                    # Return checklist count and immutable template provenance fields.
                    "checklist_count": len(items),
                    "template_revision": rev,
                    "template_sha256": tpl_sha,
                }
            ).encode("utf-8"),
            # Deliver JSON response for immediate Cookbook header pill update.
            "application/json",
        )

    def _handle_api_escalate(self, role: str, payload: dict[str, object], question: str) -> None:
        """Validate draft SQL, open a Superset SQL Lab saved query, and file a Frappe ticket.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``sql``.
            question: Original natural-language question accompanying the draft SQL.
        """
        # Validate SQL against role/FERPA perimeter before escalating to Superset and Frappe.
        sql = str(payload.get("sql", ""))
        mod = runpy.run_path(str(AI_MOD_PATH))
        try:
            # Verify SQL passes role/FERPA AST rules, then create Superset query + Frappe ticket.
            mod["validate_role_scoped_sql"](sql, role=role)
            superset_url = _create_superset_sandbox_query(role, question, sql)
            ticket_id, steward = _submit_to_frappe(role, question, sql, superset_url=superset_url)
            ticket_url = f"{FRAPPE_PUBLIC_ORIGIN}/helpdesk/tickets/{ticket_id}"
            # Serialize ticket + Superset sandbox links for the EduAI escalation card.
            out = json.dumps(
                {
                    "ticket_id": ticket_id,
                    "ticket_url": ticket_url,
                    # Include assigned data steward and Superset SQL Lab deep link.
                    "steward": steward,
                    "superset_url": superset_url,
                }
            ).encode("utf-8")
            # Send JSON escalation links to the EduAI frontend.
            self._send_bytes(out, "application/json")
        except ValueError as exc:
            # Return HTTP 400 when SQL validation rejects the escalation draft.
            out = json.dumps({"error": str(exc)}).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.BAD_REQUEST)
        except requests.RequestException as exc:
            # Return HTTP 502 when Superset or Frappe upstream APIs are unavailable.
            out = json.dumps({"error": str(exc)}).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.BAD_GATEWAY)

    def _handle_eduai_query(self, role: str, question: str) -> None:
        """Run kill-switch, prompt-length, and Decider pre-flight checks before queueing an EduAI job.

        Args:
            role: Verified caller RBAC role.
            question: Trimmed natural-language analytics question from the request body.
        """
        # Resolve principal email and check global/per-role incident kill switch.
        user_email = self._resolve_user_email()
        ai_enabled, disabled_msg = is_eduai_enabled_for_role(role)
        if not ai_enabled:
            # Audit kill-switch rejection and return HTTP 503 Service Unavailable.
            _append_ledger(
                {
                    "timestamp_utc": datetime.now(UTC).isoformat(),
                    "role": role,
                    # Capture caller identity and prompt with empty SQL for governance review.
                    "user_email": user_email,
                    "question": question,
                    "sql": "",
                    # Record zero rows and administrator kill-switch status.
                    "row_count": 0,
                    "status": f"disabled: {disabled_msg}",
                }
            )
            # Send service-unavailable payload detailing the administrator kill switch.
            out = json.dumps({"error": disabled_msg}).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.SERVICE_UNAVAILABLE)
            return

        # Reject empty questions before invoking LLM or queue resources.
        if not question:
            out = json.dumps({"error": "Question cannot be empty."}).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.BAD_REQUEST)
            return

        # Enforce maximum prompt character cap to prevent token-flooding abuse.
        max_chars = max(64, int(os.getenv("EDUOSS_AI_MAX_PROMPT_CHARS", str(AI_MAX_PROMPT_CHARS))))
        if len(question) > max_chars:
            # Return HTTP 400 when prompt exceeds configured character limit.
            out = json.dumps({"error": f"Question exceeds maximum allowed length ({max_chars} characters)."}).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.BAD_REQUEST)
            return

        # Fast synchronous sensitivity/RBAC pre-flight rejects adversarial probes before queueing.
        mod = runpy.run_path(str(AI_MOD_PATH))
        try:
            mod["_preflight_question_check"](question, role=role)
        except ValueError as exc:
            # Extract Decider refusal metadata and record blocked attempt in the audit ledger.
            verdict = getattr(exc, "verdict", None)
            safe_ref = str(getattr(exc, "safe_reformulation", "") or "")
            _append_ledger(
                {
                    # Capture UTC timestamp, caller role, and principal email.
                    "timestamp_utc": datetime.now(UTC).isoformat(),
                    "role": role,
                    "user_email": user_email,
                    # Store rejected prompt with zero rows and Decider rationale.
                    "question": question,
                    "sql": "",
                    "row_count": 0,
                    "decider": verdict,
                    # Persist safe reformulation guidance for compliance visibility.
                    "safe_reformulation": safe_ref,
                    "status": f"blocked: {exc}",
                }
            )
            # Return HTTP 400 with safe reformulation so the UI can guide the user.
            out = json.dumps(
                {
                    "error": str(exc),
                    # Attach safe reformulation suggestion and Decider telemetry verdict.
                    "safe_reformulation": safe_ref,
                    "decider": verdict,
                }
            ).encode("utf-8")
            # Send structured HTTP 400 refusal payload to the chat UI.
            self._send_bytes(out, "application/json", HTTPStatus.BAD_REQUEST)
            return

        # Submit validated question to the fair-share DRR queue for async execution.
        accepted, queue_payload = get_job_queue().enqueue(role=role, question=question, user_email=user_email)
        if not accepted:
            raw_status = queue_payload.get("http_status")
            rej_status = raw_status if isinstance(raw_status, int) else int(HTTPStatus.TOO_MANY_REQUESTS)
            # Return 429/backpressure response with standards-compliant Retry-After header.
            out = json.dumps(queue_payload).encode("utf-8")
            self._send_bytes(
                out,
                "application/json",
                # Propagate queue rejection status and Retry-After seconds header.
                rej_status,
                extra_headers={"Retry-After": str(queue_payload.get("retry_after", 5))},
            )
            return
        # Acknowledge queued job with HTTP 202 Accepted and polling metadata.
        self._send_bytes(
            json.dumps(queue_payload).encode("utf-8"),
            "application/json",
            HTTPStatus.ACCEPTED,
        )

    def do_DELETE(self) -> None:
        """Handle authenticated ``DELETE /api/jobs/<job_id>`` cancellation requests."""
        # Bind request ID and enforce MFA claims before authorizing cancellation.
        self._bind_request_id()
        mfa_ok, mfa_reason = verify_mfa_claims(self.headers)
        # Reject un-MFA'd cancellation requests with 403 Forbidden.
        if not mfa_ok:
            self._send_bytes(json.dumps({"error": mfa_reason}).encode("utf-8"), "application/json", HTTPStatus.FORBIDDEN)
            return
        # Resolve verified RBAC role and reject unauthenticated callers.
        role = self._resolve_role()
        if not role:
            self._send_bytes(b'{"error":"Missing verified OIDC identity or group assertion."}', "application/json", HTTPStatus.FORBIDDEN)
            return
        # Route job cancellation requests to the fair-share DRR queue with caller ownership checks.
        clean_path = self.path.split("?", 1)[0]
        if clean_path.startswith("/api/jobs/"):
            job_id = clean_path.split("/api/jobs/", 1)[1].strip("/")
            # Resolve caller email so users can only cancel their own jobs.
            user_email = self._resolve_user_email()
            status, payload = get_job_queue().cancel_job(job_id, caller_role=role, caller_email=user_email)
            # Return resulting cancellation status (200/403/404) as JSON.
            self._send_bytes(json.dumps(payload).encode("utf-8"), "application/json", status)
            return
        self._send_bytes(b'{"error":"Not found."}', "application/json", HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        """Handle Cookbook CMS mutations, Frappe/Superset escalation, and async EduAI queries."""
        self._bind_request_id()
        # Enforce acr/amr MFA claims on all interactive endpoints when EDUOSS_REQUIRE_MFA=true.
        mfa_ok, mfa_reason = verify_mfa_claims(self.headers)
        if not mfa_ok:
            # Deny un-MFA'd POST mutations with 403 Forbidden before parsing payload.
            self._send_bytes(
                # Serialize error JSON explaining missing MFA `acr`/`amr` claim.
                json.dumps({"error": mfa_reason}).encode("utf-8"),
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return
        # Parse and bound-check JSON request payload before resolving role and routing.
        payload = self._parse_json_post_payload()
        if payload is None:
            return
        # Resolve verified RBAC role; fail closed (403) when unauthenticated in standup mode.
        role = self._resolve_role()
        if not role:
            # Block unauthorized POST mutations when verified OIDC headers are missing.
            self._send_bytes(
                # Deny missing verified OIDC identity/group headers with 403 Forbidden.
                b'{"error":"Missing verified OIDC identity or group assertion."}',
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return
        # Extract and trim user question (used by `/api/ask` and `/api/escalate`).
        question = str(payload.get("question", "")).strip()

        # Dispatch Cookbook CMS mutation routes or EduAI escalation/query handlers.
        cookbook_routes = {
            # Concurrency edit-lock acquisition/release endpoints.
            "/cookbook-api/lock": self._handle_cookbook_lock,
            "/cookbook-api/unlock": self._handle_cookbook_unlock,
            # Custom tab and page creation/deletion endpoints.
            "/cookbook-api/create-tab": self._handle_cookbook_create_tab,
            "/cookbook-api/create": self._handle_cookbook_create_page,
            "/cookbook-api/delete-page": self._handle_cookbook_delete_page,
            # Map tab deletion, generated-page reset, Markdown publish, and cycle-run handlers.
            "/cookbook-api/delete-tab": self._handle_cookbook_delete_tab,
            "/cookbook-api/reset": self._handle_cookbook_reset,
            "/cookbook-api/save": self._handle_cookbook_save,
            # Instantiate idempotent per-cycle Frappe/Kanban run from SOP checklist pages.
            "/cookbook-api/cycle-run": self._handle_cookbook_cycle_run,
        }
        handler = cookbook_routes.get(self.path)
        # Invoke matched Cookbook CMS endpoint when route is registered.
        if handler is not None:
            handler(role, payload)
            return
        # POST Route 7: Submit a validated EduAI draft to Superset SQL Lab + Frappe Helpdesk.
        if self.path == "/api/escalate":
            self._handle_api_escalate(role, payload, question)
            return
        # Fallback POST route executes EduAI pre-flight and async queue dispatch.
        self._handle_eduai_query(role, question)


def main() -> None:
    """Start the multi-threaded EduAI HTTP server and drain workers cleanly on SIGINT/SIGTERM."""
    host = os.getenv("IR_AI_HOST", "127.0.0.1")
    port = int(os.getenv("IR_AI_PORT", "8502"))
    job_queue = get_job_queue()
    # `ThreadingHTTPServer` spawns a handler thread per request so static UI/health/job
    # polls never block while the single FIFO AI worker queries Ollama.
    server = ThreadingHTTPServer((host, port), AssistantHandler)
    stop_event = threading.Event()

    def _request_shutdown(_signum: int, _frame: object) -> None:
        """Signal the main thread to stop serving on SIGINT/SIGTERM.

        Args:
            _signum: POSIX signal number received by the handler.
            _frame: Interrupted stack frame object (unused).
        """
        stop_event.set()

    signal.signal(signal.SIGINT, _request_shutdown)
    signal.signal(signal.SIGTERM, _request_shutdown)

    # Run `server.serve_forever()` in a daemon thread because `server.shutdown()`
    # must be invoked from a different thread than the `serve_forever()` loop.
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    log_event(LOGGER, logging.INFO, "EduAI HTTP server started", host=host, port=port, env=EDUOSS_ENV)
    # Block main thread until SIGINT/SIGTERM triggers `stop_event.set()`.
    stop_event.wait()
    log_event(LOGGER, logging.INFO, "EduAI HTTP server shutting down", host=host, port=port)
    # Stop accepting new HTTP connections, close socket, then drain active AI workers.
    server.shutdown()
    server.server_close()
    job_queue.shutdown()


if __name__ == "__main__":
    main()
