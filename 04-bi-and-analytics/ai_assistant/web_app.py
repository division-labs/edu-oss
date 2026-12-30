"""Modern interactive chat UI for non-technical campus users querying the sensitivity-gated local AI."""

from __future__ import annotations

import contextvars
import html
import json
import logging
import os
import re
import runpy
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

import duckdb
import requests
from dotenv import load_dotenv
from pydantic import ValidationError

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
_BI_ROOT = str(Path(__file__).resolve().parents[1])
_AI_DIR = str(Path(__file__).resolve().parent)
for _p in (str(REPO_ROOT), _BI_ROOT, _AI_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import audit_ledger as _audit_ledger
import cookbook_api as _cookbook_api
import cookbook_audit_store as _cookbook_audit_store
import portal_ui as _portal_ui
import projects_api as _projects_api
import projects_store as _projects_store
import projects_ui as _projects_ui
import sso_auth as _sso_auth

_TICKETING_DIR = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
if _TICKETING_DIR not in sys.path:
    sys.path.insert(0, _TICKETING_DIR)
from frappe_client import SharedFrappeClient
from scripts.api_contracts import (
    EduAiEscalateRequest,
    EduAiFeedbackRequest,
    EduAiQueryRequest,
    format_validation_error,
)
from scripts.rbac_store import RbacPolicyStore
from scripts.statutory_vault import (
    DEFAULT_PLATFORM_STATUS_PATH,
    DEFAULT_RESTATEMENT_LEDGER_PATH,
    DEFAULT_VAULT_MIRROR_DIR,
    DualControlRestatementRequest,
    build_platform_status_from_lakehouse,
    evaluate_platform_health,
    format_portal_refresh_line,
    list_recent_restatements,
    list_vault_bundles,
    load_platform_status,
    validate_and_record_restatement,
)
from structured_log import append_compact_trace
from scripts.runtime_env import origin_for_prefixed_url as _origin_for_prefixed_url

AI_MOD_PATH = Path(__file__).resolve().parent / "eduai_engine.py"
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
    """Resolve optional `owner_office` desk identifier from `_custom_tabs.json` for `rel_path`."""
    return _cookbook_api.office_id_for_path(COOKBOOK_SOURCE_DIR, rel_path)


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
    """Resolve optional office-desk OIDC groups from ``_custom_tabs.json`` + ``EDUOSS_OFFICES_JSON`` for ``rel_path``.

    Args:
        rel_path: Relative Markdown path inside ``COOKBOOK_SOURCE_DIR``.

    Returns:
        Set of lowercase OIDC group slugs authorized for the owning office desk.
    """
    # Delegate office-desk group resolution to `cookbook_api.desk_groups_for_path`.
    return _cookbook_api.desk_groups_for_path(
        COOKBOOK_SOURCE_DIR,
        rel_path,
        offices_json=os.getenv("EDUOSS_OFFICES_JSON", ""),
    )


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
MINIO_CONSOLE_URL = os.getenv("MINIO_CONSOLE_URL", "http://minio:9001").rstrip("/")
LEDGER_PATH = Path(__file__).resolve().parents[2] / "data" / "audit" / "ai_query_ledger.jsonl"
AUDIT_PATH = Path(__file__).resolve().parents[2] / "data" / "audit" / "ai_query_audit.jsonl"
AUDIT_MAX_BYTES = int(os.getenv("EDUOSS_AUDIT_MAX_BYTES", str(5 * 1024 * 1024)))
AUDIT_RETENTION_DAYS = int(os.getenv("EDUOSS_AUDIT_RETENTION_DAYS", "365"))
AUDIT_MAX_ARCHIVES = int(os.getenv("EDUOSS_AUDIT_MAX_ARCHIVES", "20"))
LEDGER_LOCK = threading.Lock()
ALLOWED_ROLES = {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"}
DEFAULT_ROLE = os.getenv("IR_AI_ROLE", "provost_user")
EDUOSS_ENV = os.getenv("EDUOSS_ENV", "demo").strip().lower() or "demo"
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


def resolve_prompt_retention_mode() -> _audit_ledger.PromptRetentionMode:
    """Resolve active ``EDUOSS_AI_PROMPT_RETENTION`` mode honoring standup/production fail-closed defaults.

    Returns:
        Validated ``PromptRetentionMode`` literal (``"redact_blocked"``, ``"hash_only"``, or ``"full"``).
    """
    # Delegate prompt retention resolution to `audit_ledger` with module environment defaults.
    return _audit_ledger.resolve_prompt_retention_mode(
        default_env=EDUOSS_ENV,
        default_security_profile=EDUOSS_SECURITY_PROFILE,
    )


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
        List of matching ledger entry dictionaries ordered newest-first (empty under ``hash_only``).
    """
    # Return empty list without touching disk when `hash_only` prompt retention is active.
    if resolve_prompt_retention_mode() == "hash_only":
        return []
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
        retention_mode=resolve_prompt_retention_mode(),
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
    .side-footer { font-size: 0.73rem; color: var(--muted); padding-top: 0.7rem; line-height: 1.45; }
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
      background: transparent;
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
      flex: 1 1 0;
      min-height: 0;
      overflow-y: auto;
      padding: 1.5rem 1.5rem 2rem;
      display: flex;
      flex-direction: column;
      align-items: center;
      width: 100%;
    }
    .chat-scroll.is-empty { flex: 0 1 auto; margin-top: auto; padding: 1.5rem 1.5rem 0.75rem; }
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
    .qa-meta {
      font-size: 0.74rem;
      color: var(--muted);
      margin-bottom: 0.55rem;
    }
    .qa-answer {
      margin: 0;
      line-height: 1.62;
      font-size: 0.9rem;
      color: var(--text);
    }
    .qa-answer p { margin: 0 0 0.65rem; }
    .qa-answer p:last-child { margin-bottom: 0; }
    .qa-answer ul, .qa-answer ol { margin: 0.35rem 0 0.7rem; padding-left: 1.2rem; }
    .qa-answer li { margin: 0.38rem 0; }
    .qa-answer strong { font-weight: 600; color: #111827; }
    .qa-answer code {
      background: #f3f4f6;
      border-radius: 4px;
      padding: 0.08rem 0.32rem;
      font-size: 0.8rem;
      color: #1f2937;
    }
    .qa-answer .inline-cite {
      font-size: 0.68rem;
      color: #6b7280;
      vertical-align: super;
      margin-left: 1px;
    }
    .turn-footer {
      display: flex;
      align-items: center;
      gap: 0.55rem;
      margin-top: 0.75rem;
      padding-top: 0.5rem;
      border-top: 1px solid rgba(15, 23, 42, 0.06);
    }
    .cite-bar {
      display: flex;
      flex-wrap: nowrap;
      align-items: center;
      gap: 0.35rem;
      min-width: 0;
      flex: 1 1 auto;
      overflow: hidden;
    }
    .cite-label { font-size: 0.68rem; color: #9ca3af; font-weight: 500; flex-shrink: 0; }
    .cite-pill {
      position: relative;
      display: inline-flex;
      align-items: center;
      padding: 0.14rem 0.5rem;
      border-radius: 6px;
      background: #f3f4f6;
      color: #4b5563;
      font-size: 0.67rem;
      font-weight: 500;
      text-decoration: none;
      white-space: nowrap;
      flex: 0 1 185px;
      min-width: 0;
      overflow: hidden;
      transition: background 140ms ease, color 140ms ease;
    }
    .cite-pill-txt {
      display: block;
      overflow: hidden;
      white-space: nowrap;
      width: 100%;
    }
    .cite-pill.is-clipped .cite-pill-txt {
      -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 14px), transparent 100%);
      mask-image: linear-gradient(to right, #000 calc(100% - 14px), transparent 100%);
    }
    .cite-pill:hover { background: #e5e7eb; color: #111827; }
    .mode-bar {
      display: flex;
      justify-content: center;
      margin-top: 0.5rem;
      margin-bottom: 0.15rem;
    }
    .edu-segmented {
      display: inline-flex;
      align-items: center;
      gap: 2px;
      padding: 3px;
      border-radius: 999px;
      background: #f3f4f6;
      border: 1px solid rgba(15, 23, 42, 0.06);
    }
    .edu-seg-btn {
      border: 1px solid transparent;
      background: transparent;
      color: #4b5563;
      border-radius: 999px;
      padding: 4px 12px;
      font-size: 0.75rem;
      font-weight: 500;
      cursor: pointer;
      transition: background 140ms ease, color 140ms ease, box-shadow 140ms ease;
    }
    .edu-seg-btn:hover { color: #111827; }
    .edu-seg-btn.active {
      background: #ffffff;
      color: #111827;
      border-color: rgba(15, 23, 42, 0.08);
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
    }
    .fb-group {
      display: inline-flex;
      align-items: center;
      gap: 0.25rem;
      margin-left: auto;
    }
    .fb-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 28px;
      height: 28px;
      padding: 0;
      border-radius: 999px;
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
      cursor: pointer;
      transition: background 140ms ease, color 140ms ease, border-color 140ms ease;
    }
    .fb-btn:hover { background: var(--surface); color: var(--text); border-color: var(--border); }
    .fb-btn.selected { background: #eff6ff; color: #1d4ed8; border-color: #bfdbfe; }
    .fb-btn:disabled { cursor: default; opacity: 0.85; }
    .fb-btn svg { width: 14px; height: 14px; stroke: currentColor; fill: none; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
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
      flex-shrink: 0;
      position: relative;
      z-index: 2;
      background: var(--bg);
      width: 100%; padding: 0.5rem 1.5rem 1.5rem; display: flex; flex-direction: column; align-items: center;
      margin-bottom: auto;
      transition: margin-top 0.35s cubic-bezier(0.22, 1, 0.36, 1);
    }
    .composer-dock.is-bottom {
      margin-top: 0;
      margin-bottom: 0;
      padding: 0.75rem 1.5rem 1.15rem;
    }
    .side-freshness {
      display: block;
      margin-top: 0.35rem;
      font-size: 0.7rem;
      color: var(--muted);
      opacity: 0.85;
      font-variant-numeric: tabular-nums;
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
      <span class="side-freshness" id="eduaiFreshnessLine" title="__FRESHNESS_TITLE__">__FRESHNESS_COMPACT__</span>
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
        <textarea id="question" rows="1" placeholder="Ask a campus data or Cookbook policy question..." autocomplete="off" data-1p-ignore="true" data-lpignore="true" data-bwignore="true"></textarea>
        <button class="send-btn" id="sendBtn" type="submit">Ask</button>
      </form>
      <div class="mode-bar">
        <div class="edu-segmented" id="modeSegmented" role="radiogroup" aria-label="EduAI answer mode">
          <button type="button" class="edu-seg-btn active" data-mode="auto" role="radio" aria-checked="true">Auto</button>
          <button type="button" class="edu-seg-btn" data-mode="data_sql" role="radio" aria-checked="false">Data</button>
          <button type="button" class="edu-seg-btn" data-mode="policy_qa" role="radio" aria-checked="false">Cookbook</button>
        </div>
      </div>
      <div id="starterBlock">
        <div class="prompt-grid" id="promptGrid"></div>
      </div>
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
    const cookbookPublicBase = __COOKBOOK_BASE_JSON__;
    const modeSegmented = document.getElementById("modeSegmented");
    let activeForceMode = "auto";
    if (modeSegmented) {
      modeSegmented.addEventListener("click", ev => {
        const btn = ev.target.closest(".edu-seg-btn");
        if (!btn) return;
        activeForceMode = btn.dataset.mode || "auto";
        modeSegmented.querySelectorAll(".edu-seg-btn").forEach(b => {
          const on = b === btn;
          b.classList.toggle("active", on);
          b.setAttribute("aria-checked", on ? "true" : "false");
        });
      });
    }

    function esc(s) {
      return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }
    function scrollBottom() {
      requestAnimationFrame(() => { chatWrap.scrollTop = chatWrap.scrollHeight; });
    }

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

    const SESSION_HISTORY_KEY = "eduoss_eduai_recent_queries";
    let activeRetentionMode = "redact_blocked";

    function readSessionHistory() {
      try {
        const raw = window.sessionStorage.getItem(SESSION_HISTORY_KEY);
        const parsed = raw ? JSON.parse(raw) : [];
        return Array.isArray(parsed) ? parsed : [];
      } catch (_err) {
        return [];
      }
    }

    function pushSessionHistory(question) {
      if (activeRetentionMode !== "hash_only" || !question) return;
      try {
        const prev = readSessionHistory().filter(item => item && item.question !== question);
        const next = [{ question }, ...prev].slice(0, 20);
        window.sessionStorage.setItem(SESSION_HISTORY_KEY, JSON.stringify(next));
      } catch (_err) {}
    }

    async function loadLedger() {
      const r = await fetch("api/history");
      if (!r.ok) return;
      const d = await r.json();
      if (d.retention_mode) activeRetentionMode = d.retention_mode;
      const entries = activeRetentionMode === "hash_only" ? readSessionHistory() : (d.entries || []);
      historyList.innerHTML = "";
      entries.forEach(item => {
        if (!item || !item.question) return;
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
        pushSessionHistory(question);
        const rows = data.preview || [];
        const cites = Array.isArray(data.citations) ? data.citations : [];
        const cleanCiteTitle = c => String(c.section_title || c.page_title || c.page_path || "").replace(/^\\d+(?:\\.\\d+)*\\.?\\s+/, "");
        const resolveCiteHref = rawUrl => {
          const u = String(rawUrl || "");
          if (u.startsWith("/cookbook/") && cookbookPublicBase && !cookbookPublicBase.endsWith("/cookbook")) {
            return cookbookPublicBase.replace(/\\/+$/, "") + u.slice("/cookbook".length);
          }
          if (u.startsWith("/cookbook/") && cookbookPublicBase && cookbookPublicBase.startsWith("http")) {
            return cookbookPublicBase.replace(/\\/+$/, "") + u.slice("/cookbook".length);
          }
          return u;
        };
        const citeHtml = cites.length
          ? `<div class="cite-bar"><span class="cite-label">Sources</span>` +
            cites.map((c, idx) =>
              `<a class="cite-pill" href="${esc(resolveCiteHref(c.url))}" target="_blank" rel="noopener" title="${esc(c.page_title ? c.page_title + ' — ' + cleanCiteTitle(c) : cleanCiteTitle(c))}"><span class="cite-pill-txt">${idx + 1} · ${esc(cleanCiteTitle(c))}</span></a>`
            ).join("") +
            `</div>`
          : "";
        const markClippedSources = () => {
          bTurn.querySelectorAll(".cite-pill").forEach(pill => {
            const txt = pill.querySelector(".cite-pill-txt");
            if (txt && txt.scrollWidth > txt.clientWidth + 1) pill.classList.add("is-clipped");
          });
        };

        const fbMarkup = `
          <div class="fb-group" aria-label="Response feedback">
            <button type="button" class="fb-btn" data-helpful="true" title="Helpful" aria-label="Helpful">
              <svg viewBox="0 0 24 24"><path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/></svg>
            </button>
            <button type="button" class="fb-btn" data-helpful="false" title="Needs improvement" aria-label="Needs improvement">
              <svg viewBox="0 0 24 24"><path d="M17 14V2"/><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"/></svg>
            </button>
          </div>`;
        const bindFeedback = () => {
          bTurn.querySelectorAll(".fb-btn").forEach(fbBtn => {
            fbBtn.addEventListener("click", async () => {
              const helpful = fbBtn.dataset.helpful === "true";
              bTurn.querySelectorAll(".fb-btn").forEach(b => { b.disabled = true; b.classList.remove("selected"); });
              fbBtn.classList.add("selected");
              try {
                await fetch("api/feedback", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({
                    helpful,
                    query_id: data.query_id || "",
                    mode: data.mode === "policy_qa" ? "policy_qa" : "data_sql",
                    recipe_id: data.recipe_id || "",
                    prompt_sha256: data.prompt_sha256 || "",
                    model: data.model || "",
                  }),
                });
              } catch (_err) {}
            });
          });
        };

        const renderSafeMarkdown = raw => {
          const inlineFmt = s => esc(s)
            .replace(/`([^`]+)`/g, "<code>$1</code>")
            .replace(/\\*\\*([^*]+)\\*\\*/g, "<strong>$1</strong>")
            .replace(/\\[(\\d+(?:,\\s*\\d+)*)\\]/g, '<span class="inline-cite">[$1]</span>');
          const lines = String(raw || "").split(/\\r?\\n/);
          const out = [];
          let listTag = "";
          const closeList = () => { if (listTag) { out.push(`</${listTag}>`); listTag = ""; } };
          for (const rawLine of lines) {
            const line = rawLine.trim();
            if (!line) { closeList(); continue; }
            const ul = line.match(/^[-*]\\s+(.+)$/);
            const ol = line.match(/^\\d+\\.\\s+(.+)$/);
            if (ul) {
              if (listTag !== "ul") { closeList(); listTag = "ul"; out.push("<ul>"); }
              out.push(`<li>${inlineFmt(ul[1])}</li>`);
            } else if (ol) {
              if (listTag !== "ol") { closeList(); listTag = "ol"; out.push("<ol>"); }
              out.push(`<li>${inlineFmt(ol[1])}</li>`);
            } else {
              closeList();
              out.push(`<p>${inlineFmt(line)}</p>`);
            }
          }
          closeList();
          return out.join("");
        };

        if (data.mode === "policy_qa") {
          const badge = data.grounded ? "Cookbook Guidance" : "Not Documented Yet";
          bTurn.innerHTML = `
            <div class="avatar">IR</div>
            <div class="turn-body">
              <div class="qa-meta">
                <strong>${badge}</strong> · Role: <code>${esc(data.role)}</code> · Model: <code>${esc(data.model)}</code>
              </div>
              <div class="qa-answer">${renderSafeMarkdown(data.answer || "")}</div>
              <div class="turn-footer">${citeHtml}${fbMarkup}</div>
            </div>`;
          markClippedSources();
          bindFeedback();
          return;
        }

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
            <div class="qa-meta">
              <strong>Sandbox Draft</strong> · ${rows.length} preview rows (total ${data.row_count}) · Role: <code>${esc(data.role)}</code> · Model: <code>${esc(data.model)}</code>
            </div>
            ${tbl}
            <details style="margin-top:0.7rem;">
              <summary>View Generated SQL (Sandbox)</summary>
              <pre>${esc(data.sql)}</pre>
            </details>
            <div class="actions" style="margin-top:0.65rem;">
              <button type="button" class="btn btn-copy">Copy SQL</button>
              <button type="button" class="btn btn-ir">Submit for verification</button>
            </div>
            <div class="turn-footer">${citeHtml}${fbMarkup}</div>
          </div>`;
        markClippedSources();
        bindFeedback();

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
          body: JSON.stringify({ question, force_mode: activeForceMode }),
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
        # Import SupersetClient directly to reuse CSRF + JWT cookie auth.
        from superset.client import SupersetClient

        # Authenticate against Superset using runtime admin credentials.
        client = SupersetClient(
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
    # Route SQL to its owning Domain Steward and resolve the declarative display title.
    steward, queue = _resolve_steward_for_sql(sql)
    from frappe_client import render_ticket_brief_html, resolve_steward_title
    from scripts.service_urls import resolve_service_url

    # Initialize the shared Frappe client and resolve the human-readable steward title.
    client = SharedFrappeClient(FRAPPE_URL, timeout=10)
    steward_name = resolve_steward_title(steward)
    # Build root-relative console links for the steward verification brief.
    links: list[tuple[str, str]] = [
        ("Superset Certified Dashboard", resolve_service_url("superset", "/superset/dashboard/eduoss-executive-command-center/", context="ticket")),
        ("OpenMetadata Governance Catalog", resolve_service_url("governance", "/governance/", context="ticket")),
        ("Cookbook Verification Guide", resolve_service_url("cookbook", "/cookbook/guides/eduai-self-service-and-verification/", context="ticket")),
    ]
    # Prepend direct Superset SQL Lab draft link when supplied by caller.
    if superset_url:
        links.insert(0, ("Superset SQL Lab Draft", superset_url))
    q_snip = (question or "Sandbox Query")[:48]
    # Map EduAI role to a seeded Frappe Contact/User email so `raised_by` passes
    # Frappe's DocType Link/Email validation.
    raised_by = FRAPPE_ROLE_EMAILS.get(role, f"{role}@eduoss.local")
    # Render a deliverable-first TipTap HTML verification brief including the draft SQL.
    description = render_ticket_brief_html(
        summary="An EduAI sandbox query was submitted for Domain Steward verification prior to distribution.",
        # Continue building structured Frappe ticket payload and metadata fields.
        deliverable=(
            "Verify the draft SQL against governed definitions and FERPA small-cell rules, then reply "
            "with certification or requested revisions."
        ),
        # Attach assigned steward title, natural-language question, and fenced SQL excerpt.
        details=(
            ("Assigned steward", steward_name),
            ("Question", question or "Sandbox query"),
        # Continue building structured Frappe ticket payload and metadata fields.
        ),
        code_label="Draft SQL",
        code_excerpt=sql,
        links=links,
    )
    # Submit the verification ticket to Frappe Helpdesk under the owning steward queue.
    ticket_id = client.create_ticket(
        subject=f"[P3_Standard] AI Sandbox Verification ({steward_name}): {q_snip}",
        # Continue building structured Frappe ticket payload and metadata fields.
        description=description,
        priority="Medium",
        agent_group=queue,
        ticket_type="Ad-Hoc Data Request",
        # Bind requester email and return created ticket ID + steward name.
        raised_by=raised_by,
    )
    return ticket_id, steward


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
    frappe_queue: str | None = None,
    priority: str | None = None,
    sop_id: str | None = None,
) -> tuple[str, str]:
    """Instantiate a tracked Frappe HD Ticket / EduOSS Kanban card from a Cookbook SOP checklist.

    Args:
        page_path: Relative Markdown path of the Cookbook SOP template.
        page_title: Human-readable H1 title of the template page.
        cycle_label: Institutional planning cycle identifier.
        items: Extracted checklist step dictionaries.
        template_sha256: Exact SHA-256 digest of the SOP template Markdown.
        template_revision: Monotonic SQLite page revision number.
        actor_email: Verified OIDC staff email starting the cycle run.
        role: Verified caller RBAC role.

    Returns:
        Tuple of ``(frappe_ticket_id, public_ticket_url)``.
    """
    # Delegate SOP cycle ticket creation to `cookbook_api.submit_cookbook_cycle_to_frappe`.
    return _cookbook_api.submit_cookbook_cycle_to_frappe(
        # Identify target SOP template path, display title, planning cycle, and checklist steps.
        page_path,
        page_title,
        cycle_label,
        items,
        # Forward exact template provenance and verified actor metadata.
        template_sha256=template_sha256,
        template_revision=template_revision,
        actor_email=actor_email,
        role=role,
        # Forward active Frappe/Cookbook origin bindings and role-email map.
        frappe_url=FRAPPE_URL,
        frappe_public_origin=FRAPPE_PUBLIC_ORIGIN,
        cookbook_public_url=COOKBOOK_PUBLIC_URL,
        role_emails=FRAPPE_ROLE_EMAILS,
        # Forward optional typed Frappe queue, priority, and SOP spec ID overrides.
        frappe_queue=frappe_queue,
        priority=priority,
        sop_id=sop_id,
    )


def _projects_rbac_level(email: str, role: str) -> str:
    """Resolve effective ``/projects/`` console access level from live ``RbacPolicyStore``.

    Args:
        email: Verified caller email address from OIDC headers.
        role: Resolved EduOSS role identifier.

    Returns:
        Effective access level (``none``, ``read``, ``write_trigger``, or ``admin``).
    """
    # Query the live RBAC policy store first so `/settings/` overrides apply immediately.
    try:
        store = _get_rbac_store()
        eff = store.resolve_effective_access(email=email or role, groups=[role] if role else [])
        lvl = str(getattr(eff.permissions.consoles, "projects", "none") or "none").strip().lower()
        # Honor explicit `none` policies for matched roles so Provost/Dean stay restricted.
        if lvl in {"none", "read", "write_trigger", "admin"} and (eff.role_ids or lvl != "none"):
            return lvl
    except (OSError, ValueError, RuntimeError):
        pass
    # Fall back to canonical static defaults when the RBAC policy store is unavailable.
    if role == "admin":
        return "admin"
    if role == "ir_analyst_user":
        return "write_trigger"
    # Auditors receive read-only inspection while Provost/Dean default to no access.
    if role == "internal_auditor":
        return "read"
    return "none"


def _projects_ctx() -> _projects_api.ProjectsContext:
    """Build explicit ``ProjectsContext`` reflecting current runtime paths and providers.

    Returns:
        Populated ``ProjectsContext`` dependency container for ``/projects/`` routes.
    """
    # Bind live module-level paths, locks, and renderers so test monkeypatches flow cleanly.
    return _projects_api.ProjectsContext(
        store=_projects_store.ProjectsStore(),
        cookbook_store=COOKBOOK_STORE,
        cookbook_source_dir=COOKBOOK_SOURCE_DIR,
        # Share the Cookbook edit lock and BI DuckDB snapshot path with Projects.
        cookbook_edit_lock=COOKBOOK_EDIT_LOCK,
        bi_duckdb_path=BI_DUCKDB_PATH,
        frappe_url=FRAPPE_URL,
        frappe_public_origin=FRAPPE_PUBLIC_ORIGIN,
        # Attach Cookbook public URL, calendar provider, and structured logger.
        cookbook_public_url=COOKBOOK_PUBLIC_URL,
        calendar_provider=get_institutional_calendar_context,
        logger=LOGGER,
        # Bind HTML workspace renderer and live RBAC console-level resolver.
        projects_ui_renderer=_projects_ui.render_projects_html,
        rbac_level_resolver=_projects_rbac_level,
    )


def _cookbook_ctx() -> _cookbook_api.CookbookContext:
    """Build explicit ``CookbookContext`` reflecting current module bindings (including test monkeypatches).

    Returns:
        Populated ``CookbookContext`` dependency container for Cookbook CMS routes.
    """
    # Bind current module-level globals so unit test monkeypatches flow transparently.
    return _cookbook_api.CookbookContext(
        source_dir=COOKBOOK_SOURCE_DIR,
        store=COOKBOOK_STORE,
        edit_lock=COOKBOOK_EDIT_LOCK,
        # Pass RBAC editor role allowlist, lock TTL, and Cookbook builder path.
        edit_roles=COOKBOOK_EDIT_ROLES,
        lock_ttl_s=COOKBOOK_LOCK_TTL_S,
        mod_path=COOKBOOK_MOD_PATH,
        # Pass active Frappe/Cookbook endpoints and role-to-email defaults.
        frappe_url=FRAPPE_URL,
        frappe_public_origin=FRAPPE_PUBLIC_ORIGIN,
        cookbook_public_url=COOKBOOK_PUBLIC_URL,
        role_emails=FRAPPE_ROLE_EMAILS,
        # Pass structured logger, calendar provider, and cycle submission hook.
        logger=LOGGER,
        calendar_provider=get_institutional_calendar_context,
        submit_cycle_fn=_submit_cookbook_cycle_to_frappe,
    )


_CURRENT_FORCE_MODE: contextvars.ContextVar[str] = contextvars.ContextVar("eduoss_ai_force_mode", default="auto")
EDUAI_TRACE_PATH = Path(
    os.getenv("EDUOSS_EDUAI_TRACE_PATH", str(REPO_ROOT / "data" / "audit" / "eduai_traces.jsonl"))
)


def _default_ai_runner(question: str, role: str) -> dict[str, object]:
    """Dispatch a queued EduAI prompt through `ask_eduai` (honoring active `force_mode` ContextVar).

    Args:
        question: Natural-language analytics or Cookbook policy question.
        role: Verified RBAC role identifier of the requester.

    Returns:
        Result dictionary containing mode, citations, and either policy answer or SQL preview.
    """
    # Load cached EduAI engine module and check for unified `ask_eduai` dispatcher.
    mod = _cookbook_api.load_cached_module(AI_MOD_PATH)
    ask_fn = mod.get("ask_eduai")
    if callable(ask_fn):
        # Forward optional UI mode override (`data_sql` / `policy_qa`) and BI DuckDB path.
        fmode = _CURRENT_FORCE_MODE.get()
        eff_force = fmode if fmode in {"data_sql", "policy_qa"} else None
        # Share the exact `COOKBOOK_AUDIT_DB` + `COOKBOOK_SOURCE_DIR` index with `eduai_engine`.
        rag_getter = mod.get("get_cookbook_rag_index")
        rag_idx = (
            rag_getter(db_path=COOKBOOK_AUDIT_DB, source_dir=COOKBOOK_SOURCE_DIR)
            # Guard against legacy module mocks that omit `get_cookbook_rag_index`.
            if callable(rag_getter)
            else None
        )
        # Execute the unified System-1/System-2 EduAI router with explicit DuckDB and RAG handles.
        raw_res = ask_fn(question, role=role, force_mode=eff_force, duckdb_path=BI_DUCKDB_PATH, rag_index=rag_idx)
        # Normalize returned dict keys to strings for strict typing.
        if isinstance(raw_res, dict):
            return {str(k): v for k, v in raw_res.items()}
    return dict(mod["generate_and_run_text_to_sql"](question, role=role, duckdb_path=BI_DUCKDB_PATH))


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

    def enqueue(
        self,
        role: str,
        question: str,
        user_email: str = "",
        *,
        force_mode: str = "auto",
    ) -> tuple[bool, dict[str, object]]:
        """Validate quotas/dedup and enqueue an EduAI query for async DRR execution.

        Args:
            role: Verified RBAC role identifier of the requester.
            question: Natural-language analytics question to evaluate.
            user_email: Optional verified principal email used for per-user isolation and fairness.
            force_mode: Optional explicit mode override (``auto``, ``data_sql``, or ``policy_qa``).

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
                "force_mode": force_mode if force_mode in {"data_sql", "policy_qa"} else "auto",
                # Initialize queue lifecycle status and human-readable stage label.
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
                # Propagate optional `force_mode` via ContextVar while keeping 2-arg runner compatibility.
                fmode_tok = _CURRENT_FORCE_MODE.set(str(rec.get("force_mode") or "auto"))
                try:
                    # Bind original HTTP request ID so worker logs correlate with the caller.
                    with bound_request_id(req_id):
                        res = self._runner(question, role)
                finally:
                    # Restore ContextVar token before checking post-execution cancellation state.
                    _CURRENT_FORCE_MODE.reset(fmode_tok)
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
                # Stamp zero-PII `query_id` onto the result so thumbs feedback correlates 1-to-1.
                query_id = (req_id or job_id).strip().lower()
                if isinstance(res, dict):
                    res = {**res, "query_id": query_id}
                # Persist completed query SQL and row count to hash-chained audit + UI ledger.
                _append_ledger(
                    {
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "query_id": query_id,
                        # Record caller role and email (scrubbed downstream per retention policy).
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


def _get_platform_status() -> dict[str, object]:
    """Return cached `platform_status.json` or derive a live freshness summary from DuckDB.

    Returns:
        Dictionary containing structured freshness fields plus ``status_line`` and ``compact_line``.
    """
    # Prefer the precomputed Dagster `platform_status.json` sidecar when present on disk.
    status_path = Path(os.getenv("EDUOSS_PLATFORM_STATUS_PATH", str(DEFAULT_PLATFORM_STATUS_PATH)))
    tz_name = os.getenv("EDUOSS_TIMEZONE", "America/New_York").strip() or "America/New_York"
    payload = load_platform_status(status_path)
    # Fall back to reading the active BI DuckDB snapshot metadata directly.
    if payload is None:
        summary = build_platform_status_from_lakehouse(BI_DUCKDB_PATH)
        # Materialize both full and compact freshness lines from the Pydantic summary.
        payload = {
            **summary.model_dump(),
            "status_line": summary.format_quiet_line(),
            "compact_line": summary.format_compact_line(),
        }
    # Attach unified Portal health state and seconds-formatted status line.
    return {
        **payload,
        "health": evaluate_platform_health(payload, eduoss_env=EDUOSS_ENV),
        "portal_line": format_portal_refresh_line(payload, tz_name=tz_name),
    }


def _get_rbac_store() -> RbacPolicyStore:
    db_path = Path(os.getenv("EDUOSS_RBAC_DB", str(REPO_ROOT / "data" / "audit" / "rbac_policy.db")))
    return RbacPolicyStore(db_path)


def render_portal_html(
    role: str,
    eduoss_env: str | None = None,
    domain: str | None = None,
    subdomain_mode: bool = False,
    *,
    console_levels: dict[str, str] | None = None,
) -> str:
    """Render the lightweight EduOSS Platform Landing Portal (``/`` behind Caddy).

    Args:
        role: Active RBAC role slug gating visible consoles and badges.
        eduoss_env: Optional runtime environment override (``demo``, ``sandbox``, ``production``).
        domain: Optional base platform domain used when subdomain routing is active.
        subdomain_mode: When ``True``, emit ``https://<sub>.<domain>/`` links instead of paths.
        console_levels: Optional composable RBAC map of console keys to access levels.

    Returns:
        Rendered HTML5 document string for the Platform Portal.
    """
    # Delegate HTML rendering to `portal_ui` with live calendar and MLflow state callbacks.
    return _portal_ui.render_portal_html(
        role=role,
        eduoss_env=eduoss_env,
        domain=domain,
        # Forward routing mode and module-level environment/security defaults.
        subdomain_mode=subdomain_mode,
        default_env=EDUOSS_ENV,
        default_security_profile=EDUOSS_SECURITY_PROFILE,
        # Inject live institutional calendar provider, MLflow status, and RBAC console levels.
        calendar_provider=get_institutional_calendar_context,
        platform_status_provider=_get_platform_status,
        ml_enabled_override=_is_mlflow_enabled(),
        console_levels=console_levels,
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
        """Resolve the verified server-side RBAC role from PDP and OIDC proxy headers.

        Returns:
            Canonical role slug for the caller, or ``""`` when paused/revoked or unauthenticated
            in standup/production mode.
        """
        # Role is enforced server-side from verified IdP/proxy/PDP assertions, never user-selectable.
        pdp_status = self.headers.get("X-Eduoss-Status", "").strip().lower()
        if pdp_status in {"paused", "revoked"}:
            return ""
        # Trust explicit PDP-resolved primary role when accompanied by the multi-role header.
        pdp_role = self.headers.get("X-Eduoss-Role", "").strip()
        if pdp_role and self.headers.get("X-Eduoss-Roles", "").strip():
            return pdp_role
        # Map OIDC proxy group assertions against the configured group-to-role map.
        groups_hdr = self.headers.get("X-Auth-Request-Groups", "").strip()
        if groups_hdr:
            group_map = _load_oidc_group_role_map()
            # Split whitespace/comma-delimited group tokens and return the first mapped role.
            for grp in [g.strip().lower() for g in re.split(r"[\s,]+", groups_hdr) if g.strip()]:
                if grp in group_map:
                    return group_map[grp]
        # Fail closed in standup/production when neither PDP nor OIDC group headers resolved a role.
        if self._is_standup_mode():
            return ""
        # In demo/dev mode, allow fallback mapping from verified username/email headers.
        for hdr_name in ("X-Auth-Request-Preferred-Username", "X-Auth-Request-Email"):
            ident = self.headers.get(hdr_name, "").strip().lower()
            if ident and ident in OIDC_IDENTITY_ROLE_MAP:
                return OIDC_IDENTITY_ROLE_MAP[ident]
        # Accept standalone PDP role header when allowlisted, otherwise use default demo role.
        if pdp_role in ALLOWED_ROLES:
            return pdp_role
        return DEFAULT_ROLE

    def _is_standup_mode(self) -> bool:
        """Return ``True`` when running in ``production`` or ``standup`` security profile."""
        active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "demo"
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
        """Dispatch HTTP GET requests for health, metrics, portal, SSO bridges, APIs, and EduAI UI."""
        # Bind request correlation ID and strip query string for route matching.
        self._bind_request_id()
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/healthz":
            # Report BI DuckDB snapshot readiness and active EduAI queue depth.
            bi_path = Path(__file__).resolve().parents[2] / "data" / "bi" / "university_lakehouse_bi.duckdb"
            q = get_job_queue()
            # Assemble lightweight liveness/readiness JSON payload for Docker healthcheck.
            health_payload = {
                "status": "ok",
                "service": "eduai",
                # Surface BI snapshot file presence and current worker queue backlog.
                "bi_db_ready": bi_path.is_file(),
                "queue_depth": q._queue.qsize(),
            }
            self._send_bytes((json.dumps(health_payload) + "\n").encode("utf-8"), "application/json")
            return
        # Serve Prometheus scrape metrics without requiring end-user MFA/OIDC headers.
        if clean_path == "/metrics":
            self._send_bytes(render_prometheus_metrics().encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
            return
        # Enforce MFA claim policy before serving authenticated portal, SSO, or API routes.
        mfa_ok, mfa_reason = verify_mfa_claims(self.headers)
        if not mfa_ok:
            # Return HTTP 403 Forbidden explaining the missing or stale MFA claim.
            self._send_bytes(
                json.dumps({"error": mfa_reason}).encode("utf-8"),
                "application/json",
                # Reject request with 403 when MFA requirements are unmet.
                HTTPStatus.FORBIDDEN,
            )
            return
        # Disable demo SSO bridges completely when running in standup or production mode.
        if clean_path.startswith("/sso/") and self._is_standup_mode():
            # Respond with 404 Not Found so demo SSO endpoints are unreachable in standup mode.
            self._send_bytes(
                b"Demo SSO bridges are disabled in standup/production mode.\n",
                "text/plain",
                # Conceal disabled demo SSO bridges behind HTTP 404 Not Found.
                HTTPStatus.NOT_FOUND,
            )
            return
        # Resolve effective RBAC role and fail closed if identity/group assertions are missing.
        role = self._resolve_role()
        if not role:
            # Deny unauthenticated or paused/revoked principals with HTTP 403 Forbidden.
            self._send_bytes(
                b'{"error":"Missing verified OIDC identity or group assertion."}',
                "application/json",
                # Terminate unauthenticated GET handling with HTTP 403 Forbidden.
                HTTPStatus.FORBIDDEN,
            )
            return
        # Delegate `/sso/*` demo login bridges to the shared `sso_auth` handler.
        if clean_path.startswith("/sso/") and _sso_auth.handle_sso_bridge(
            self,
            _sso_auth.SsoBridgeContext(
                # Provide active environment and internal service origins for token/cookie exchange.
                eduoss_env=EDUOSS_ENV,
                frappe_url=FRAPPE_URL,
                openmetadata_url=OPENMETADATA_URL,
                minio_console_url=MINIO_CONSOLE_URL,
            ),
            # Pass normalized SSO route path and resolved role to the bridge dispatcher.
            clean_path,
            role,
        ):
            return
        # Render the Platform Landing Portal when requested via `/portal` or `/portal/`.
        if clean_path in {"/portal", "/portal/"}:
            portal_mode = self.headers.get("X-Eduoss-Portal-Mode", "").strip().lower()
            portal_domain = self.headers.get("X-Eduoss-Domain", "").strip() or None
            portal_html = render_portal_html(
                # Match portal link topology to Caddy's path-vs-subdomain routing mode.
                role=role,
                domain=portal_domain,
                subdomain_mode=(portal_mode == "subdomains"),
            )
            # Deliver the rendered HTML5 portal landing document.
            self._send_bytes(portal_html.encode("utf-8"), "text/html; charset=utf-8")
            return
        # Normalize optional `/eduai/api/...` prefix so Caddy-proxied and direct calls share one router.
        api_path = clean_path[6:] if clean_path.startswith("/eduai/api/") else clean_path
        # Return role-scoped query history and starter prompts respecting prompt retention mode.
        if api_path == "/api/history":
            user_email = self._resolve_user_email()
            retention_mode = resolve_prompt_retention_mode()
            payload = {
                # Omit persisted prompts in `hash_only` privacy mode.
                "entries": [] if retention_mode == "hash_only" else _read_ledger(20, role=role, user_email=user_email or None),
                "starters": DEFAULT_STARTERS[:4] if retention_mode == "hash_only" else _top_starters(role=role),
                "retention_mode": retention_mode,
            }
            # Send JSON history/starter payload to the EduAI frontend.
            self._send_bytes(json.dumps(payload).encode("utf-8"), "application/json")
            return
        # Return institutional calendar milestones and conflict alerts for optional date/quarter args.
        if api_path == "/api/calendar":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            # Parse optional ISO date and quarter query parameters for calendar projection.
            qs = parse_qs(_urlparse(self.path).query)
            dt_arg = (qs.get("date") or [None])[0]
            q_arg = (qs.get("quarter") or [None])[0]
            # Evaluate institutional calendar context and serialize dates via default=str.
            cal_payload = get_institutional_calendar_context(target_date=dt_arg, quarter_label=q_arg)
            self._send_bytes(json.dumps(cal_payload, default=str).encode("utf-8"), "application/json")
            return
        # Return quiet operational freshness metadata (`platform_status.json`) for Portal and EduAI.
        if api_path == "/api/platform-status":
            self._send_bytes(json.dumps(_get_platform_status(), default=str).encode("utf-8"), "application/json")
            return
        # Return RBAC-gated statutory filing vault manifests and recent restatement ledger entries.
        if api_path == "/api/statutory-vault/status":
            # Restrict statutory vault inspection to stewards, IR analysts, and executive leadership.
            if role not in {"admin", "ir_analyst_user", "provost_user"}:
                # Emit HTTP 403 JSON error for non-governance callers.
                self._send_bytes(
                    b'{"error":"Statutory filing vault requires admin, IR analyst, or executive access."}',
                    "application/json",
                    # Deny callers outside the governance and leadership roles.
                    HTTPStatus.FORBIDDEN,
                )
                return
            # Resolve local vault mirror and hash-chained restatement ledger paths.
            mirror_dir = Path(os.getenv("EDUOSS_STATUTORY_MIRROR_DIR", str(DEFAULT_VAULT_MIRROR_DIR)))
            ledger_path = Path(os.getenv("EDUOSS_RESTATEMENT_LEDGER_PATH", str(DEFAULT_RESTATEMENT_LEDGER_PATH)))
            # Assemble status payload combining freshness, archived bundles, and recent restatements.
            vault_payload = {
                "platform_status": _get_platform_status(),
                "bundles": list_vault_bundles(
                    mirror_dir,
                    # Default to the canonical statutory filing bucket name.
                    bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings"),
                ),
                "restatements": list_recent_restatements(ledger_path),
                "can_dual_approve": role in {"admin", "ir_analyst_user"},
            }
            # Emit JSON summary for vault status consumers.
            self._send_bytes(json.dumps(vault_payload, default=str).encode("utf-8"), "application/json")
            return
        # Route Projects HTML workspace and JSON read endpoints to projects_api.
        if (clean_path in {"/projects", "/projects/"} or clean_path.startswith("/projects-api/")) and _projects_api.handle_projects_get(
            self, _projects_ctx(), clean_path, role
        ):
            return
        # Route Cookbook CMS read endpoints to cookbook_api.
        if clean_path.startswith("/cookbook-api/") and _cookbook_api.handle_cookbook_get(self, _cookbook_ctx(), clean_path, role):
            return
        # Poll async EduAI job status/results scoped to the caller's role and email.
        if api_path.startswith("/api/jobs/"):
            job_id = api_path.split("/api/jobs/", 1)[1].strip("/")
            user_email = self._resolve_user_email()
            # Fetch job state while enforcing owner/role isolation on the queue.
            status, job_payload = get_job_queue().get_job(job_id, caller_role=role, caller_email=user_email)
            self._send_bytes(json.dumps(job_payload, default=str).encode("utf-8"), "application/json", status)
            return
        # Return structured JSON 404 for unknown `/api/` paths rather than falling through to HTML.
        if "/api/" in self.path.split("?", 1)[0]:
            self._send_bytes(b'{"error":"Unknown API route."}', "application/json", HTTPStatus.NOT_FOUND)
            return
        # Render the default EduAI interactive chat HTML page with active role, starters, and sidebar freshness.
        plat = _get_platform_status()
        freshness_title = html.escape(str(plat.get("status_line") or ""))
        freshness_compact = html.escape(str(plat.get("compact_line") or plat.get("status_line") or ""))
        # Substitute role, starter cards, Cookbook base URL, and freshness placeholders into HTML template.
        rendered = (
            HTML_PAGE.replace("__ACTIVE_ROLE__", role)
            .replace("__STARTERS_JSON__", json.dumps(_top_starters(role=role)))
            .replace("__COOKBOOK_BASE_JSON__", json.dumps(os.getenv("COOKBOOK_PUBLIC_URL", "/cookbook").rstrip("/")))
            # Inject escaped full hover tooltip and compact sidebar freshness label.
            .replace("__FRESHNESS_TITLE__", freshness_title)
            .replace("__FRESHNESS_COMPACT__", freshness_compact)
        )
        # Emit UTF-8 HTML document response for the interactive EduAI shell.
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

    @staticmethod
    def _resolve_cookbook_target(rel_path: str) -> Path | None:
        return _cookbook_api.resolve_cookbook_target(COOKBOOK_SOURCE_DIR, rel_path)

    def _handle_api_escalate(self, role: str, payload: dict[str, object], question: str) -> None:
        """Validate draft SQL, open a Superset SQL Lab saved query, and file a Frappe ticket.

        Args:
            role: Verified caller RBAC role.
            payload: Parsed JSON POST body containing ``sql``.
            question: Original natural-language question accompanying the draft SQL.
        """
        # Validate SQL against role/FERPA perimeter before escalating to Superset and Frappe.
        sql = str(payload.get("sql", ""))
        mod = _cookbook_api.load_cached_module(AI_MOD_PATH)
        try:
            # Verify SQL passes role/FERPA AST rules, then create Superset query + Frappe ticket.
            mod["validate_role_scoped_sql"](sql, role=role)
            superset_url = _create_superset_sandbox_query(role, question, sql)
            ticket_id, steward = _submit_to_frappe(role, question, sql, superset_url=superset_url)
            # Route Agents to the Helpdesk Desk ticket view and Customers to the v16 /help/my-tickets view.
            ticket_prefix = "/helpdesk/tickets" if role in {"admin", "ir_analyst_user"} else "/help/my-tickets"
            ticket_url = f"{FRAPPE_PUBLIC_ORIGIN}{ticket_prefix}/{ticket_id}"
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

    def _handle_eduai_query(self, role: str, question: str, *, force_mode: str = "auto") -> None:
        """Run kill-switch, prompt-length, and Decider pre-flight checks before queueing an EduAI job.

        Args:
            role: Verified caller RBAC role.
            question: Trimmed natural-language analytics question from the request body.
            force_mode: Optional explicit mode override (``auto``, ``data_sql``, or ``policy_qa``).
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
        mod = _cookbook_api.load_cached_module(AI_MOD_PATH)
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

        # Submit validated question and mode override to the fair-share DRR queue for async execution.
        accepted, queue_payload = get_job_queue().enqueue(
            role=role,
            question=question,
            # Pass caller email and optional `force_mode` override to DRR queue.
            user_email=user_email,
            force_mode=force_mode,
        )
        # Surface queue backpressure status when concurrency/quota limits reject submission.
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
        # Route job cancellation and Projects DELETE mutations with caller ownership checks.
        clean_path = self.path.split("?", 1)[0]
        # Delegate `/projects-api/*` DELETE mutations before checking async job cancellations.
        if clean_path.startswith("/projects-api/") and _projects_api.handle_projects_mutation(
            self, _projects_ctx(), "DELETE", clean_path, role, {}
        ):
            return
        # Cancel caller-owned EduAI jobs when targeting `/api/jobs/<id>`.
        if clean_path.startswith("/api/jobs/"):
            job_id = clean_path.split("/api/jobs/", 1)[1].strip("/")
            # Resolve caller email so users can only cancel their own jobs.
            user_email = self._resolve_user_email()
            status, payload = get_job_queue().cancel_job(job_id, caller_role=role, caller_email=user_email)
            # Return resulting cancellation status (200/403/404) as JSON.
            self._send_bytes(json.dumps(payload).encode("utf-8"), "application/json", status)
            return
        self._send_bytes(b'{"error":"Not found."}', "application/json", HTTPStatus.NOT_FOUND)

    def _handle_put_or_patch(self, method: str) -> None:
        """Handle authenticated PUT and PATCH mutations for ``/projects-api/*`` endpoints.

        Args:
            method: HTTP verb (``PUT`` or ``PATCH``).
        """
        # Bind request ID and enforce MFA claims before parsing mutation payloads.
        self._bind_request_id()
        mfa_ok, mfa_reason = verify_mfa_claims(self.headers)
        if not mfa_ok:
            # Reject un-MFA'd PUT/PATCH mutations immediately with 403 Forbidden.
            self._send_bytes(json.dumps({"error": mfa_reason}).encode("utf-8"), "application/json", HTTPStatus.FORBIDDEN)
            return
        # Parse bounded JSON request body and verify caller RBAC role.
        payload = self._parse_json_post_payload()
        if payload is None:
            return
        role = self._resolve_role()
        # Fail closed (403) if verified OIDC identity or group headers are absent.
        if not role:
            self._send_bytes(
                # Return structured JSON error for missing verified OIDC assertions.
                b'{"error":"Missing verified OIDC identity or group assertion."}',
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return
        # Dispatch Projects PUT/PATCH mutations cleanly and return 404 for unknown routes.
        clean_path = self.path.split("?", 1)[0]
        if clean_path.startswith("/projects-api/") and _projects_api.handle_projects_mutation(
            # Forward HTTP verb, clean path, verified role, and shallow payload copy.
            self, _projects_ctx(), method, clean_path, role, dict(payload)
        ):
            return
        self._send_bytes(b'{"error":"Not found."}', "application/json", HTTPStatus.NOT_FOUND)

    def do_PUT(self) -> None:
        self._handle_put_or_patch("PUT")

    def do_PATCH(self) -> None:
        self._handle_put_or_patch("PATCH")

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
        # Dispatch Projects POST mutations before Cookbook CMS and EduAI API routes.
        clean_post_path = self.path.split("?", 1)[0]
        if clean_post_path.startswith("/projects-api/") and _projects_api.handle_projects_mutation(
            # Pass clean path, verified role, and JSON body into projects_api.
            self, _projects_ctx(), "POST", clean_post_path, role, dict(payload)
        ):
            return
        # Delegate Cookbook CMS write/cycle-run POST endpoints to cookbook_api.
        if self.path.startswith("/cookbook-api/") and _cookbook_api.handle_cookbook_post(self, _cookbook_ctx(), self.path, role, payload):
            return
        # Normalize optional `/eduai/api/...` prefix on POST API routes.
        post_path = self.path.split("?", 1)[0]
        api_post_path = post_path[6:] if post_path.startswith("/eduai/api/") else post_path
        # POST Route 6a: Validate two-principal RBAC dual-control restatement and append hash-chained ledger proof.
        if api_post_path == "/api/restatement/approve":
            # Gate restatement sign-off strictly to authorized steward and IR analyst roles.
            if role not in {"admin", "ir_analyst_user"}:
                # Reject unauthorized callers with HTTP 403 before parsing restatement fields.
                self._send_bytes(
                    b'{"error":"Dual-control restatement requires an authorized Data Steward or IR Analyst role."}',
                    "application/json",
                    # Deny caller lacking steward or IR analyst role.
                    HTTPStatus.FORBIDDEN,
                )
                return
            # Validate monotonic snapshot version and distinct-principal constraint via Pydantic.
            try:
                req_obj = DualControlRestatementRequest.model_validate(payload)
            except ValidationError as exc:
                # Return a single-line HTTP 400 contract violation message.
                self._send_bytes(
                    json.dumps({"error": format_validation_error(exc)}).encode("utf-8"),
                    "application/json",
                    # Mark malformed restatement payloads as Bad Request.
                    HTTPStatus.BAD_REQUEST,
                )
                return
            # Verify both principals in live `RbacPolicyStore` and append SHA-256 chained audit record.
            try:
                ledger_path = Path(os.getenv("EDUOSS_RESTATEMENT_LEDGER_PATH", str(DEFAULT_RESTATEMENT_LEDGER_PATH)))
                # Delegate RBAC principal verification and atomic JSONL append to `statutory_vault`.
                entry = validate_and_record_restatement(
                    req_obj,
                    # Resolve live SQLite RBAC policy store for both approver emails.
                    rbac_store=_get_rbac_store(),
                    ledger_path=ledger_path,
                )
            except PermissionError as exc:
                # Surface missing dual-approval RBAC permissions as HTTP 403.
                self._send_bytes(
                    json.dumps({"error": str(exc)}).encode("utf-8"),
                    "application/json",
                    # Deny when either principal lacks `restatement_dual_approve`.
                    HTTPStatus.FORBIDDEN,
                )
                return
            except ValueError as exc:
                # Surface monotonic version or principal invariant violations as HTTP 400.
                self._send_bytes(
                    json.dumps({"error": str(exc)}).encode("utf-8"),
                    "application/json",
                    # Reject non-monotonic version transitions or duplicate principals.
                    HTTPStatus.BAD_REQUEST,
                )
                return
            # Return the newly sealed ledger entry (including `entry_sha256` and `prev_sha256`).
            self._send_bytes(json.dumps(entry, default=str).encode("utf-8"), "application/json", HTTPStatus.OK)
            return
        # POST Route 6b: Record strictly zero-PII thumbs feedback for MLflow prompt A/B analysis.
        if api_post_path == "/api/feedback":
            try:
                fb = EduAiFeedbackRequest.model_validate(payload)
            except ValidationError as exc:
                # Reject malformed or PII-bearing extra fields with HTTP 400.
                self._send_bytes(
                    json.dumps({"error": format_validation_error(exc)}).encode("utf-8"),
                    "application/json",
                    HTTPStatus.BAD_REQUEST,
                )
                # Abort feedback persistence after emitting HTTP 400.
                return
            # Append compact recipe/model feedback event to `eduai_traces.jsonl`.
            try:
                append_compact_trace(
                    EDUAI_TRACE_PATH,
                    {
                        "stage": "user_feedback",
                        "helpful": fb.helpful,
                        # Store only zero-PII correlation ID and recipe/model/mode telemetry.
                        "query_id": fb.query_id,
                        "mode": fb.mode,
                        "recipe_id": fb.recipe_id,
                        # Stamp prompt SHA-256 fingerprint and resolved model tag.
                        "prompt_sha256": fb.prompt_sha256,
                        "model": fb.model,
                        # Stamp active RAG and rerank modes when omitted by client.
                        "rag_mode": fb.rag_mode or os.getenv("EDUOSS_RAG_MODE", "hybrid"),
                        "rerank_mode": fb.rerank_mode or os.getenv("EDUOSS_RAG_RERANK", "off"),
                    },
                )
            except OSError as exc:
                LOGGER.warning("Skipping eduai user_feedback trace append: %s", exc)
            # Acknowledge feedback persistence with HTTP 200 JSON.
            self._send_bytes(b'{"recorded":true}', "application/json", HTTPStatus.OK)
            return
        # POST Route 7: Submit a validated EduAI draft to Superset SQL Lab + Frappe Helpdesk.
        if api_post_path == "/api/escalate":
            # Validate escalation payload via `EduAiEscalateRequest` before creating draft artifacts.
            try:
                esc_req = EduAiEscalateRequest.model_validate(payload)
            except ValidationError as exc:
                # Return HTTP 400 with concise Pydantic error details on invalid escalation input.
                self._send_bytes(
                    json.dumps({"error": format_validation_error(exc)}).encode("utf-8"),
                    "application/json",
                    HTTPStatus.BAD_REQUEST,
                )
                # Abort escalation dispatch after emitting HTTP 400.
                return
            # Forward validated SQL and question text to the Superset/Frappe escalation handler.
            self._handle_api_escalate(role, {"sql": esc_req.sql, "question": esc_req.question}, esc_req.question)
            return
        # Fallback POST route validates the EduAI question contract and dispatches async execution.
        try:
            q_req = EduAiQueryRequest.model_validate(payload)
        except ValidationError as exc:
            # Return HTTP 400 when question text is missing, blank, or oversized.
            self._send_bytes(
                json.dumps({"error": format_validation_error(exc)}).encode("utf-8"),
                "application/json",
                HTTPStatus.BAD_REQUEST,
            )
            # Abort query dispatch after emitting HTTP 400.
            return
        # Enqueue validated question and mode override for EduAI pre-flight and local Ollama processing.
        self._handle_eduai_query(role, q_req.question, force_mode=q_req.force_mode)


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
