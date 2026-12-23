"""Modern interactive chat UI for non-technical campus users querying the sensitivity-gated local AI."""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import runpy
import shutil
import signal
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import duckdb
import requests
from dotenv import load_dotenv

# Load `.env` early so host/port, OIDC, and security-profile defaults below see
# local overrides before module constants are evaluated.
load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
_AI_DIR = str(Path(__file__).resolve().parent)
# Prepend repo root and `ai_assistant/` to `sys.path` so sibling modules
# (`audit_ledger`, `portal_ui`, `sso_auth`, `scripts/*`) import regardless of CWD.
for _p in (str(REPO_ROOT), _AI_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import audit_ledger as _audit_ledger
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
# Mutex serializing Cookbook Markdown/JSON writes + HTML rebuilds across HTTP worker threads.
COOKBOOK_EDIT_LOCK = threading.Lock()
COOKBOOK_EDIT_ROLES = frozenset({"admin", "ir_analyst_user"})
_SCRIPTS_DIR = str(Path(__file__).resolve().parents[2] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from runtime_secrets import get_secret
from structured_log import bound_request_id, get_logger, get_request_id, log_event, set_request_id

LOGGER = get_logger("eduoss.eduai")
# Separate internal container/loopback service URLs (`FRAPPE_URL`, `SUPERSET_URL`)
# from browser-facing public URLs (`*_PUBLIC_URL`) behind Caddy TLS.
FRAPPE_URL = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
FRAPPE_PUBLIC_URL = os.getenv("FRAPPE_PUBLIC_URL", FRAPPE_URL).rstrip("/")
FRAPPE_PUBLIC_ORIGIN = _origin_for_prefixed_url(FRAPPE_PUBLIC_URL, "/helpdesk")
SUPERSET_URL = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
SUPERSET_PUBLIC_URL = os.getenv("SUPERSET_PUBLIC_URL", SUPERSET_URL).rstrip("/")
SUPERSET_PUBLIC_ORIGIN = _origin_for_prefixed_url(SUPERSET_PUBLIC_URL, "/superset")
OPENMETADATA_URL = os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585").rstrip("/")
LEDGER_PATH = Path(__file__).resolve().parents[2] / "data" / "audit" / "ai_query_ledger.jsonl"
AUDIT_PATH = Path(__file__).resolve().parents[2] / "data" / "audit" / "ai_query_audit.jsonl"
AUDIT_MAX_BYTES = int(os.getenv("EDUOSS_AUDIT_MAX_BYTES", str(5 * 1024 * 1024)))
AUDIT_RETENTION_DAYS = int(os.getenv("EDUOSS_AUDIT_RETENTION_DAYS", "365"))
AUDIT_MAX_ARCHIVES = int(os.getenv("EDUOSS_AUDIT_MAX_ARCHIVES", "20"))
LEDGER_LOCK = threading.Lock()
ALLOWED_ROLES = {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"}
DEFAULT_ROLE = os.getenv("IR_AI_ROLE", "provost_user")
EDUOSS_ENV = os.getenv("EDUOSS_ENV", "dev").strip().lower() or "dev"
# Default to `standup` profile in production and `demo` in dev/demo sandboxes.
EDUOSS_SECURITY_PROFILE = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if EDUOSS_ENV == "production" else "demo").strip().lower()
# Require explicit OIDC MFA claims (`acr`/`amr`) automatically whenever production or standup is active.
EDUOSS_REQUIRE_MFA = os.getenv("EDUOSS_REQUIRE_MFA", "true" if (EDUOSS_ENV == "production" or EDUOSS_SECURITY_PROFILE == "standup") else "false").strip().lower() in {"1", "true", "yes"}
# Standard RFC 8176 Authentication Method Reference values indicating strong MFA.
DEFAULT_MFA_AMR_VALUES = frozenset({"mfa", "otp", "totp", "hwk", "swk", "webauthn", "fido", "sms", "kba"})
# InCommon / SAML2 / OIDC Level-of-Assurance `acr` URNs accepted as MFA proof.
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
# Bound queue size and serialize local Ollama inference (`AI_MAX_WORKERS=1`) by default.
AI_QUEUE_MAX = max(1, int(os.getenv("EDUOSS_AI_QUEUE_MAX", "25")))
AI_MAX_WORKERS = max(1, int(os.getenv("EDUOSS_AI_MAX_WORKERS", "1")))
AI_JOB_TTL_SECONDS = max(1, int(os.getenv("EDUOSS_AI_JOB_TTL_SECONDS", "900")))
OIDC_GROUP_ROLE_MAP: dict[str, str] = {
    "eduoss-admin": "admin",
    "eduoss-provost": "provost_user",
    "eduoss-ir-analyst": "ir_analyst_user",
    "eduoss-dean-eng": "dean_eng_user",
}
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
    """Enforce global and per-role EduAI incident kill switch (HECVAT 4.1.6 AIGN-02 / AIPL-03 / AIPL-04)."""
    raw_enabled = os.getenv("EDUOSS_EDUAI_ENABLED", "true").strip().lower()
    if raw_enabled in {"0", "false", "no", "off"}:
        return False, "EduAI is temporarily disabled by campus administrator (EDUOSS_EDUAI_ENABLED=false)."
    disabled_roles = {
        r.strip().lower()
        for r in os.getenv("EDUOSS_EDUAI_DISABLED_ROLES", "").split(",")
        if r.strip()
    }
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


def _read_ledger(limit: int = 20, role: str | None = None) -> list[dict[str, object]]:
    """Read recent EduAI chat history entries scoped to ``role``.

    Args:
        limit: Maximum number of most-recent entries to return.
        role: Optional RBAC role filter so users only see their own role's queries.

    Returns:
        List of ledger entry dictionaries ordered newest-first.
    """
    return _audit_ledger.read_ledger(LEDGER_PATH, limit=limit, role=role)


def _append_ledger(entry: dict[str, object]) -> None:
    """Append an EduAI outcome to both the UI ledger and SHA-256 audit chain.

    Args:
        entry: Event dictionary containing ``role``, ``question``, ``sql``,
            ``row_count``, ``decider``, and ``status``.
    """
    # Acquire module-level `LEDGER_LOCK` inside `audit_ledger.append_ledger` so
    # concurrent queue workers and pre-flight rejections never interleave hashes.
    _audit_ledger.append_ledger(
        entry,
        ledger_path=LEDGER_PATH,
        # Write signed chain record to `AUDIT_PATH` under `LEDGER_LOCK`.
        audit_path=AUDIT_PATH,
        lock=LEDGER_LOCK,
        default_role=DEFAULT_ROLE,
        # Enforce rotation threshold, archive retention window, and max archive count.
        max_bytes=AUDIT_MAX_BYTES,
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
                f"OpenMetadata: {OPENMETADATA_URL}/ | Frappe Helpdesk: {FRAPPE_URL}/helpdesk"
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
        f"OpenMetadata Governance Catalog:\n{OPENMETADATA_URL}/"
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


class EduAIJobQueue:
    """In-process bounded FIFO worker queue preventing Ollama VRAM thrash (Issue #61)."""

    def __init__(
        self,
        max_queue: int = AI_QUEUE_MAX,
        max_workers: int = AI_MAX_WORKERS,
        ttl_seconds: int = AI_JOB_TTL_SECONDS,
        runner: Callable[[str, str], dict[str, object]] | None = None,
    ) -> None:
        """Initialize the bounded job queue, state dictionary, and daemon workers.

        Args:
            max_queue: Maximum waiting job IDs allowed before returning HTTP 429.
            max_workers: Concurrent worker thread count (defaults to ``1`` so
                local Ollama never swaps models or thrashes VRAM under load).
            ttl_seconds: Seconds to retain completed/failed job payloads before
                lazy eviction.
            runner: Optional callable override used in unit tests instead of Ollama.
        """
        self.max_queue = max(1, max_queue)
        self.max_workers = max(1, max_workers)
        self.ttl_seconds = max(1, ttl_seconds)
        self._runner = runner or _default_ai_runner
        # `queue.Queue(maxsize=...)` provides thread-safe non-blocking backpressure (`Full`).
        self._queue: queue.Queue[str] = queue.Queue(maxsize=self.max_queue)
        self._jobs: dict[str, dict[str, object]] = {}
        self._pending_ids: list[str] = []
        # `_lock` protects `_jobs` and `_pending_ids` across HTTP handler threads
        # and background worker threads.
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._workers: list[threading.Thread] = []
        for idx in range(self.max_workers):
            # Mark workers `daemon=True` as a safety net while still calling `shutdown()`
            # on SIGINT/SIGTERM for graceful draining.
            t = threading.Thread(target=self._worker_loop, name=f"eduai-worker-{idx}", daemon=True)
            t.start()
            self._workers.append(t)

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

    def enqueue(self, role: str, question: str) -> tuple[bool, dict[str, object]]:
        """Enqueue a pre-flight-approved question onto the bounded FIFO worker queue.

        Args:
            role: Authenticated RBAC role owning the job.
            question: Natural-language question string.

        Returns:
            Tuple ``(accepted, payload)``. When ``accepted`` is ``False``, the
            caller returns HTTP 429 with ``Retry-After: 5``.
        """
        # Generate an unpredictable hex UUID4 so callers cannot enumerate other jobs.
        job_id = uuid.uuid4().hex
        now_mono = time.monotonic()
        # Evict expired jobs and enqueue new job ID under bounded FIFO queue lock.
        with self._lock:
            self._evict_expired_locked(now_mono)
            try:
                # Non-blocking insert enforces strict admission control under burst traffic.
                self._queue.put_nowait(job_id)
            except queue.Full:
                # Reject burst overflow immediately with HTTP 429 + 5s `Retry-After` hint.
                return False, {
                    "error": "EduAI request queue is full; please retry shortly.",
                    "retry_after": 5,
                }
            # Append to FIFO tracker so polling returns live 1-based queue position.
            self._pending_ids.append(job_id)
            pos = len(self._pending_ids)
            # Initialize job status record with both wall-clock ISO timestamp (for UI)
            # and monotonic timestamps (for elapsed duration & TTL eviction).
            self._jobs[job_id] = {
                # Job UUID, owner role, question text, and initial `queued` state.
                "job_id": job_id,
                "request_id": get_request_id(),
                "role": role,
                "question": question,
                # Mark job queued in initial `Queued` UI stage.
                "status": "queued",
                "stage": "Queued",
                # Track 1-based FIFO position and dual wall/monotonic timestamps.
                "position": pos,
                "created_at": datetime.now(UTC).isoformat(),
                "created_at_mono": now_mono,
                # Execution start/finish monotonic timestamps remain None while queued.
                "started_at_mono": None,
                "finished_at_mono": None,
                # Result/error slots populated atomically by `_worker_loop()` upon completion.
                "result": None,
                "error": None,
                # Compliance reformulation hint, decider verdict, and final HTTP code.
                "safe_reformulation": "",
                "decider": None,
                "http_status": None,
            }
            # Return job identifier and initial queue depth (`position`) to caller.
            return True, {"job_id": job_id, "status": "queued", "position": pos}

    def get_job(self, job_id: str, caller_role: str) -> tuple[int, dict[str, object]]:
        """Poll status and results for ``job_id``, enforcing per-role ownership.

        Args:
            job_id: Job identifier returned by ``POST /api/ask``.
            caller_role: Authenticated RBAC role of the polling request.

        Returns:
            Tuple ``(http_status, job_state_dict)`` returning ``404`` if missing or
            expired, ``403`` if ``caller_role`` does not own the job, or ``200``.
        """
        now_mono = time.monotonic()
        with self._lock:
            # Lazily evict expired terminal jobs before looking up `job_id`.
            self._evict_expired_locked(now_mono)
            rec = self._jobs.get(job_id)
            if rec is None:
                return HTTPStatus.NOT_FOUND, {"error": "Job not found or expired."}
            # INVARIANT: Prevent horizontal privilege escalation—one role cannot
            # poll SQL or preview rows generated under another role's RBAC scope.
            if rec["role"] != caller_role:
                return HTTPStatus.FORBIDDEN, {"error": "Forbidden: job belongs to a different role."}
            # Compute live 1-based FIFO queue position while still waiting for a worker.
            pos = (
                self._pending_ids.index(job_id) + 1
                if job_id in self._pending_ids and rec["status"] == "queued"
                else 0
            )
            # Compute elapsed milliseconds only after the job reaches a terminal state.
            elapsed_ms: int | None = None
            finished_at = rec.get("finished_at_mono")
            created_at = rec.get("created_at_mono")
            # Derive duration from monotonic clocks so NTP drift cannot skew timing.
            if isinstance(finished_at, (int, float)) and isinstance(created_at, (int, float)):
                elapsed_ms = int((float(finished_at) - float(created_at)) * 1000)
            # Return a shallow JSON-safe snapshot so callers cannot mutate `_jobs` state.
            return HTTPStatus.OK, {
                # Job ID, owner role, lifecycle status, human stage, and queue rank.
                "job_id": rec["job_id"],
                "role": rec["role"],
                "status": rec["status"],
                # Display stage label and 1-based queue position (`0` once running/done).
                "stage": rec["stage"],
                "position": pos,
                # Include payload results, decider verdict, and safe reformulation hint.
                "result": rec["result"],
                "error": rec["error"],
                "safe_reformulation": rec.get("safe_reformulation", ""),
                # Attach compliance verdict, HTTP status code, and total latency ms.
                "decider": rec.get("decider"),
                "http_status": rec["http_status"],
                "elapsed_ms": elapsed_ms,
            }

    def _worker_loop(self) -> None:
        """Drain queued EduAI Text-to-SQL jobs sequentially and record audited outcomes."""
        # Continue looping until shutdown is requested AND the queue is completely drained.
        while not (self._stop_event.is_set() and self._queue.empty()):
            try:
                # Short 100ms timeout wakes the worker promptly on `shutdown()` without busy-spinning.
                job_id = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                # Atomically publish the completed result and terminal timestamp.
                with self._lock:
                    # Look up queued job metadata under `_lock` and skip if evicted.
                    rec = self._jobs.get(job_id)
                    if rec is None:
                        continue
                    # Pop from `_pending_ids` so remaining queued callers see updated positions.
                    if job_id in self._pending_ids:
                        self._pending_ids.remove(job_id)
                    # Transition record to `running` before releasing `_lock` for Ollama/DuckDB work.
                    rec["status"] = "running"
                    rec["stage"] = "Generating SQL & querying DuckDB"
                    # Snapshot monotonic start time and copy role/question locals safely.
                    rec["started_at_mono"] = time.monotonic()
                    role = str(rec["role"])
                    question = str(rec["question"])
                    req_id = str(rec.get("request_id") or "")

                # Propagate caller `request_id` into EduAI worker thread for correlated tracing.
                try:
                    with bound_request_id(req_id):
                        # Invoke the Text-to-SQL engine outside `_lock` so `/api/jobs/<id>`
                        # status polls never block while Ollama/DuckDB runs.
                        res = self._runner(question, role)
                    # Record every successful SQL execution in both the tamper-evident
                    # SHA-256 audit log and the per-role UI history ledger.
                    _append_ledger(
                        {
                            # Wall-clock UTC timestamp, role, question, and generated SQL.
                            "timestamp_utc": datetime.now(UTC).isoformat(),
                            "role": role,
                            "question": question,
                            # Store generated SQL, row count, and Decider verdict for auditability.
                            "sql": res.get("sql", ""),
                            "row_count": res.get("row_count", 0),
                            "decider": res.get("decider"),
                            "status": "ok",
                        }
                    )
                    # Upstream Ollama connection/timeout failure maps to HTTP 502 in the UI.
                    with self._lock:
                        # Update status and result fields only if job wasn't evicted.
                        if job_id in self._jobs:
                            self._jobs[job_id]["status"] = "completed"
                            self._jobs[job_id]["stage"] = "Completed"
                            self._jobs[job_id]["result"] = res
                            # Persist decider verdict and HTTP 200 status for job-polling UI.
                            self._jobs[job_id]["decider"] = res.get("decider")
                            self._jobs[job_id]["http_status"] = int(HTTPStatus.OK)
                            self._jobs[job_id]["finished_at_mono"] = time.monotonic()
                except requests.RequestException as exc:
                    # Transition the job to `failed` with HTTP 400 so polling stops.
                    with self._lock:
                        # Transition job to `failed` with HTTP 502 if still tracked.
                        if job_id in self._jobs:
                            self._jobs[job_id]["status"] = "failed"
                            self._jobs[job_id]["stage"] = "Failed"
                            # Record exception detail and 502 status for client error banner.
                            self._jobs[job_id]["error"] = str(exc)
                            self._jobs[job_id]["http_status"] = int(HTTPStatus.BAD_GATEWAY)
                            self._jobs[job_id]["finished_at_mono"] = time.monotonic()
                except (ValueError, duckdb.Error) as exc:
                    # Preserve DeciderBlockedError metadata (`verdict`, `safe_reformulation`)
                    # so the UI surfaces safe aggregate alternatives and logs blocks.
                    verdict = getattr(exc, "verdict", None)
                    safe_ref = str(getattr(exc, "safe_reformulation", "") or "")
                    # Record rejected probes in the tamper-evident ledger before returning 400.
                    _append_ledger(
                        {
                            # Log blocked timestamp, caller role, and rejected question.
                            "timestamp_utc": datetime.now(UTC).isoformat(),
                            "role": role,
                            "question": question,
                            "sql": "",
                            # Blocked queries return 0 rows and capture decider + reformulation.
                            "row_count": 0,
                            "decider": verdict,
                            "safe_reformulation": safe_ref,
                            "status": f"blocked: {exc}",
                        }
                    )
                    with self._lock:
                        # Update terminal `Blocked` stage and error message if job still exists.
                        if job_id in self._jobs:
                            self._jobs[job_id]["status"] = "failed"
                            self._jobs[job_id]["stage"] = "Blocked"
                            self._jobs[job_id]["error"] = str(exc)
                            # Attach safe aggregate reformulation + verdict for UI guidance.
                            self._jobs[job_id]["safe_reformulation"] = safe_ref
                            self._jobs[job_id]["decider"] = verdict
                            self._jobs[job_id]["http_status"] = int(HTTPStatus.BAD_REQUEST)
                            self._jobs[job_id]["finished_at_mono"] = time.monotonic()
            finally:
                # Always mark the Queue item done so `queue.join()` (if used) never deadlocks.
                self._queue.task_done()

    def shutdown(self, timeout: float = 10.0) -> None:
        """Signal worker threads to exit after draining pending jobs.

        Args:
            timeout: Total seconds budget shared across joining all worker threads.
        """
        # Signal worker loop to stop and join each thread within the shared deadline.
        self._stop_event.set()
        deadline = time.monotonic() + timeout
        for t in self._workers:
            # Bound each `join` to remaining shutdown budget (minimum 50ms).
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
    """HTTP handler for the Portal, EduAI Text-to-SQL API, Cookbook CMS API, and SSO bridges."""

    def _bind_request_id(self) -> str:
        """Bind inbound ``X-Request-ID`` (or generate a UUID4) to thread-local log context.

        Returns:
            Bound correlation ID string echoed in response headers and JSON logs.
        """
        req_id = (self.headers.get("X-Request-ID") or "").strip() or uuid.uuid4().hex
        set_request_id(req_id)
        return req_id

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        status: int = HTTPStatus.OK,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """Write a complete HTTP response with Content-Length and correlation ID headers.

        Args:
            body: Raw response bytes.
            content_type: MIME type string (with charset when text/HTML/JSON).
            status: HTTP status code (defaults to ``200 OK``).
            extra_headers: Optional additional headers (e.g., ``Retry-After``).
        """
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        # Always send exact `Content-Length` so reverse-proxy keepalive connections
        # know response boundaries immediately.
        self.send_header("Content-Length", str(len(body)))
        # Echo request correlation ID and any caller-supplied headers (e.g., Retry-After).
        req_id = get_request_id()
        if req_id:
            self.send_header("X-Request-ID", req_id)
        # Forward optional caller headers (such as `Retry-After` on HTTP 429).
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        # Terminate HTTP header block with CRLF before flushing raw body bytes.
        self.end_headers()
        self.wfile.write(body)

    def _resolve_role(self) -> str:
        # Role is enforced server-side from verified IdP/proxy assertions or server config, never user-selectable.
        """Resolve caller RBAC role from edge-verified OIDC headers or dev header fallback.

        INVARIANT: In ``standup`` or ``production`` mode, never fall back to the
        client-spoofable ``X-Eduoss-Role`` header or ``DEFAULT_ROLE``; return
        ``""`` (denied) if verified ``oauth2-proxy`` identity/group headers are absent.

        Returns:
            Canonical RBAC role (``admin``, ``provost_user``, ``dean_eng_user``,
            or ``ir_analyst_user``), or ``""`` when unauthorized in standup mode.
        """
        # Caddy strips incoming X-Auth-Request-* headers from clients before
        # oauth2-proxy injects verified values, so groups/email are edge-trusted.
        groups_hdr = self.headers.get("X-Auth-Request-Groups", "").strip()
        if groups_hdr:
            # Match any edge-forwarded OIDC group claim against `OIDC_GROUP_ROLE_MAP`.
            for grp in [g.strip().lower() for g in groups_hdr.split(",") if g.strip()]:
                if grp in OIDC_GROUP_ROLE_MAP:
                    return OIDC_GROUP_ROLE_MAP[grp]
        # Fall back to verified username/email claims when group headers are absent.
        for hdr_name in ("X-Auth-Request-Preferred-Username", "X-Auth-Request-Email"):
            # Normalize proxy identity header and match against OIDC identity map.
            ident = self.headers.get(hdr_name, "").strip().lower()
            if ident and ident in OIDC_IDENTITY_ROLE_MAP:
                return OIDC_IDENTITY_ROLE_MAP[ident]
        if self._is_standup_mode():
            # Fail closed in standup/production when proxy OIDC headers are missing.
            return ""
        # Only dev/demo profiles accept client `X-Eduoss-Role` persona switcher headers.
        hdr_role = self.headers.get("X-Eduoss-Role", "").strip()
        if hdr_role in ALLOWED_ROLES:
            return hdr_role
        return DEFAULT_ROLE

    def _is_standup_mode(self) -> bool:
        """Return ``True`` when running in ``production`` or ``standup`` security profile."""
        active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
        sec_prof = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if active_env == "production" else EDUOSS_SECURITY_PROFILE).strip().lower()
        return active_env == "production" or sec_prof == "standup"

    def do_GET(self) -> None:
        """Serve health/metrics probes, Portal HTML, calendar API, EduAI UI, and Cookbook API."""
        self._bind_request_id()
        clean_path = self.path.split("?", 1)[0]
        # Internal container healthcheck and Prometheus scrape endpoints bypass MFA checks
        # (Caddy gates external /metrics to Admin/IR Analyst via forward_auth).
        if clean_path == "/healthz":
            bi_path = Path(__file__).resolve().parents[2] / "data" / "bi" / "university_lakehouse_bi.duckdb"
            q = get_job_queue()
            # Report BI DuckDB availability and FIFO queue depth for Docker health probes.
            health_payload = {
                # Liveness status, service tag, BI snapshot flag, and queue depth.
                "status": "ok",
                "service": "eduai",
                "bi_db_ready": bi_path.is_file(),
                "queue_depth": q._queue.qsize(),
            }
            # Return 200 OK JSON immediately for container orchestrator liveness checks.
            self._send_bytes((json.dumps(health_payload) + "\n").encode("utf-8"), "application/json")
            return
        if clean_path == "/metrics":
            # Emit Prometheus text metrics (auth-gated at Caddy for external callers).
            self._send_bytes(render_prometheus_metrics().encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
            return
        # Enforce acr/amr MFA claims on all interactive endpoints when EDUOSS_REQUIRE_MFA=true.
        mfa_ok, mfa_reason = verify_mfa_claims(self.headers)
        if not mfa_ok:
            # Deny un-MFA'd sessions before resolving roles or touching data endpoints.
            self._send_bytes(
                # Return JSON error detailing missing OIDC `acr`/`amr` claim.
                json.dumps({"error": mfa_reason}).encode("utf-8"),
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return
        # Resolve edge-trusted role; fail closed with 403 if OIDC headers are missing in standup mode.
        role = self._resolve_role()
        if not role:
            # Reject unauthenticated requests before entering any interactive route handler.
            self._send_bytes(
                # Block requests missing verified proxy identity/group assertions.
                b'{"error":"Missing verified OIDC identity or group assertion."}',
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return
        # Route 3: Dev/Demo one-click SSO cookie bridge into Frappe Helpdesk.
        if clean_path in {"/sso/frappe", "/sso/frappe/"}:
            from urllib.parse import parse_qs, urlparse

            active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
            # Parse `?rd=` query parameter using `urllib.parse.parse_qs` (returns lists per key).
            qs = parse_qs(urlparse(self.path).query)
            # Strip CR/LF and restrict `rd` redirect target strictly to local
            # `/helpdesk` or `/app` paths to prevent open-redirect / header injection.
            raw_rd = (qs.get("rd") or ["/helpdesk"])[0].replace("\r", "").replace("\n", "")
            safe_match = re.fullmatch(r"/(?:helpdesk|app)(?:/[A-Za-z0-9._~/% -]*)?", raw_rd)
            # Reject protocol-relative `//host` URLs and percent-encode any spaces.
            target_rd = safe_match.group(0).replace(" ", "%20") if (safe_match and not raw_rd.startswith("//")) else "/helpdesk"
            # INVARIANT: Password-based demo SSO bridge must be 404 in standup/production.
            if self._is_standup_mode() or active_env not in {"demo", "dev"}:
                # Return 404 JSON error so demo bridge is unreachable in standup/production.
                self._send_bytes(
                    # Explain that native OIDC handles authentication in standup/production.
                    b'{"error":"Demo SSO password bridge is disabled in standup/production; use native OIDC login."}',
                    "application/json",
                    HTTPStatus.NOT_FOUND,
                )
                return
            # Map EduOSS RBAC roles to seeded Frappe Helpdesk persona accounts.
            fr_creds = {
                # Seeded local Frappe Helpdesk accounts and demo passwords per role.
                "admin": ("admin@eduoss.local", os.getenv("FRAPPE_PASSWORD", "admin")),
                "ir_analyst_user": ("ir_analyst@eduoss.local", os.getenv("FRAPPE_DEMO_PASSWORD", "analyst")),
                "provost_user": ("provost_user@eduoss.local", os.getenv("FRAPPE_PROVOST_PASSWORD", "provost")),
                "dean_eng_user": ("dean_eng_user@eduoss.local", os.getenv("FRAPPE_DEAN_PASSWORD", "deaneng")),
            }
            # Fall back to `provost_user` demo credentials if an unexpected role appears.
            usr, pwd = fr_creds.get(role, fr_creds["provost_user"])
            set_cookies: list[str] = []
            try:
                # Log in server-side to Frappe and capture `sid`/`system_user` cookies
                # from the `requests.Session` cookie jar.
                fr_sess = requests.Session()
                fr_res = fr_sess.post(f"{FRAPPE_URL}/api/method/login", data={"usr": usr, "pwd": pwd}, timeout=10)
                if fr_res.ok:
                    for c in fr_sess.cookies:
                        # Re-scope cookies to `Path=/; SameSite=Lax` so the browser
                        # sends them on subsequent `/helpdesk` navigation after redirect.
                        set_cookies.append(f"{c.name}={c.value}; Path=/; SameSite=Lax")
            except requests.RequestException:
                # Fall through with empty cookie list, redirecting user to `/login`.
                pass
            # Issue HTTP 302 Found with `Set-Cookie` headers and validated `Location`.
            self.send_response(HTTPStatus.FOUND)
            for sc in set_cookies:
                self.send_header("Set-Cookie", sc)
            # Fall back to Frappe's login screen if session cookie capture failed.
            safe_location = "/login" if not set_cookies else (
                "/helpdesk" if ("\r" in target_rd or "\n" in target_rd) else target_rd
            )
            # Emit `Location` header and finalize HTTP 302 redirect response.
            self.send_header("Location", safe_location)
            self.end_headers()
            return
        # Route 4: Dev/Demo OpenMetadata admin token bridge via Zustand `localStorage`.
        if clean_path in {"/sso/openmetadata", "/sso/openmetadata/"}:
            import base64

            active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
            # INVARIANT: Disabled in standup/production where OpenMetadata uses native OIDC.
            if self._is_standup_mode() or active_env not in {"demo", "dev"}:
                # Reject demo OpenMetadata bridge with 404 when running in standup/prod.
                self._send_bytes(
                    # Explain native OIDC handles OpenMetadata auth in standup/production.
                    b'{"error":"Demo SSO password bridge is disabled in standup/production; use native OIDC login."}',
                    "application/json",
                    HTTPStatus.NOT_FOUND,
                )
                return
            # Restrict catalog SSO bridge to governance-authorized roles only.
            if role not in {"admin", "ir_analyst_user", "provost_user"}:
                # Engineering Dean has no OpenMetadata console tile -> deny with 403.
                self.send_response(HTTPStatus.FORBIDDEN)
                self.end_headers()
                return
            # Non-admin roles authenticate directly via OpenMetadata's `/signin` form.
            if role != "admin":
                # Redirect Provost/IR Analyst to OpenMetadata's native `/signin` view.
                self.send_response(HTTPStatus.FOUND)
                # Send HTTP 302 target `/signin` and close empty redirect headers.
                self.send_header("Location", "/signin")
                self.end_headers()
                return
            om_pw = get_secret("OM_ADMIN_PASSWORD", "") or get_secret("OPENMETADATA_ADMIN_PASSWORD", "admin")
            # OpenMetadata basic-auth `/api/v1/users/login` requires Base64-encoded password.
            pw_b64 = base64.b64encode(om_pw.encode("utf-8")).decode()
            try:
                om_res = None
                # Probe seeded OpenMetadata admin email aliases across container versions.
                for om_email in ("admin@open-metadata.org", "admin@localhost", "admin@eduoss.local"):
                    # Post Base64-encoded admin credentials to OpenMetadata login API.
                    cand = requests.post(
                        f"{OPENMETADATA_URL}/api/v1/users/login",
                        json={"email": om_email, "password": pw_b64},
                        timeout=10,
                    )
                    # Stop on first successful login response (200 OK).
                    om_res = cand
                    if cand.ok:
                        break
                # Raise on non-2xx login responses and extract JWT access/refresh tokens.
                assert om_res is not None
                om_res.raise_for_status()
                tokens = om_res.json()
                # OpenMetadata's React SPA stores Zustand auth state under `localStorage['om-session']`.
                state_json = json.dumps(
                    {
                        # Persist OIDC access/refresh token fields inside Zustand `state` schema.
                        "state": {
                            "oidcIdToken": str(tokens.get("accessToken", "")),
                            "refreshTokenKey": str(tokens.get("refreshToken", "")),
                        },
                        "version": 0,
                    }
                )
                # Return a minimal HTML trampoline that seeds `om-session` in `localStorage`
                # and replaces history with `/my-data` so back-button skips the bridge.
                bridge_html = (
                    "<!doctype html><html><head><meta charset='utf-8'></head><body>"
                    "<script>try{localStorage.setItem('om-session',"
                    + json.dumps(state_json)
                    # Replace history entry so Back button never replays the SSO trampoline.
                    + ");}catch(e){}window.location.replace('/my-data');</script>"
                    "</body></html>"
                )
                # Serve the trampoline page; browser JS writes `om-session` and redirects.
                self._send_bytes(bridge_html.encode("utf-8"), "text/html; charset=utf-8")
                return
            except requests.RequestException:
                # Fall back to OpenMetadata login page if API login fails.
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", "/signin")
                self.end_headers()
                return
        # Route 5: Platform Landing Portal (`/portal`), routed from `/` by Caddy.
        if clean_path in {"/portal", "/portal/"}:
            # Caddy passes `X-Eduoss-Portal-Mode` and `X-Eduoss-Domain` so the portal
            # builds accurate single-host or subdomain deep links.
            portal_mode = self.headers.get("X-Eduoss-Portal-Mode", "").strip().lower()
            portal_domain = self.headers.get("X-Eduoss-Domain", "").strip() or None
            # Render RBAC-filtered Portal tiles and live calendar strip HTML.
            portal_html = render_portal_html(
                role=role,
                domain=portal_domain,
                subdomain_mode=(portal_mode == "subdomains"),
            )
            # Send UTF-8 rendered HTML response for the Portal root page.
            self._send_bytes(portal_html.encode("utf-8"), "text/html; charset=utf-8")
            return
        # Route 6: Role-scoped recent chat history and dynamic 2x2 starter questions.
        if clean_path == "/api/history":
            payload = {"entries": _read_ledger(20, role=role), "starters": _top_starters(role=role)}
            self._send_bytes(json.dumps(payload).encode("utf-8"), "application/json")
            return
        # Route 7: "Where Are We Now?" calendar & survey-cooldown JSON API.
        if clean_path == "/api/calendar":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            # Extract optional `?date=YYYY-MM-DD` or `?quarter=YYYY-QN` query selectors.
            qs = parse_qs(_urlparse(self.path).query)
            dt_arg = (qs.get("date") or [None])[0]
            q_arg = (qs.get("quarter") or [None])[0]
            # Compute DuckDB/fallback calendar JSON and send serialized response.
            cal_payload = get_institutional_calendar_context(target_date=dt_arg, quarter_label=q_arg)
            self._send_bytes(json.dumps(cal_payload, default=str).encode("utf-8"), "application/json")
            return
        # Route 8: Cookbook CMS session capabilities and active tab inventory.
        if clean_path == "/cookbook-api/session":
            # Load `build_cookbook.py` dynamically so live tab limits stay authoritative.
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            tabs_info = build_mod["get_cookbook_tab_summary"]()
            # Emit caller role, edit permission flag, and active tab summary JSON.
            self._send_bytes(
                json.dumps({"role": role, "can_edit": role in COOKBOOK_EDIT_ROLES, **tabs_info}).encode("utf-8"),
                "application/json",
            )
            return
        # Route 9: Cookbook CMS raw Markdown fetch for inline editor modal.
        if clean_path == "/cookbook-api/page":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            # Only Admin and IR Analyst roles may inspect or edit Cookbook Markdown sources.
            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook editing requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            qs = parse_qs(_urlparse(self.path).query)
            # Extract relative page path and verify it belongs to editable pages whitelist.
            rel_path = (qs.get("path") or [""])[0].strip()
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            # Only allow reading pages explicitly whitelisted as editable by `build_cookbook.py`.
            editable = set(build_mod["get_editable_cookbook_pages"]())
            if rel_path not in editable:
                # Reject locked/generated paths with 400 Bad Request before touching disk.
                self._send_bytes(b'{"error":"Page is generated or not editable."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            target = (COOKBOOK_SOURCE_DIR / rel_path).resolve()
            # Resolve symlinks/`..` and assert containment inside `COOKBOOK_SOURCE_DIR`.
            if not str(target).startswith(str(COOKBOOK_SOURCE_DIR.resolve())) or not target.is_file():
                self._send_bytes(b'{"error":"Cookbook source page not found."}', "application/json", HTTPStatus.NOT_FOUND)
                return
            # Return raw Markdown content plus whether the page supports Reset to Baseline.
            generated_pages = set(build_mod.get("GENERATED_COOKBOOK_PAGES", ()))
            # Read UTF-8 Markdown from disk and return JSON payload for inline editor modal.
            self._send_bytes(
                json.dumps(
                    {
                        # Include path, raw Markdown body, and generated-page reset flag.
                        "path": rel_path,
                        "content": target.read_text(encoding="utf-8"),
                        # Tell editor whether "Reset to Baseline" button should be shown.
                        "is_generated": rel_path in generated_pages,
                    }
                ).encode("utf-8"),
                "application/json",
            )
            return
        # Route 10: Asynchronous EduAI job status polling endpoint (`/api/jobs/<id>`).
        if clean_path.startswith("/api/jobs/"):
            job_id = clean_path.split("/api/jobs/", 1)[1].strip("/")
            status, job_payload = get_job_queue().get_job(job_id, caller_role=role)
            # `default=str` safely serializes any Decimal/date values in SQL preview rows.
            self._send_bytes(json.dumps(job_payload, default=str).encode("utf-8"), "application/json", status)
            return
        # Default GET route renders the EduAI chat SPA with role badge and dynamic starters.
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
            # Append new custom tab entry, scaffold `index.md`, and rebuild static site.
            tab_list.append({"slug": slug, "title": title, "path": rel_path})
            tabs_file.parent.mkdir(parents=True, exist_ok=True)
            tabs_file.write_text(json.dumps(tab_list, indent=2) + "\n", encoding="utf-8")
            # Create starter Markdown `index.md` for new custom tab if absent.
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(
                    f"# {title}\n\n## Overview\n\nAdd certified recipes, governance rules, or runbooks for **{title}** here.\n",
                    encoding="utf-8",
                )
            build_mod["main"]()
        # Log creation event and return new tab URL to browser editor.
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
                target.write_text(
                    f"# {title}\n\n## Overview\n\nAdd your institutional documentation or SQL recipes here.\n",
                    encoding="utf-8",
                )
            build_mod["main"]()
        # Log creation event and return relative page path.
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
        # Return parent section URL so the UI redirects away from the deleted page.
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
        # Log tab deletion and return root Cookbook redirect target.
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
        self._send_bytes(json.dumps({"status": "reset", "path": rel_path, "content": refreshed}).encode("utf-8"), "application/json")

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
        # Verify requested page is editable and resolves inside `COOKBOOK_SOURCE_DIR`.
        build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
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
        # Log publish event and acknowledge save to browser editor.
        log_event(LOGGER, logging.INFO, "Cookbook page published", path=rel_path, role=role)
        self._send_bytes(json.dumps({"status": "published", "path": rel_path}).encode("utf-8"), "application/json")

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
                    "steward": steward,
                    "superset_url": superset_url,
                }
            ).encode("utf-8")
            self._send_bytes(out, "application/json")
        except ValueError as exc:
            # Return HTTP 400 when SQL validation rejects the escalation draft.
            out = json.dumps({"error": str(exc)}).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.BAD_REQUEST)
        except requests.RequestException as exc:
            out = json.dumps({"error": str(exc)}).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.BAD_GATEWAY)

    def _handle_eduai_query(self, role: str, question: str) -> None:
        """Run synchronous sensitivity pre-flight and enqueue valid questions onto the FIFO worker.

        Args:
            role: Verified caller RBAC role.
            question: Trimmed natural-language user question.
        """
        ai_enabled, disabled_msg = is_eduai_enabled_for_role(role)
        if not ai_enabled:
            _append_ledger(
                {
                    "timestamp_utc": datetime.now(UTC).isoformat(),
                    "role": role,
                    "question": question,
                    "sql": "",
                    "row_count": 0,
                    "status": f"disabled: {disabled_msg}",
                }
            )
            out = json.dumps({"error": disabled_msg}).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.SERVICE_UNAVAILABLE)
            return

        if not question:
            out = json.dumps({"error": "Question cannot be empty."}).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.BAD_REQUEST)
            return

        # Fast synchronous sensitivity/RBAC pre-flight rejects adversarial probes before queueing.
        mod = runpy.run_path(str(AI_MOD_PATH))
        try:
            mod["_preflight_question_check"](question, role=role)
        except ValueError as exc:
            # Record blocked adversarial probe in SHA-256 audit ledger and return safe reformulation.
            verdict = getattr(exc, "verdict", None)
            safe_ref = str(getattr(exc, "safe_reformulation", "") or "")
            _append_ledger(
                {
                    "timestamp_utc": datetime.now(UTC).isoformat(),
                    "role": role,
                    "question": question,
                    "sql": "",
                    "row_count": 0,
                    "decider": verdict,
                    "safe_reformulation": safe_ref,
                    "status": f"blocked: {exc}",
                }
            )
            # Return HTTP 400 with safe reformulation guidance and Decider verdict.
            out = json.dumps(
                {
                    "error": str(exc),
                    "safe_reformulation": safe_ref,
                    "decider": verdict,
                }
            ).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.BAD_REQUEST)
            return

        # Enqueue validated question onto bounded FIFO worker (`202 Accepted` or `429`).
        accepted, queue_payload = get_job_queue().enqueue(role=role, question=question)
        if not accepted:
            # Return HTTP 429 with `Retry-After` header when bounded FIFO queue is full.
            out = json.dumps(queue_payload).encode("utf-8")
            self._send_bytes(
                out,
                "application/json",
                HTTPStatus.TOO_MANY_REQUESTS,
                extra_headers={"Retry-After": str(queue_payload.get("retry_after", 5))},
            )
            return
        self._send_bytes(
            json.dumps(queue_payload).encode("utf-8"),
            "application/json",
            HTTPStatus.ACCEPTED,
        )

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
            "/cookbook-api/create-tab": self._handle_cookbook_create_tab,
            "/cookbook-api/create": self._handle_cookbook_create_page,
            "/cookbook-api/delete-page": self._handle_cookbook_delete_page,
            "/cookbook-api/delete-tab": self._handle_cookbook_delete_tab,
            "/cookbook-api/reset": self._handle_cookbook_reset,
            "/cookbook-api/save": self._handle_cookbook_save,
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
