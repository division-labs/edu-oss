"""Modern interactive chat UI for non-technical campus users querying the sensitivity-gated local AI."""

from __future__ import annotations

import hashlib
import html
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
from collections.abc import Callable, Sequence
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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.brand_tokens import BRAND_PALETTE, FLAT_PILL_BUTTONS, FONT_SANS, KANBAN_STATUS_PILLS


def _origin_for_prefixed_url(url: str, path_prefix: str) -> str:
    """Strip a single-host path prefix (e.g. /helpdesk, /superset) to obtain the root origin."""
    parsed = urlparse(url)
    if parsed.path.rstrip("/") == path_prefix and parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url.rstrip("/")


AI_MOD_PATH = Path(__file__).resolve().parent / "eduai_engine.py"
SUPERSET_MOD_PATH = Path(__file__).resolve().parents[1] / "superset" / "bootstrap_superset.py"
COOKBOOK_MOD_PATH = Path(__file__).resolve().parents[2] / "05-service-delivery-and-pm" / "ticketing" / "build_cookbook.py"
SURVEY_GUARD_PATH = Path(__file__).resolve().parents[2] / "05-service-delivery-and-pm" / "ticketing" / "survey_calendar_guard.py"
BI_DUCKDB_PATH = Path(os.getenv("DUCKDB_PATH", str(Path(__file__).resolve().parents[2] / "data" / "university_lakehouse_bi.duckdb")))
COOKBOOK_SOURCE_DIR = Path(__file__).resolve().parents[2] / "docs" / "cookbook"
COOKBOOK_EDIT_LOCK = threading.Lock()
COOKBOOK_EDIT_ROLES = frozenset({"admin", "ir_analyst_user"})
_SCRIPTS_DIR = str(Path(__file__).resolve().parents[2] / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from runtime_secrets import get_secret
from structured_log import get_logger, get_request_id, log_event, set_request_id

LOGGER = get_logger("eduoss.eduai")
FRAPPE_URL = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
FRAPPE_PUBLIC_URL = os.getenv("FRAPPE_PUBLIC_URL", FRAPPE_URL).rstrip("/")
FRAPPE_PUBLIC_ORIGIN = _origin_for_prefixed_url(FRAPPE_PUBLIC_URL, "/helpdesk")
SUPERSET_URL = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
SUPERSET_PUBLIC_URL = os.getenv("SUPERSET_PUBLIC_URL", SUPERSET_URL).rstrip("/")
SUPERSET_PUBLIC_ORIGIN = _origin_for_prefixed_url(SUPERSET_PUBLIC_URL, "/superset")
OPENMETADATA_URL = os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585").rstrip("/")
LEDGER_PATH = Path(__file__).resolve().parents[2] / "data" / "exports" / "ai_query_ledger.jsonl"
AUDIT_PATH = Path(__file__).resolve().parents[2] / "data" / "exports" / "ai_query_audit.jsonl"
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


def _read_ledger(limit: int = 20, role: str | None = None) -> list[dict[str, object]]:
    if not LEDGER_PATH.exists():
        return []
    lines = [ln for ln in LEDGER_PATH.read_text(encoding="utf-8").splitlines() if ln.strip()]
    entries: list[dict[str, object]] = []
    for ln in lines:
        try:
            item = dict(json.loads(ln))
        except json.JSONDecodeError:
            continue
        if role is None or item.get("role") == role:
            entries.append(item)
    return list(reversed(entries[-limit:]))


def _canonical_entry_hash(entry_without_sig: dict[str, object]) -> str:
    payload = json.dumps(entry_without_sig, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _last_audit_hash(audit_path: Path) -> str:
    if not audit_path.exists():
        return "GENESIS"
    lines = [ln for ln in audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        return "GENESIS"
    try:
        last = dict(json.loads(lines[-1]))
        if isinstance(last.get("entry_sha256"), str):
            return str(last["entry_sha256"])
    except json.JSONDecodeError:
        pass
    return hashlib.sha256(lines[-1].encode("utf-8")).hexdigest()


def _rotate_audit_if_needed(audit_path: Path, max_bytes: int | None = None) -> str:
    limit = AUDIT_MAX_BYTES if max_bytes is None else max_bytes
    if not audit_path.exists() or audit_path.stat().st_size < limit:
        return _last_audit_hash(audit_path)

    prev_hash = _last_audit_hash(audit_path)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    archive_path = audit_path.with_name(f"{audit_path.stem}.{stamp}{audit_path.suffix}")
    os.replace(audit_path, archive_path)

    # Prune rotated audit archives exceeding retention age or count.
    archives = sorted(audit_path.parent.glob(f"{audit_path.stem}.*{audit_path.suffix}"))
    cutoff = datetime.now(UTC) - timedelta(days=AUDIT_RETENTION_DAYS)
    kept: list[Path] = []
    for arc in archives:
        mtime = datetime.fromtimestamp(arc.stat().st_mtime, tz=UTC)
        if mtime < cutoff:
            arc.unlink(missing_ok=True)
        else:
            kept.append(arc)
    if len(kept) > AUDIT_MAX_ARCHIVES:
        for old_arc in kept[: len(kept) - AUDIT_MAX_ARCHIVES]:
            old_arc.unlink(missing_ok=True)
    return prev_hash


def verify_audit_chain(audit_path: Path = AUDIT_PATH) -> tuple[bool, int]:
    r"""Verify SHA-256 hash chaining across rotated archives and the active audit log."""
    files = sorted(audit_path.parent.glob(f"{audit_path.stem}.*{audit_path.suffix}"))
    if audit_path.exists():
        files.append(audit_path)
    if not files:
        return True, 0

    expected_prev = "GENESIS"
    chain_started = False
    count = 0
    for fpath in files:
        for ln in fpath.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                rec = dict(json.loads(ln))
            except json.JSONDecodeError:
                return False, count
            if "entry_sha256" not in rec and "prev_sha256" not in rec:
                if chain_started:
                    return False, count
                expected_prev = hashlib.sha256(ln.encode("utf-8")).hexdigest()
                count += 1
                continue
            chain_started = True
            sig = rec.pop("entry_sha256", None)
            if rec.get("prev_sha256") != expected_prev:
                return False, count
            if sig != _canonical_entry_hash(rec):
                return False, count
            expected_prev = str(sig)
            count += 1
    return True, count


def _append_ledger(entry: dict[str, object]) -> None:
    role = str(entry.get("role", DEFAULT_ROLE))
    with LEDGER_LOCK:
        LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        # 1. Tamper-evident hash-chained audit log with size/age rotation
        prev_hash = _rotate_audit_if_needed(AUDIT_PATH)
        audit_rec: dict[str, object] = {**entry, "prev_sha256": prev_hash}
        audit_rec["entry_sha256"] = _canonical_entry_hash(audit_rec)
        with AUDIT_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(audit_rec) + "\n")
        # 2. Rolling 20-entry UI ledger scoped per role
        all_entries = _read_ledger(limit=200, role=None)
        same_role = [e for e in all_entries if e.get("role") == role][:19]
        other_roles = [e for e in all_entries if e.get("role") != role]
        trimmed = [*list(reversed(other_roles + same_role)), entry]
        LEDGER_PATH.write_text("\n".join(json.dumps(e) for e in trimmed) + "\n", encoding="utf-8")


def _top_starters(role: str | None = None) -> list[str]:
    entries = _read_ledger(limit=20, role=role)
    counts = Counter(str(e["question"]) for e in entries if e.get("status") == "ok" and e.get("question"))
    top = [q for q, _ in counts.most_common(4)]
    for fallback in DEFAULT_STARTERS:
        if len(top) >= 4:
            break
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
    .portal-pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      height: 28px;
      padding: 0 12px;
      border-radius: 999px;
      background: #ffffff;
      border: 1px solid var(--border-strong);
      color: var(--text);
      font-size: 0.76rem;
      font-weight: 500;
      text-decoration: none;
      white-space: nowrap;
      transition: background 0.14s, border-color 0.14s;
    }
    .portal-pill:hover { background: var(--surface); border-color: rgba(15, 23, 42, 0.22); }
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
        <a class="portal-pill" id="eduaiPortalLink" href="/" title="Up to edu-oss Platform Portal"><span>Portal</span><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.72;" aria-hidden="true"><path d="M7 17 17 7M7 7h10v10"/></svg></a>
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
    (function () {
      const pl = document.getElementById("eduaiPortalLink");
      if (pl && window.location.hostname.startsWith("eduai.")) {
        pl.href = window.location.protocol + "//" + window.location.hostname.slice("eduai.".length) + "/";
      }
    })();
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
    r"""Create a Sandbox Saved Query in Superset SQL Lab so IR can visualize and adjust the SQL."""
    try:
        sup_mod = runpy.run_path(str(SUPERSET_MOD_PATH))
        client = sup_mod["SupersetClient"](
            SUPERSET_URL,
            os.getenv("SUPERSET_USER", "admin"),
            get_secret("SUPERSET_PASSWORD", "admin"),
        )
        db_id = client.ensure_database(
            "eduoss_duckdb_bi",
            "duckdb:////app/data/university_lakehouse_bi.duckdb",
        )
        schema = "main_gold" if "main_gold." in sql.lower() else "main_semantic"
        label = f"[Sandbox] {(question or 'EduAI Query')[:55]}"
        sq_id = client.ensure_saved_query(
            label=label,
            db_id=db_id,
            schema=schema,
            sql=sql,
            description=(
                f"AI Sandbox draft for role '{role}'. Question: {question} | "
                f"OpenMetadata: {OPENMETADATA_URL}/ | Frappe Helpdesk: {FRAPPE_URL}/helpdesk"
            ),
        )
        return f"{SUPERSET_PUBLIC_ORIGIN}/sqllab/?savedQueryId={sq_id}"
    except (requests.RequestException, KeyError, ValueError):
        return None


def _resolve_steward_for_sql(sql: str) -> tuple[str, str]:
    r"""Map generated SQL to the owning Domain Steward & Frappe queue per OpenMetadata governance."""
    s = sql.lower()
    if "mart_course_bottlenecks" in s:
        return "Provost_Academic_Affairs", "ir-steward-curriculum"
    if "mart_census_control_totals" in s or "sem_enrollment_kpis" in s or "dim_academic_calendar" in s:
        return "University_Registrar", "ir-steward-registrar"
    if "mart_net_tuition_aid" in s:
        return "CFO_Budget", "ir-core-analytics"
    return "IR_Director", "ir-core-analytics"


FRAPPE_ROLE_EMAILS: dict[str, str] = {
    "admin": "admin@eduoss.local",
    "provost_user": "provost_user@eduoss.local",
    "dean_eng_user": "dean_eng_user@eduoss.local",
    "ir_analyst_user": "ir_analyst@eduoss.local",
}


def _submit_to_frappe(role: str, question: str, sql: str, superset_url: str | None = None) -> tuple[str, str]:
    steward, queue = _resolve_steward_for_sql(sql)
    sess = requests.Session()
    sess.post(
        f"{FRAPPE_URL}/api/method/login",
        data={"usr": os.getenv("FRAPPE_USER", "Administrator"), "pwd": get_secret("FRAPPE_PASSWORD", "admin")},
        timeout=10,
    ).raise_for_status()
    sup_line = f"\n\nSuperset SQL Lab Draft:\n{superset_url}" if superset_url else ""
    links = (
        f"\nSuperset Certified Dashboard:\n{SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/\n"
        f"OpenMetadata Governance Catalog:\n{OPENMETADATA_URL}/"
    )
    q_snip = (question or "Sandbox Query")[:48]
    raised_by = FRAPPE_ROLE_EMAILS.get(role, f"{role}@eduoss.local")
    res = sess.post(
        f"{FRAPPE_URL}/api/resource/HD Ticket",
        json={
            "subject": f"[P3_Standard] AI Sandbox Verification ({steward}): {q_snip}",
            "description": (
                f"Owning Domain Steward: {steward}\nQuestion:\n{question}\n\n"
                f"Generated SQL (Sandbox):\n{sql}{sup_line}{links}"
            ),
            "priority": "Medium",
            "agent_group": queue,
            "ticket_type": "Ad-Hoc Data Request",
            "raised_by": raised_by,
        },
        timeout=10,
    )
    res.raise_for_status()
    return str(res.json()["data"]["name"]), steward


def _default_ai_runner(question: str, role: str) -> dict[str, object]:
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
        self.max_queue = max(1, max_queue)
        self.max_workers = max(1, max_workers)
        self.ttl_seconds = max(1, ttl_seconds)
        self._runner = runner or _default_ai_runner
        self._queue: queue.Queue[str] = queue.Queue(maxsize=self.max_queue)
        self._jobs: dict[str, dict[str, object]] = {}
        self._pending_ids: list[str] = []
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._workers: list[threading.Thread] = []
        for idx in range(self.max_workers):
            t = threading.Thread(target=self._worker_loop, name=f"eduai-worker-{idx}", daemon=True)
            t.start()
            self._workers.append(t)

    def _evict_expired_locked(self, now_ts: float) -> None:
        expired: list[str] = []
        for jid, rec in self._jobs.items():
            finished_at = rec.get("finished_at_mono")
            if isinstance(finished_at, (int, float)) and (now_ts - float(finished_at)) > self.ttl_seconds:
                expired.append(jid)
        for jid in expired:
            self._jobs.pop(jid, None)

    def enqueue(self, role: str, question: str) -> tuple[bool, dict[str, object]]:
        job_id = uuid.uuid4().hex
        now_mono = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now_mono)
            try:
                self._queue.put_nowait(job_id)
            except queue.Full:
                return False, {
                    "error": "EduAI request queue is full; please retry shortly.",
                    "retry_after": 5,
                }
            self._pending_ids.append(job_id)
            pos = len(self._pending_ids)
            self._jobs[job_id] = {
                "job_id": job_id,
                "role": role,
                "question": question,
                "status": "queued",
                "stage": "Queued",
                "position": pos,
                "created_at": datetime.now(UTC).isoformat(),
                "created_at_mono": now_mono,
                "started_at_mono": None,
                "finished_at_mono": None,
                "result": None,
                "error": None,
                "safe_reformulation": "",
                "decider": None,
                "http_status": None,
            }
            return True, {"job_id": job_id, "status": "queued", "position": pos}

    def get_job(self, job_id: str, caller_role: str) -> tuple[int, dict[str, object]]:
        now_mono = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now_mono)
            rec = self._jobs.get(job_id)
            if rec is None:
                return HTTPStatus.NOT_FOUND, {"error": "Job not found or expired."}
            if rec["role"] != caller_role:
                return HTTPStatus.FORBIDDEN, {"error": "Forbidden: job belongs to a different role."}
            pos = (
                self._pending_ids.index(job_id) + 1
                if job_id in self._pending_ids and rec["status"] == "queued"
                else 0
            )
            elapsed_ms: int | None = None
            finished_at = rec.get("finished_at_mono")
            created_at = rec.get("created_at_mono")
            if isinstance(finished_at, (int, float)) and isinstance(created_at, (int, float)):
                elapsed_ms = int((float(finished_at) - float(created_at)) * 1000)
            return HTTPStatus.OK, {
                "job_id": rec["job_id"],
                "role": rec["role"],
                "status": rec["status"],
                "stage": rec["stage"],
                "position": pos,
                "result": rec["result"],
                "error": rec["error"],
                "safe_reformulation": rec.get("safe_reformulation", ""),
                "decider": rec.get("decider"),
                "http_status": rec["http_status"],
                "elapsed_ms": elapsed_ms,
            }

    def _worker_loop(self) -> None:
        while not (self._stop_event.is_set() and self._queue.empty()):
            try:
                job_id = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                with self._lock:
                    rec = self._jobs.get(job_id)
                    if rec is None:
                        continue
                    if job_id in self._pending_ids:
                        self._pending_ids.remove(job_id)
                    rec["status"] = "running"
                    rec["stage"] = "Generating SQL & querying DuckDB"
                    rec["started_at_mono"] = time.monotonic()
                    role = str(rec["role"])
                    question = str(rec["question"])

                try:
                    res = self._runner(question, role)
                    _append_ledger(
                        {
                            "timestamp_utc": datetime.now(UTC).isoformat(),
                            "role": role,
                            "question": question,
                            "sql": res.get("sql", ""),
                            "row_count": res.get("row_count", 0),
                            "decider": res.get("decider"),
                            "status": "ok",
                        }
                    )
                    with self._lock:
                        if job_id in self._jobs:
                            self._jobs[job_id]["status"] = "completed"
                            self._jobs[job_id]["stage"] = "Completed"
                            self._jobs[job_id]["result"] = res
                            self._jobs[job_id]["decider"] = res.get("decider")
                            self._jobs[job_id]["http_status"] = int(HTTPStatus.OK)
                            self._jobs[job_id]["finished_at_mono"] = time.monotonic()
                except requests.RequestException as exc:
                    with self._lock:
                        if job_id in self._jobs:
                            self._jobs[job_id]["status"] = "failed"
                            self._jobs[job_id]["stage"] = "Failed"
                            self._jobs[job_id]["error"] = str(exc)
                            self._jobs[job_id]["http_status"] = int(HTTPStatus.BAD_GATEWAY)
                            self._jobs[job_id]["finished_at_mono"] = time.monotonic()
                except (ValueError, duckdb.Error) as exc:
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
                    with self._lock:
                        if job_id in self._jobs:
                            self._jobs[job_id]["status"] = "failed"
                            self._jobs[job_id]["stage"] = "Blocked"
                            self._jobs[job_id]["error"] = str(exc)
                            self._jobs[job_id]["safe_reformulation"] = safe_ref
                            self._jobs[job_id]["decider"] = verdict
                            self._jobs[job_id]["http_status"] = int(HTTPStatus.BAD_REQUEST)
                            self._jobs[job_id]["finished_at_mono"] = time.monotonic()
            finally:
                self._queue.task_done()

    def shutdown(self, timeout: float = 10.0) -> None:
        self._stop_event.set()
        deadline = time.monotonic() + timeout
        for t in self._workers:
            remaining = max(0.05, deadline - time.monotonic())
            t.join(timeout=remaining)


_JOB_QUEUE: EduAIJobQueue | None = None
_JOB_QUEUE_LOCK = threading.Lock()


def get_job_queue() -> EduAIJobQueue:
    global _JOB_QUEUE
    with _JOB_QUEUE_LOCK:
        if _JOB_QUEUE is None:
            _JOB_QUEUE = EduAIJobQueue()
        return _JOB_QUEUE


def get_institutional_calendar_context(
    target_date: str | None = None,
    quarter_label: str | None = None,
    duckdb_path: Path | None = None,
) -> dict[str, object]:
    r"""Return 'Where Are We Now?' planning calendar state and overlapping events for a date or quarter."""
    from datetime import date as _date

    resolved_dt = _date.today()
    if target_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", target_date.strip()):
        try:
            resolved_dt = _date.fromisoformat(target_date.strip())
        except ValueError:
            pass
    elif quarter_label and re.fullmatch(r"\d{4}-Q[1-4]", quarter_label.strip().upper()):
        q_yr_s, q_num_s = quarter_label.strip().upper().split("-Q", 1)
        q_month = (int(q_num_s) - 1) * 3 + 1
        resolved_dt = _date(int(q_yr_s), q_month, 15)

    cal_q = (resolved_dt.month - 1) // 3 + 1
    cal_q_label = f"{resolved_dt.year}-Q{cal_q}"
    fy_num = resolved_dt.year + 1 if resolved_dt.month >= 7 else resolved_dt.year
    fy_label = f"FY{str(fy_num)[-2:]}"
    fy_q = ((resolved_dt.month - 7 + 12) % 12) // 3 + 1
    fy_q_label = f"{fy_label}-Q{fy_q}"
    is_leap = (resolved_dt.year % 4 == 0 and resolved_dt.year % 100 != 0) or (resolved_dt.year % 400 == 0)

    summary: dict[str, object] = {
        "calendar_date": resolved_dt.isoformat(),
        "calendar_quarter_label": cal_q_label,
        "fiscal_year": fy_num,
        "fiscal_year_label": fy_label,
        "fiscal_quarter_label": fy_q_label,
        "planning_cycle_code": f"IP-{fy_label}",
        "term_code": None,
        "term_phase_code": "PLANNED_HORIZON",
        "days_from_census": None,
        "is_leap_year": is_leap,
        "is_campus_break_or_closure": False,
        "is_instructional_day": False,
        "active_planning_event_count": 0,
        "active_events": [],
        "quarter_events": [],
        "upcoming_events": [],
        "cooldown_instruments": [],
        "conflict_alerts": [],
        "planned_downtime_alerts": [],
        "source": "seed_fallback",
    }

    db_candidate = duckdb_path or BI_DUCKDB_PATH
    if db_candidate.is_file():
        con = duckdb.connect(str(db_candidate), read_only=True)
        try:
            has_cal = con.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = 'main_semantic' AND table_name = 'sem_institutional_calendar'"
            ).fetchone()
            has_ev = con.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = 'main_gold' AND table_name = 'fct_institutional_planning_events'"
            ).fetchone()
            if has_cal and has_cal[0] > 0:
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
                    [resolved_dt.isoformat()],
                ).fetchone()
                if row:
                    summary["term_code"] = row[0]
                    summary["term_phase_code"] = row[1]
                    summary["days_from_census"] = row[2]
                    summary["calendar_quarter_label"] = row[3]
                    summary["fiscal_year"] = int(row[4])
                    summary["fiscal_year_label"] = row[5]
                    summary["fiscal_quarter_label"] = row[6]
                    summary["planning_cycle_code"] = row[7]
                    summary["is_leap_year"] = bool(row[8])
                    summary["is_campus_break_or_closure"] = bool(row[9])
                    summary["is_instructional_day"] = bool(row[10])
                    summary["cooldown_instruments"] = [x.strip() for x in str(row[11] or "").split("|") if x.strip()]
                    summary["active_planning_event_count"] = int(row[12] or 0)
                    summary["source"] = "lakehouse_duckdb"
            if has_ev and has_ev[0] > 0:
                active_rows = con.execute(
                    """
                    SELECT DISTINCT event_id, event_category, event_name, event_owner,
                           CAST(start_date AS VARCHAR), CAST(end_date AS VARCHAR),
                           instrument_code, CAST(cooldown_end_date AS VARCHAR)
                    FROM main_gold.fct_institutional_planning_events
                    WHERE CAST(? AS DATE) BETWEEN start_date AND end_date
                    ORDER BY event_category, start_date, event_name
                    """,
                    [resolved_dt.isoformat()],
                ).fetchall()
                summary["active_events"] = [
                    {
                        "event_id": r[0],
                        "event_category": r[1],
                        "event_name": r[2],
                        "event_owner": r[3],
                        "start_date": r[4],
                        "end_date": r[5],
                        "instrument_code": r[6],
                        "cooldown_end_date": r[7],
                    }
                    for r in active_rows
                ]
                q_start = _date(resolved_dt.year, (cal_q - 1) * 3 + 1, 1)
                q_end = _date(resolved_dt.year + (1 if cal_q == 4 else 0), 1 if cal_q == 4 else cal_q * 3 + 1, 1) - timedelta(days=1)
                q_rows = con.execute(
                    """
                    SELECT DISTINCT event_id, event_category, event_name, event_owner,
                           CAST(start_date AS VARCHAR), CAST(end_date AS VARCHAR),
                           instrument_code, CAST(cooldown_end_date AS VARCHAR)
                    FROM main_gold.fct_institutional_planning_events
                    WHERE start_date <= CAST(? AS DATE) AND end_date >= CAST(? AS DATE)
                    ORDER BY start_date, event_category, event_name
                    """,
                    [q_end.isoformat(), q_start.isoformat()],
                ).fetchall()
                summary["quarter_events"] = [
                    {
                        "event_id": r[0],
                        "event_category": r[1],
                        "event_name": r[2],
                        "event_owner": r[3],
                        "start_date": r[4],
                        "end_date": r[5],
                        "instrument_code": r[6],
                        "cooldown_end_date": r[7],
                    }
                    for r in q_rows
                ]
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
                    [resolved_dt.isoformat()],
                ).fetchall()
                summary["upcoming_events"] = [
                    {
                        "event_id": r[0],
                        "event_category": r[1],
                        "event_name": r[2],
                        "event_owner": r[3],
                        "start_date": r[4],
                        "end_date": r[5],
                        "instrument_code": r[6],
                        "cooldown_end_date": r[7],
                    }
                    for r in up_rows
                ]
                has_conf = con.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema = 'main_gold' AND table_name = 'fct_survey_calendar_conflicts'"
                ).fetchone()
                if has_conf and has_conf[0] > 0:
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
                        [resolved_dt.isoformat(), resolved_dt.isoformat()],
                    ).fetchall()
                    summary["conflict_alerts"] = [
                        {
                            "instrument_code": r[0],
                            "event_name": r[1],
                            "start_date": r[2],
                            "conflict_details": r[3],
                        }
                        for r in conf_rows
                    ]
                # Surface ONLY non-routine planned downtime exceptions (never repeating daily jobs)
                has_ref = con.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema = 'main_semantic' AND table_name = 'sem_data_refresh_calendar'"
                ).fetchone()
                if has_ref and has_ref[0] > 0:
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
                        [resolved_dt.isoformat(), resolved_dt.isoformat()],
                    ).fetchall()
                    summary["planned_downtime_alerts"] = [
                        {
                            "data_element_id": r[0],
                            "calendar_date": r[1],
                            "scheduled_time_local": r[2],
                            "expected_downtime_minutes": int(r[3] or 0),
                            "visible_roles": r[4],
                        }
                        for r in dt_rows
                    ]
                return summary
        finally:
            con.close()

    if SURVEY_GUARD_PATH.is_file():
        guard_mod = runpy.run_path(str(SURVEY_GUARD_PATH))
        all_ev = guard_mod["load_planning_events_fallback"](min_year=resolved_dt.year - 1, max_year=resolved_dt.year + 1)
        q_start = _date(resolved_dt.year, (cal_q - 1) * 3 + 1, 1).isoformat()
        q_end = (_date(resolved_dt.year + (1 if cal_q == 4 else 0), 1 if cal_q == 4 else cal_q * 3 + 1, 1) - timedelta(days=1)).isoformat()
        dt_s = resolved_dt.isoformat()
        active_list: list[dict[str, object]] = []
        quarter_list: list[dict[str, object]] = []
        cooldown_list: list[str] = []
        for ev in all_ev:
            s_s, e_s = str(ev["start_date"]), str(ev["end_date"])
            if s_s <= dt_s <= e_s:
                active_list.append(ev)
                if ev.get("event_category") == "BREAK_CLOSURE":
                    summary["is_campus_break_or_closure"] = True
            if ev.get("cooldown_end_date") and e_s < dt_s <= str(ev["cooldown_end_date"]) and ev.get("instrument_code"):
                cooldown_list.append(str(ev["instrument_code"]))
            if s_s <= q_end and e_s >= q_start:
                quarter_list.append(ev)
        summary["active_events"] = active_list
        summary["quarter_events"] = sorted(quarter_list, key=lambda x: (str(x["start_date"]), str(x["event_name"])))
        summary["upcoming_events"] = sorted(
            [ev for ev in all_ev if str(ev["start_date"]) > dt_s],
            key=lambda x: (str(x["start_date"]), str(x["event_name"])),
        )[:6]
        summary["cooldown_instruments"] = sorted(set(cooldown_list))
        summary["active_planning_event_count"] = len(active_list)
    return summary


_MLFLOW_HEALTH_CACHE: tuple[float, bool] = (0.0, False)


def _is_mlflow_enabled() -> bool:
    raw = os.getenv("EDUOSS_ML_ENABLED", "").strip().lower()
    if raw in {"0", "false", "no"}:
        return False
    if raw in {"1", "true", "yes"}:
        return True
    if raw == "auto":
        global _MLFLOW_HEALTH_CACHE
        now = time.monotonic()
        cached_at, cached_val = _MLFLOW_HEALTH_CACHE
        if now - cached_at < 15.0:
            return cached_val
        tracking_uri = os.getenv("MLFLOW_TRACKING_URI", "http://mlflow:5000/mlflow").strip().rstrip("/")
        health_url = f"{tracking_uri}/health" if tracking_uri.endswith("/mlflow") else f"{tracking_uri}/mlflow/health"
        ok = False
        try:
            resp = requests.get(health_url, timeout=0.6)
            ok = resp.status_code == 200
        except requests.RequestException:
            ok = False
        _MLFLOW_HEALTH_CACHE = (now, ok)
        return ok
    return True


def render_portal_html(
    role: str,
    eduoss_env: str | None = None,
    domain: str | None = None,
    subdomain_mode: bool = False,
) -> str:
    r"""Render the lightweight EduOSS Platform Landing Portal (`/` behind Caddy)."""
    active_env = (eduoss_env or os.getenv("EDUOSS_ENV", EDUOSS_ENV)).strip().lower() or "dev"
    sec_prof = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if active_env == "production" else EDUOSS_SECURITY_PROFILE).strip().lower()
    use_demo_sso = active_env in {"demo", "dev"} and sec_prof != "standup"
    raw_domain = (domain or os.getenv("EDUOSS_DOMAIN", "localhost")).strip() or "localhost"
    base_domain = raw_domain if re.fullmatch(r"[A-Za-z0-9.-]{1,253}", raw_domain) else "localhost"

    ml_enabled = _is_mlflow_enabled()

    def svc_href(subpath: str, subdomain: str, subdomain_path: str = "/") -> str:
        if subdomain_mode and base_domain not in {"localhost", "127.0.0.1"}:
            suffix = subdomain_path if subdomain_path.startswith("/") else f"/{subdomain_path}"
            return f"https://{subdomain}.{base_domain}{suffix}"
        return subpath

    icons: dict[str, str] = {
        "ai": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9L12 3z"/><path d="M5 18l.9 2.1L8 21l-2.1.9L5 24l-.9-2.1L2 21l2.1-.9L5 18z"/></svg>',
        "bi": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><rect x="7" y="10" width="3" height="7" rx="1"/><rect x="12" y="6" width="3" height="11" rx="1"/><rect x="17" y="13" width="3" height="4" rx="1"/></svg>',
        "helpdesk": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v3a2 2 0 0 0 0 4v3a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-3a2 2 0 0 0 0-4V7z"/><path d="M9 10h6"/><path d="M9 14h4"/></svg>',
        "kanban": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/><path d="M15 4v16"/></svg>',
        "gov": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="M9 12l2 2 4-4"/></svg>',
        "docs": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>',
        "elt": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><circle cx="12" cy="18" r="3"/><path d="M8.5 7.5L11 15"/><path d="M15.5 7.5L13 15"/></svg>',
        "dba": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="6" rx="2"/><rect x="3" y="14" width="18" height="6" rx="2"/><path d="M7 7h.01"/><path d="M7 17h.01"/></svg>',
        "ide": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
        "ml": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/></svg>',
    }

    featured_consoles = [
        ("EduAI", "Ask campus data questions in plain English — local Text-to-SQL gated by L1/L2 governance & sqlglot AST.", svc_href("/eduai/", "eduai"), "AI · L1/L2", "Ollama · L1/L2 AST", "ai", {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"}, None),
        ("Apache Superset", "Institutionally Certified multi-tab executive dashboards with college-scoped RLS & FERPA n < 10 suppression.", svc_href("/superset/", "superset"), "BI · Certified", "6 Tabs · College RLS", "bi", {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"}, None),
    ]
    workspace_consoles = [
        (
            "Frappe Helpdesk",
            "4-Tier SLAs, data requests & Knowledge Base",
            svc_href("/sso/frappe" if use_demo_sso else "/helpdesk", "helpdesk", "/helpdesk"),
            "ITSM · Desk",
            "helpdesk",
            {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"},
            None,
        ),
        (
            "EduOSS Kanban",
            "Scrumban WIP limits, steward queues & triage",
            svc_href(
                "/sso/frappe?rd=/app/hd-ticket/view/kanban/EduOSS%20Triage%20Board"
                if use_demo_sso
                else "/app/hd-ticket/view/kanban/EduOSS%20Triage%20Board",
                "helpdesk",
                "/app/hd-ticket/view/kanban/EduOSS%20Triage%20Board",
            ),
            "ITSM · Kanban",
            "kanban",
            {"admin", "ir_analyst_user"},
            None,
        ),
        ("OpenMetadata", "Catalog, Business Glossary, lineage & FERPA tags", svc_href("/sso/openmetadata" if use_demo_sso else "/governance/", "governance"), "Governance", "gov", {"admin", "provost_user", "ir_analyst_user"}, None),
        ("EduOSS Cookbook", "5-tab SQL recipes, data catalog, SOPs & live editor", svc_href("/cookbook/", "cookbook"), "Docs · SOPs", "docs", {"admin", "provost_user", "dean_eng_user", "ir_analyst_user"}, None),
    ]
    engineering_consoles = [
        ("Dagster OSS", "Medallion ELT pipelines & calendar sensors", svc_href("/dagster/", "dagster"), "ELT · Ops", "elt", {"admin", "ir_analyst_user"}, None),
        (
            "Tabularis",
            "Postgres Direct, PgBouncer & DuckDB BI"
            if role == "admin"
            else "Read-only PgBouncer & DuckDB BI studio",
            svc_href("/dba/", "dba"),
            "DBM · Admin" if role == "admin" else "DBM · Read-Only",
            "dba",
            {"admin", "ir_analyst_user"},
            None,
        ),
        ("VSCodium", "Python 3.12 ML, Jupyter, dbt & SQLFluff IDE", svc_href("/ide/?folder=/home/eduoss/workspace", "ide"), "IDE · ML/dbt", "ide", {"admin", "ir_analyst_user"}, None),
        (
            "MLflow",
            "XGBoost tracking, SHAP cards & S3 models"
            if ml_enabled
            else "Requires Docker VM >= 10 GiB (--profile ml)",
            svc_href("/mlflow/", "mlflow"),
            "ML · Registry",
            "ml",
            {"admin", "ir_analyst_user"} if ml_enabled else set(),
            None,
        ),
    ]

    def _render_hero_cards() -> str:
        out: list[str] = []
        for idx, (title, desc, href, tag, meta_note, icon_key, allowed_roles, _) in enumerate(featured_consoles):
            svg = icons.get(icon_key, "")
            tone = "hero-ai" if idx == 0 else "hero-bi"
            if role in allowed_roles:
                out.append(
                    f"""<a class="card-hero {tone}" href="{html.escape(href)}">
          <div class="hero-top">
            <div class="hero-brand">
              <span class="app-icon app-icon-lg">{svg}</span>
              <div>
                <div class="card-title">{html.escape(title)}</div>
                <div class="hero-meta">{html.escape(meta_note)}</div>
              </div>
            </div>
            <span class="badge">{html.escape(tag)}</span>
          </div>
          <p class="card-desc">{html.escape(desc)}</p>
          <div class="hero-foot"><span>Open console</span><span aria-hidden="true">&rarr;</span></div>
        </a>"""
                )
            else:
                out.append(
                    f"""<div class="card-hero {tone} card-disabled" aria-disabled="true">
          <div class="hero-top">
            <div class="hero-brand">
              <span class="app-icon app-icon-lg">{svg}</span>
              <div>
                <div class="card-title">{html.escape(title)}</div>
                <div class="hero-meta">{html.escape(meta_note)}</div>
              </div>
            </div>
            <span class="badge badge-disabled">Restricted</span>
          </div>
          <p class="card-desc">{html.escape(desc)}</p>
        </div>"""
                )
        return "\n".join(out)

    def _render_list_rows(console_list: Sequence[tuple[str, str, str, str, str, set[str], tuple[str, str] | None]]) -> str:
        out: list[str] = []
        for title, desc, href, tag, icon_key, allowed_roles, sub_action in console_list:
            svg = icons.get(icon_key, "")
            if role in allowed_roles:
                sub_html = (
                    f'<a class="row-pill-link" href="{html.escape(sub_action[1])}">{html.escape(sub_action[0])}</a>'
                    if sub_action
                    else ""
                )
                out.append(
                    f"""<div class="app-row">
          <a class="app-row-main" href="{html.escape(href)}">
            <span class="app-icon">{svg}</span>
            <span class="app-row-text">
              <span class="app-row-title">{html.escape(title)}</span>
              <span class="app-row-desc">{html.escape(desc)}</span>
            </span>
          </a>
          <div class="app-row-actions">
            {sub_html}
            <a class="app-row-badge-link" href="{html.escape(href)}" tabindex="-1" aria-hidden="true"><span class="badge">{html.escape(tag)}</span><span class="chev">&rsaquo;</span></a>
          </div>
        </div>"""
                )
            else:
                req_label = (
                    "Profile: ml"
                    if not allowed_roles
                    else ("Admin / Analyst" if "provost_user" not in allowed_roles else "Provost+")
                )
                out.append(
                    f"""<div class="app-row card-disabled" aria-disabled="true" title="{html.escape(req_label)}">
          <div class="app-row-main">
            <span class="app-icon">{svg}</span>
            <span class="app-row-text">
              <span class="app-row-title">{html.escape(title)}</span>
              <span class="app-row-desc">{html.escape(desc)}</span>
            </span>
          </div>
          <div class="app-row-actions">
            <span class="badge badge-disabled">{html.escape(req_label)}</span>
          </div>
        </div>"""
                )
        return "\n".join(out)

    hero_cards_html = _render_hero_cards()
    workspace_cards_html = _render_list_rows(workspace_consoles)
    engineering_cards_html = _render_list_rows(engineering_consoles)
    cal_ctx = get_institutional_calendar_context()
    cal_api_href = svc_href("/eduai/api/calendar", "eduai") if not (subdomain_mode and base_domain not in {"localhost", "127.0.0.1"}) else f"https://eduai.{base_domain}/api/calendar"
    cal_active_raw = cal_ctx.get("active_events", [])
    cal_active: list[dict[str, object]] = cal_active_raw if isinstance(cal_active_raw, list) else []
    cal_upcoming_raw = cal_ctx.get("upcoming_events", [])
    cal_upcoming: list[dict[str, object]] = cal_upcoming_raw if isinstance(cal_upcoming_raw, list) else []
    if not cal_upcoming:
        cal_quarter_raw = cal_ctx.get("quarter_events", [])
        cal_dt_s = str(cal_ctx.get("calendar_date", ""))
        cal_upcoming = [
            ev
            for ev in (cal_quarter_raw if isinstance(cal_quarter_raw, list) else [])
            if str(ev.get("start_date", "")) > cal_dt_s
        ]
    cooldown_raw = cal_ctx.get("cooldown_instruments", [])
    cooldown_items: list[str] = [str(x) for x in cooldown_raw] if isinstance(cooldown_raw, list) else []
    conflict_raw = cal_ctx.get("conflict_alerts", [])
    conflict_items: list[dict[str, object]] = conflict_raw if isinstance(conflict_raw, list) else []

    from datetime import date as _date

    ref_dt = _date.fromisoformat(str(cal_ctx.get("calendar_date", _date.today().isoformat())))

    def _fmt_short_range(start_s: str, end_s: str) -> str:
        try:
            sd = _date.fromisoformat(start_s)
            ed = _date.fromisoformat(end_s)
            if sd == ed:
                return sd.strftime("%b %-d")
            if sd.month == ed.month and sd.year == ed.year:
                return f"{sd.strftime('%b %-d')}–{ed.day}"
            return f"{sd.strftime('%b %-d')} – {ed.strftime('%b %-d')}"
        except ValueError:
            return f"{start_s} .. {end_s}"

    def _rel_badge(start_s: str, end_s: str, is_active: bool) -> tuple[str, bool]:
        try:
            sd = _date.fromisoformat(start_s)
            ed = _date.fromisoformat(end_s)
            if is_active:
                rem = (ed - ref_dt).days
                if rem == 0:
                    return ("Ends today", True)
                if rem <= 3:
                    return (f"{rem}d left", True)
                return ("Active", False)
            diff = (sd - ref_dt).days
            if diff == 1:
                return ("Tomorrow", True)
            if diff <= 7:
                return (f"In {diff}d", True)
            return (f"In {diff}d", False)
        except ValueError:
            return ("", False)

    cat_labels: dict[str, str] = {
        "STRATEGY_ACCRED": "Strategy",
        "BREAK_CLOSURE": "Break",
        "STATUTORY_FILING": "Filing",
        "BUDGET_BOARD": "Budget",
        "ACADEMIC": "Academic",
        "SURVEY_IRB": "Survey",
    }

    def _render_cal_chips(events_list: list[dict[str, object]], empty_msg: str, *, is_active: bool) -> str:
        if not events_list:
            return f'<span class="cal-empty">{html.escape(empty_msg)}</span>'
        items: list[str] = []
        for ev in events_list[:3]:
            raw_cat = str(ev.get("event_category", "PLANNING"))
            cat = cat_labels.get(raw_cat, raw_cat.replace("_", " ").title())
            nm = str(ev.get("event_name", ""))
            st_s = str(ev.get("start_date", ""))
            en_s = str(ev.get("end_date", ""))
            rng = _fmt_short_range(st_s, en_s)
            rel_txt, is_soon = _rel_badge(st_s, en_s, is_active=is_active)
            if is_soon:
                rel_cls = "cal-rel cal-rel-high"
                dot_cls = "cal-dot cal-dot-high"
            elif raw_cat == "STATUTORY_FILING":
                rel_cls = "cal-rel cal-rel-med"
                dot_cls = "cal-dot cal-dot-med"
            else:
                rel_cls = "cal-rel"
                dot_cls = "cal-dot"
            items.append(
                f'<div class="cal-item"><span class="cal-tag"><span class="{dot_cls}" aria-hidden="true"></span>{html.escape(cat)}</span>'
                f'<span class="cal-name" title="{html.escape(nm)}">{html.escape(nm)}</span>'
                f'<span class="cal-meta"><span class="cal-dates">{html.escape(rng)}</span>'
                + (f'<span class="{rel_cls}">{html.escape(rel_txt)}</span>' if rel_txt else "")
                + "</span></div>"
            )
        return "".join(items)

    active_cal_html = _render_cal_chips(cal_active, "No active milestones", is_active=True)
    quarter_cal_html = _render_cal_chips(cal_upcoming, "No upcoming milestones", is_active=False)

    alert_pills: list[str] = []
    alert_level = "high"
    if conflict_items:
        alert_pills.append(f"{len(conflict_items)} Survey Conflict{'s' if len(conflict_items) > 1 else ''}")
        alert_level = "urgent"
    dt_alerts_raw = cal_ctx.get("planned_downtime_alerts", [])
    dt_alerts: list[dict[str, object]] = dt_alerts_raw if isinstance(dt_alerts_raw, list) else []
    for dt_ev in dt_alerts:
        vis = {r.strip() for r in str(dt_ev.get("visible_roles", "admin")).split(",") if r.strip()}
        if "all" in vis or role in vis:
            alert_pills.append(f"Planned Maintenance {dt_ev.get('calendar_date', '')}")
            break
    if cal_ctx.get("is_campus_break_or_closure"):
        alert_pills.append("Campus Break / Closure")
    if cooldown_items:
        alert_pills.append(f"30d Cooldown: {', '.join(cooldown_items)}")
    for ev in cal_upcoming[:4]:
        try:
            days_until = (_date.fromisoformat(str(ev.get("start_date", ""))) - ref_dt).days
        except ValueError:
            days_until = 999
        cat = str(ev.get("event_category", ""))
        if cat == "BREAK_CLOSURE" and 0 < days_until <= 3:
            alert_pills.append(f"Break in {days_until}d")
            break
        if cat == "STATUTORY_FILING" and 0 < days_until <= 14:
            alert_pills.append(f"Statutory filing in {days_until}d")
            break

    issue_cls = "badge-urgent" if alert_level == "urgent" else "badge-warn"
    issue_badge_html = (
        f'<span class="badge {issue_cls}" id="edu-cal-issue">{html.escape(" · ".join(alert_pills[:2]))}</span>'
        if alert_pills
        else '<span class="badge badge-ok" id="edu-cal-issue">On track</span>'
    )
    term_badge = str(cal_ctx.get("term_code") or "Planned Horizon")
    p_urg = KANBAN_STATUS_PILLS["urgent"]
    p_high = KANBAN_STATUS_PILLS["high"]
    p_med = KANBAN_STATUS_PILLS["medium"]
    p_low = KANBAN_STATUS_PILLS["low"]
    p_neu = KANBAN_STATUS_PILLS["neutral"]

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>edu-oss · Platform Portal</title>
  <style>
    :root {{
      --bg: {BRAND_PALETTE["bg"]};
      --surface: {BRAND_PALETTE["surface"]};
      --surface-muted: rgba(255, 255, 255, 0.65);
      --border: {BRAND_PALETTE["border"]};
      --border-strong: {BRAND_PALETTE["border_strong"]};
      --ink: {BRAND_PALETTE["ink"]};
      --text: {BRAND_PALETTE["text"]};
      --muted: {BRAND_PALETTE["muted"]};
      --accent: {BRAND_PALETTE["accent"]};
      --accent-soft: {p_med.bg};
      --accent-border: {p_med.border};
      --ok: {BRAND_PALETTE["ok"]};
    }}
    * {{ box-sizing: border-box; }}
    html, body {{ min-height: 100vh; }}
    body {{
      margin: 0;
      padding: clamp(1.35rem, 3vh, 2.2rem) 2rem 2rem;
      display: flex;
      align-items: flex-start;
      justify-content: center;
      font-family: {FONT_SANS};
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
      -webkit-font-smoothing: antialiased;
      text-rendering: optimizeLegibility;
    }}
    .wrap {{ width: 100%; max-width: 1080px; margin: 0 auto; }}
    .masthead {{
      padding-bottom: 0.95rem;
      border-bottom: 1px solid var(--border);
      margin-bottom: 1.05rem;
    }}
    .masthead-bar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 0.75rem;
      padding-bottom: 0.65rem;
      margin-bottom: 0.78rem;
      border-bottom: 1px solid var(--border);
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.7rem;
      letter-spacing: 0.06em;
      text-transform: uppercase;
    }}
    .org-mark {{ font-weight: 600; color: var(--accent); }}
    .status-dot {{
      display: inline-flex;
      align-items: center;
      gap: 0.42rem;
      color: var(--muted);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Inter", "Segoe UI", sans-serif;
      text-transform: none;
      letter-spacing: 0;
      font-size: 0.78rem;
      font-weight: 500;
    }}
    .status-dot::before {{
      content: "";
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--ok);
    }}
    .masthead-main {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 1.25rem;
    }}
    .title-block {{ max-width: 580px; }}
    h1 {{
      margin: 0 0 0.45rem;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", "Segoe UI", sans-serif;
      font-size: 1.9rem;
      font-weight: 650;
      letter-spacing: -0.028em;
      color: var(--ink);
      line-height: 1.12;
    }}
    .lead {{ margin: 0; color: var(--muted); font-size: 0.91rem; line-height: 1.48; }}
    .controls {{ display: flex; flex-wrap: wrap; align-items: center; gap: 0.55rem; }}
    .status-group {{
      display: inline-flex;
      align-items: center;
      background: {FLAT_PILL_BUTTONS["standard"].bg};
      border: 1px solid {FLAT_PILL_BUTTONS["standard"].border};
      border-radius: 999px;
      padding: 0.34rem 0.85rem;
      font-size: 0.78rem;
      font-weight: 500;
      color: var(--ink);
      gap: 0.7rem;
    }}
    .pill {{ display: inline-flex; align-items: center; gap: 0.32rem; }}
    .pill strong {{ color: var(--muted); font-weight: 500; }}
    .status-sep {{ width: 1px; height: 12px; background: var(--border-strong); }}
    .btn-out {{
      text-decoration: none;
      background: {FLAT_PILL_BUTTONS["standard"].bg};
      color: {FLAT_PILL_BUTTONS["standard"].fg};
      border: 1px solid {FLAT_PILL_BUTTONS["standard"].border};
      border-radius: 999px;
      padding: 0.35rem 0.9rem;
      font-size: 0.78rem;
      font-weight: 500;
      transition: background 0.14s ease;
    }}
    .btn-out:hover {{
      background: {FLAT_PILL_BUTTONS["standard"].hover_bg};
    }}
    .section {{ margin-top: 0; }}
    .sec-head {{ margin-bottom: 1.1rem; }}
    .sec-kicker {{
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.68rem;
      font-weight: 600;
      letter-spacing: 0.07em;
      text-transform: uppercase;
      color: var(--accent);
      margin-bottom: 0.2rem;
    }}
    h2 {{
      margin: 0 0 0.25rem;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", "Segoe UI", sans-serif;
      font-size: 1.18rem;
      font-weight: 600;
      letter-spacing: -0.018em;
      color: var(--ink);
    }}
    .sub {{ margin: 0; color: var(--muted); font-size: 0.87rem; }}
    .grid-hero {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 0.85rem;
      margin-bottom: 0.85rem;
    }}
    .bento-pair {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 0.85rem;
      align-items: stretch;
    }}
    @media (max-width: 860px) {{
      body {{ padding: 1.5rem 1.15rem 2rem; }}
      .grid-hero, .bento-pair {{ grid-template-columns: 1fr; }}
    }}
    .card-hero {{
      position: relative;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      text-decoration: none;
      color: inherit;
      border: 1px solid var(--border);
      border-radius: 15px;
      padding: 1.05rem 1.25rem 0.92rem;
      background: #ffffff;
      box-shadow: 0 1px 3px rgba(15, 23, 42, 0.03);
      transition: transform 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
    }}
    .hero-ai, .hero-bi {{
      background: #ffffff;
    }}
    .card-hero:hover {{
      transform: translateY(-2px);
      border-color: var(--border-strong);
      box-shadow: 0 10px 24px rgba(15, 23, 42, 0.065);
    }}
    .card-hero:hover .app-icon-lg {{
      color: var(--accent);
      background: var(--accent-soft);
      border-color: var(--accent-border);
    }}
    .hero-top {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 0.75rem;
      margin-bottom: 0.55rem;
    }}
    .hero-brand {{
      display: flex;
      align-items: center;
      gap: 0.75rem;
    }}
    .hero-meta {{
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.66rem;
      letter-spacing: 0.03em;
      color: var(--muted);
      margin-top: 0.08rem;
    }}
    .card-hero .card-title {{
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", sans-serif;
      font-weight: 650;
      font-size: 1.06rem;
      letter-spacing: -0.022em;
      color: var(--ink);
    }}
    .card-hero .card-desc {{
      margin: 0;
      color: var(--muted);
      font-size: 0.82rem;
      line-height: 1.44;
    }}
    .hero-foot {{
      display: flex;
      align-items: center;
      justify-content: flex-end;
      gap: 0.3rem;
      margin-top: 0.6rem;
      font-size: 0.75rem;
      font-weight: 600;
      color: var(--accent);
      opacity: 0.85;
      transition: opacity 0.16s ease, transform 0.16s ease;
    }}
    .card-hero:hover .hero-foot {{ opacity: 1; transform: translateX(2px); }}
    .bento-module {{
      background: #ffffff;
      border: 1px solid var(--border);
      border-radius: 15px;
      padding: 0.78rem 1rem 0.5rem;
      box-shadow: 0 1px 3px rgba(15, 23, 42, 0.025);
      display: flex;
      flex-direction: column;
    }}
    .module-head {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0 0.25rem 0.5rem;
      border-bottom: 1px solid var(--border);
      margin-bottom: 0.25rem;
    }}
    .module-kicker {{
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.65rem;
      font-weight: 600;
      letter-spacing: 0.07em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .app-list {{
      display: flex;
      flex-direction: column;
    }}
    .app-row {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
      padding: 0.48rem 0.4rem;
      border-radius: 10px;
      transition: background 0.14s ease;
    }}
    .app-row + .app-row {{
      border-top: 1px solid rgba(15, 23, 42, 0.045);
    }}
    .app-row:not(.card-disabled):hover {{
      background: #f8fafc;
    }}
    .app-row:not(.card-disabled):hover .app-icon {{
      color: var(--accent);
      background: var(--accent-soft);
      border-color: var(--accent-border);
    }}
    .app-row-main {{
      display: flex;
      align-items: center;
      gap: 0.78rem;
      text-decoration: none;
      color: inherit;
      flex: 1;
      min-width: 0;
    }}
    .app-row-text {{
      display: flex;
      flex-direction: column;
      min-width: 0;
    }}
    .app-row-title {{
      font-weight: 600;
      font-size: 0.9rem;
      letter-spacing: -0.012em;
      color: var(--ink);
      line-height: 1.25;
    }}
    .app-row-desc {{
      font-size: 0.77rem;
      color: var(--muted);
      line-height: 1.35;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }}
    .app-row-actions {{
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      flex-shrink: 0;
    }}
    .app-row-badge-link {{
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      text-decoration: none;
      color: inherit;
    }}
    .chev {{
      color: #9ca3af;
      font-size: 1rem;
      line-height: 1;
      transition: transform 0.14s ease, color 0.14s ease;
    }}
    .app-row:not(.card-disabled):hover .chev {{
      color: var(--accent);
      transform: translateX(2px);
    }}
    .row-pill-link {{
      font-size: 0.69rem;
      font-weight: 600;
      padding: 0.16rem 0.52rem;
      border-radius: 999px;
      background: #f8fafc;
      border: 1px solid var(--border-strong);
      color: var(--ink);
      text-decoration: none;
      white-space: nowrap;
      transition: background 0.14s ease, border-color 0.14s ease, color 0.14s ease;
    }}
    .row-pill-link:hover {{
      background: var(--accent-soft);
      border-color: var(--accent-border);
      color: var(--accent);
    }}
    .card-disabled {{
      opacity: 0.5;
      filter: grayscale(0.75);
      cursor: not-allowed;
      pointer-events: none;
      user-select: none;
    }}
    .app-icon {{
      width: 34px;
      height: 34px;
      border-radius: 9px;
      background: #f8fafc;
      border: 1px solid rgba(15, 23, 42, 0.07);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      color: var(--ink);
      flex-shrink: 0;
      transition: color 0.16s ease, background 0.16s ease, border-color 0.16s ease;
    }}
    .app-icon svg {{ width: 17px; height: 17px; }}
    .app-icon-lg {{
      width: 42px;
      height: 42px;
      border-radius: 11px;
    }}
    .app-icon-lg svg {{ width: 20px; height: 20px; }}
    .badge {{
      font-family: {FONT_SANS};
      font-size: 0.68rem;
      font-weight: 600;
      padding: 0.16rem 0.54rem;
      border-radius: 999px;
      background: {p_med.bg};
      border: 1px solid {p_med.border};
      color: {p_med.fg};
      white-space: nowrap;
      letter-spacing: 0.005em;
    }}
    .badge-neutral {{
      background: {p_neu.bg};
      border-color: {p_neu.border};
      color: {p_neu.fg};
    }}
    .badge-urgent {{
      background: {p_urg.bg};
      border-color: {p_urg.border};
      color: {p_urg.fg};
    }}
    .badge-warn {{
      background: {p_high.bg};
      border-color: {p_high.border};
      color: {p_high.fg};
    }}
    .badge-ok {{
      background: {p_low.bg};
      border-color: {p_low.border};
      color: {p_low.fg};
    }}
    .badge-disabled {{
      background: rgba(15, 23, 42, 0.05);
      border-color: rgba(15, 23, 42, 0.09);
      color: #6b7280;
    }}
    .cal-strip {{
      margin-bottom: 0.95rem;
      background: #ffffff;
      border: 1px solid var(--border);
      border-radius: 15px;
      padding: 0.9rem 1.2rem 0.95rem;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.025);
    }}
    .cal-bar {{
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      align-items: center;
      gap: 1.25rem;
      padding-bottom: 0.72rem;
      border-bottom: 1px solid var(--border);
      margin-bottom: 0.72rem;
    }}
    @media (max-width: 720px) {{
      .cal-bar {{ grid-template-columns: 1fr; gap: 0.65rem; }}
    }}
    .cal-head-left {{
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
      min-width: 0;
    }}
    .cal-top-row {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.55rem;
    }}
    .cal-label {{
      font-weight: 600;
      font-size: 0.9rem;
      color: var(--ink);
      letter-spacing: -0.015em;
      white-space: nowrap;
    }}
    .cal-meta-strip {{
      display: inline-flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem;
      font-size: 0.77rem;
      font-weight: 500;
      font-variant-numeric: tabular-nums;
      color: var(--muted);
    }}
    .cal-meta-strip strong {{
      color: var(--ink);
      font-weight: 600;
    }}
    .cal-sep {{
      width: 1px;
      height: 11px;
      background: var(--border-strong);
      display: inline-block;
    }}
    .cal-badges {{ display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; }}
    .cal-controls {{ display: flex; gap: 0.42rem; align-items: center; justify-self: end; flex-shrink: 0; }}
    .cal-input {{
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.24rem 0.55rem;
      font-size: 0.75rem;
      font-family: inherit;
      font-variant-numeric: tabular-nums;
      background: #fafafa;
      color: var(--ink);
    }}
    .cal-reset-btn {{
      width: 28px;
      height: 28px;
      padding: 0;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: #fafafa;
      color: var(--ink);
      cursor: pointer;
      transition: background 0.14s ease, border-color 0.14s ease, opacity 0.14s ease;
    }}
    .cal-reset-btn:hover:not(:disabled) {{
      background: #ffffff;
      border-color: var(--border-strong);
    }}
    .cal-reset-btn:disabled {{
      opacity: 0.32;
      color: var(--muted);
      cursor: default;
    }}
    .cal-reset-btn svg {{ width: 14px; height: 14px; }}
    .cal-cols {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 1.5rem;
    }}
    @media (max-width: 760px) {{ .cal-cols {{ grid-template-columns: 1fr; gap: 0.85rem; }} }}
    .cal-subhead {{
      font-family: "SF Mono", "Menlo", ui-monospace, monospace;
      font-size: 0.64rem;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--muted);
      margin-bottom: 0.35rem;
    }}
    .cal-list {{ display: flex; flex-direction: column; min-height: 90px; }}
    .cal-item {{
      display: grid;
      grid-template-columns: 4.5rem 1fr auto;
      gap: 0.65rem;
      align-items: center;
      font-size: 0.79rem;
      line-height: 1.3;
      height: 30px;
      padding: 0 0.15rem;
    }}
    .cal-item + .cal-item {{
      border-top: 1px solid rgba(15, 23, 42, 0.05);
    }}
    .cal-tag {{
      display: inline-flex;
      align-items: center;
      gap: 0.36rem;
      font-size: 0.73rem;
      font-weight: 500;
      color: var(--muted);
      white-space: nowrap;
    }}
    .cal-dot {{
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: #9ca3af;
      flex-shrink: 0;
    }}
    .cal-dot-med {{ background: {p_med.fg}; }}
    .cal-dot-high {{ background: {p_high.fg}; }}
    .cal-name {{ color: var(--ink); font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .cal-meta {{ display: inline-flex; align-items: center; gap: 0.42rem; white-space: nowrap; }}
    .cal-dates {{ font-size: 0.73rem; color: var(--muted); }}
    .cal-rel {{
      font-size: 0.66rem;
      font-weight: 600;
      color: var(--muted);
    }}
    .cal-rel-med {{
      color: {p_med.fg};
    }}
    .cal-rel-high {{
      padding: 0.08rem 0.44rem;
      border-radius: 999px;
      background: {p_high.bg};
      border: 1px solid {p_high.border};
      color: {p_high.fg};
    }}
    .cal-empty {{ font-size: 0.78rem; color: var(--muted); padding: 0.35rem 0; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header class="masthead">
      <div class="masthead-bar">
        <span class="org-mark">division-labs / edu-oss</span>
        <span class="status-dot">Zero-Trust OIDC Ingress &middot; L1/L2 BI Perimeter</span>
      </div>
      <div class="masthead-main">
        <div class="title-block">
          <h1>edu-oss Platform Portal</h1>
          <p class="lead">Higher-Education Dual-Server Data Lakehouse, Governance, Certified BI, Statutory Reporting &amp; Local AI</p>
        </div>
        <div class="controls">
          <div class="status-group">
            <span class="pill"><strong>Env</strong>{html.escape(active_env)}</span>
            <span class="status-sep" aria-hidden="true"></span>
            <span class="pill"><strong>Role</strong>{html.escape(role)}</span>
          </div>
          <a class="btn-out" href="/oauth2/sign_out">Sign out</a>
        </div>
      </div>
    </header>
    <section class="cal-strip" id="edu-calendar-panel" data-api="{html.escape(cal_api_href)}" data-source="dim_institutional_calendar">
      <div class="cal-bar">
        <div class="cal-head-left">
          <div class="cal-top-row">
            <span class="cal-label">Where Are We Now?</span>
            {issue_badge_html}
          </div>
          <div class="cal-meta-strip" id="edu-cal-badges">
            <strong id="edu-cal-date">{html.escape(ref_dt.strftime("%b %-d, %Y"))}</strong>
            <span class="cal-sep" aria-hidden="true"></span>
            <span><span id="edu-cal-fq">{html.escape(str(cal_ctx["fiscal_quarter_label"]))}</span> &middot; <span id="edu-cal-cq">{html.escape(str(cal_ctx["calendar_quarter_label"]))}</span></span>
            <span class="cal-sep" aria-hidden="true"></span>
            <span id="edu-cal-cycle">{html.escape(str(cal_ctx["planning_cycle_code"]))}</span>
            <span class="cal-sep" aria-hidden="true"></span>
            <span id="edu-cal-term">{html.escape(term_badge)}</span>
          </div>
        </div>
        <div class="cal-controls">
          <input type="date" class="cal-input" id="edu-cal-date-input" value="{html.escape(str(cal_ctx["calendar_date"]))}" data-initial="{html.escape(str(cal_ctx["calendar_date"]))}" aria-label="Calendar date" />
          <button type="button" class="cal-reset-btn" id="edu-cal-reset-btn" title="Reset to current date" aria-label="Reset to current date" disabled>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>
          </button>
        </div>
      </div>
      <div class="cal-cols">
        <div>
          <div class="cal-subhead">Active</div>
          <div class="cal-list" id="edu-cal-active">{active_cal_html}</div>
        </div>
        <div>
          <div class="cal-subhead">Upcoming (<span id="edu-cal-q-label">{html.escape(str(cal_ctx["calendar_quarter_label"]))}</span>)</div>
          <div class="cal-list" id="edu-cal-quarter">{quarter_cal_html}</div>
        </div>
      </div>
    </section>
    <section class="section">
      <div class="grid-hero">{hero_cards_html}</div>
      <div class="bento-pair">
        <div class="bento-module">
          <div class="module-head">
            <span class="module-kicker">Governance &amp; Service Desk</span>
          </div>
          <div class="app-list">{workspace_cards_html}</div>
        </div>
        <div class="bento-module">
          <div class="module-head">
            <span class="module-kicker">ELT, SQL, IDE &amp; ML</span>
          </div>
          <div class="app-list">{engineering_cards_html}</div>
        </div>
      </div>
    </section>
  </div>
  <script>
  try {{
    if (!window.localStorage.getItem("dagster-theme")) {{
      window.localStorage.setItem("dagster-theme", '"Light"');
    }}
    if (window.localStorage.getItem("_mlflow_dark_mode_toggle_enabled") === null) {{
      window.localStorage.setItem("_mlflow_dark_mode_toggle_enabled", "false");
    }}
    if (!window.localStorage.getItem("databricks-dark-mode-pref")) {{
      window.localStorage.setItem("databricks-dark-mode-pref", "light");
    }}
  }} catch (_e) {{}}
  (function () {{
    var panel = document.getElementById("edu-calendar-panel");
    var inp = document.getElementById("edu-cal-date-input");
    var resetBtn = document.getElementById("edu-cal-reset-btn");
    if (!panel || !inp) return;
    var MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
    var CAT_LABELS = {{
      STRATEGY_ACCRED: "Strategy",
      BREAK_CLOSURE: "Break",
      STATUTORY_FILING: "Filing",
      BUDGET_BOARD: "Budget",
      ACADEMIC: "Academic",
      SURVEY_IRB: "Survey"
    }};
    function esc(s) {{
      return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }}
    function parseIso(s) {{
      var p = String(s || "").split("-");
      return p.length === 3 ? new Date(Number(p[0]), Number(p[1]) - 1, Number(p[2])) : null;
    }}
    function fmtRange(s, e) {{
      var sd = parseIso(s), ed = parseIso(e);
      if (!sd || !ed) return s + " .. " + e;
      if (s === e) return MONTHS[sd.getMonth()] + " " + sd.getDate();
      if (sd.getMonth() === ed.getMonth() && sd.getFullYear() === ed.getFullYear()) {{
        return MONTHS[sd.getMonth()] + " " + sd.getDate() + "\\u2013" + ed.getDate();
      }}
      return MONTHS[sd.getMonth()] + " " + sd.getDate() + " \\u2013 " + MONTHS[ed.getMonth()] + " " + ed.getDate();
    }}
    function relBadge(s, e, refS, isAct) {{
      var sd = parseIso(s), ed = parseIso(e), rd = parseIso(refS);
      if (!sd || !ed || !rd) return ["", false];
      var dayMs = 86400000;
      if (isAct) {{
        var rem = Math.round((ed - rd) / dayMs);
        if (rem === 0) return ["Ends today", true];
        if (rem <= 3) return [rem + "d left", true];
        return ["Active", false];
      }}
      var diff = Math.round((sd - rd) / dayMs);
      if (diff === 1) return ["Tomorrow", true];
      return ["In " + diff + "d", diff <= 3];
    }}
    function renderItem(ev, refS, isAct) {{
      var rawCat = String(ev.event_category || "PLANNING");
      var cat = CAT_LABELS[rawCat] || rawCat.replace(/_/g, " ");
      var rb = relBadge(ev.start_date, ev.end_date, refS, isAct);
      var relCls = rb[1] ? "cal-rel cal-rel-high" : (rawCat === "STATUTORY_FILING" ? "cal-rel cal-rel-med" : "cal-rel");
      var dotCls = rb[1] ? "cal-dot cal-dot-high" : (rawCat === "STATUTORY_FILING" ? "cal-dot cal-dot-med" : "cal-dot");
      var relHtml = rb[0] ? '<span class="' + relCls + '">' + esc(rb[0]) + "</span>" : "";
      return '<div class="cal-item"><span class="cal-tag"><span class="' + dotCls + '" aria-hidden="true"></span>' + esc(cat) + '</span><span class="cal-name" title="' + esc(ev.event_name) + '">' + esc(ev.event_name) + '</span><span class="cal-meta"><span class="cal-dates">' + esc(fmtRange(ev.start_date, ev.end_date)) + "</span>" + relHtml + "</span></div>";
    }}
    function renderList(el, items, emptyMsg, refS, isAct) {{
      if (!items || !items.length) {{
        el.innerHTML = '<span class="cal-empty">' + esc(emptyMsg) + "</span>";
        return;
      }}
      el.innerHTML = items.slice(0, 3).map(function (ev) {{ return renderItem(ev, refS, isAct); }}).join("");
    }}
    function loadDate(dateStr) {{
      if (!dateStr) return;
      if (resetBtn) {{
        resetBtn.disabled = (dateStr === inp.dataset.initial);
      }}
      fetch(panel.dataset.api + "?date=" + encodeURIComponent(dateStr), {{ credentials: "same-origin" }})
        .then(function (r) {{ return r.ok ? r.json() : null; }})
        .then(function (d) {{
          if (!d) return;
          var rd = parseIso(d.calendar_date);
          document.getElementById("edu-cal-date").textContent = rd ? (MONTHS[rd.getMonth()] + " " + rd.getDate() + ", " + rd.getFullYear()) : d.calendar_date;
          document.getElementById("edu-cal-cq").textContent = d.calendar_quarter_label;
          document.getElementById("edu-cal-fq").textContent = d.fiscal_quarter_label;
          document.getElementById("edu-cal-cycle").textContent = d.planning_cycle_code;
          document.getElementById("edu-cal-term").textContent = d.term_code || "Planned Horizon";
          document.getElementById("edu-cal-q-label").textContent = d.calendar_quarter_label;
          var upItems = (d.upcoming_events && d.upcoming_events.length) ? d.upcoming_events : (d.quarter_events || []).filter(function (ev) {{
            return String(ev.start_date || "") > String(d.calendar_date || "");
          }});
          var issueEl = document.getElementById("edu-cal-issue");
          var alerts = [];
          var isUrgent = false;
          if (d.conflict_alerts && d.conflict_alerts.length) {{
            alerts.push(d.conflict_alerts.length + " Survey Conflict" + (d.conflict_alerts.length > 1 ? "s" : ""));
            isUrgent = true;
          }}
          if (d.is_campus_break_or_closure) alerts.push("Campus Break / Closure");
          if (d.cooldown_instruments && d.cooldown_instruments.length) alerts.push("30d Cooldown: " + d.cooldown_instruments.join(", "));
          if (alerts.length) {{
            issueEl.textContent = alerts.slice(0, 2).join(" \\u00b7 ");
            issueEl.className = isUrgent ? "badge badge-urgent" : "badge badge-warn";
          }} else {{
            issueEl.textContent = "On track";
            issueEl.className = "badge badge-ok";
          }}
          renderList(document.getElementById("edu-cal-active"), d.active_events, "No active milestones", d.calendar_date, true);
          renderList(document.getElementById("edu-cal-quarter"), upItems, "No upcoming milestones", d.calendar_date, false);
        }});
    }}
    inp.addEventListener("change", function () {{ loadDate(inp.value); }});
    if (resetBtn) {{
      resetBtn.addEventListener("click", function () {{
        inp.value = inp.dataset.initial || "";
        loadDate(inp.value);
      }});
    }}
  }})();
  </script>
</body>
</html>
"""


def _decode_jwt_claims_unverified(token: str) -> dict[str, object]:
    r"""Extract payload claims from an edge-verified Bearer JWT without accepting unverified client headers."""
    import base64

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
    require_mfa: bool | None = None,
    allowed_acr: set[str] | frozenset[str] | None = None,
    allowed_amr: set[str] | frozenset[str] | None = None,
) -> tuple[bool, str]:
    r"""Enforce explicit `acr`/`amr` MFA claim checks on verified proxy headers/JWTs when MFA is required."""
    env_mode = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
    sec_prof = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else EDUOSS_SECURITY_PROFILE).strip().lower()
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
        claims = _decode_jwt_claims_unverified(auth_hdr[7:].strip())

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
    return False, "Missing required MFA acr/amr claim in OIDC session."


def render_prometheus_metrics() -> str:
    r"""Render lightweight read-only Prometheus gauges for queue depth, BI readiness & audit health (#141)."""
    q = get_job_queue()
    bi_ready = 1 if BI_DUCKDB_PATH.is_file() else 0
    ok_chain, chain_entries = verify_audit_chain(AUDIT_PATH)
    backup_age_hours = -1.0
    backup_dir = Path(__file__).resolve().parents[2] / "data" / "exports" / "backup_heartbeats"
    if backup_dir.is_dir():
        stamps = sorted(backup_dir.glob("*.json"))
        if stamps:
            backup_age_hours = round(max(0.0, (time.time() - stamps[-1].stat().st_mtime) / 3600.0), 3)
    lines = [
        "# HELP eduoss_ai_queue_depth Current queued EduAI Text-to-SQL requests",
        "# TYPE eduoss_ai_queue_depth gauge",
        f"eduoss_ai_queue_depth {q._queue.qsize()}",
        "# HELP eduoss_ai_queue_capacity Configured maximum EduAI FIFO queue size",
        "# TYPE eduoss_ai_queue_capacity gauge",
        f"eduoss_ai_queue_capacity {q.max_queue}",
        "# HELP eduoss_bi_db_ready Whether L1/L2 BI DuckDB snapshot exists on disk (1=ready, 0=missing)",
        "# TYPE eduoss_bi_db_ready gauge",
        f"eduoss_bi_db_ready {bi_ready}",
        "# HELP eduoss_audit_chain_valid Whether EduAI SHA-256 audit log chain verifies cleanly (1=valid, 0=invalid)",
        "# TYPE eduoss_audit_chain_valid gauge",
        f"eduoss_audit_chain_valid {1 if ok_chain else 0}",
        "# HELP eduoss_audit_chain_entries Total entries verified in EduAI SHA-256 audit ledger",
        "# TYPE eduoss_audit_chain_entries gauge",
        f"eduoss_audit_chain_entries {chain_entries}",
        "# HELP eduoss_backup_latest_age_hours Latest recorded backup heartbeat age in hours (-1 if unavailable)",
        "# TYPE eduoss_backup_latest_age_hours gauge",
        f"eduoss_backup_latest_age_hours {backup_age_hours}",
    ]
    return "\n".join(lines) + "\n"


class AssistantHandler(BaseHTTPRequestHandler):
    r"""HTTP handler for the interactive Self-Service IR Assistant Chat UI."""

    def _bind_request_id(self) -> str:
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
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        req_id = get_request_id()
        if req_id:
            self.send_header("X-Request-ID", req_id)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _resolve_role(self) -> str:
        # Role is enforced server-side from verified IdP/proxy assertions or server config, never user-selectable.
        groups_hdr = self.headers.get("X-Auth-Request-Groups", "").strip()
        if groups_hdr:
            for grp in [g.strip().lower() for g in groups_hdr.split(",") if g.strip()]:
                if grp in OIDC_GROUP_ROLE_MAP:
                    return OIDC_GROUP_ROLE_MAP[grp]
        for hdr_name in ("X-Auth-Request-Preferred-Username", "X-Auth-Request-Email"):
            ident = self.headers.get(hdr_name, "").strip().lower()
            if ident and ident in OIDC_IDENTITY_ROLE_MAP:
                return OIDC_IDENTITY_ROLE_MAP[ident]
        hdr_role = self.headers.get("X-Eduoss-Role", "").strip()
        if hdr_role in ALLOWED_ROLES:
            return hdr_role
        return DEFAULT_ROLE

    def _is_standup_mode(self) -> bool:
        active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
        sec_prof = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if active_env == "production" else EDUOSS_SECURITY_PROFILE).strip().lower()
        return active_env == "production" or sec_prof == "standup"

    def do_GET(self) -> None:
        self._bind_request_id()
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/healthz":
            bi_path = Path(__file__).resolve().parents[2] / "data" / "university_lakehouse_bi.duckdb"
            q = get_job_queue()
            health_payload = {
                "status": "ok",
                "service": "eduai",
                "bi_db_ready": bi_path.is_file(),
                "queue_depth": q._queue.qsize(),
            }
            self._send_bytes((json.dumps(health_payload) + "\n").encode("utf-8"), "application/json")
            return
        if clean_path == "/metrics":
            self._send_bytes(render_prometheus_metrics().encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
            return
        mfa_ok, mfa_reason = verify_mfa_claims(self.headers)
        if not mfa_ok:
            self._send_bytes(
                json.dumps({"error": mfa_reason}).encode("utf-8"),
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return
        role = self._resolve_role()
        if clean_path in {"/sso/frappe", "/sso/frappe/"}:
            from urllib.parse import parse_qs, urlparse

            active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
            qs = parse_qs(urlparse(self.path).query)
            raw_rd = (qs.get("rd") or ["/helpdesk"])[0].replace("\r", "").replace("\n", "")
            safe_match = re.fullmatch(r"/(?:helpdesk|app)(?:/[A-Za-z0-9._~/% -]*)?", raw_rd)
            target_rd = safe_match.group(0).replace(" ", "%20") if (safe_match and not raw_rd.startswith("//")) else "/helpdesk"
            if self._is_standup_mode() or active_env not in {"demo", "dev"}:
                self._send_bytes(
                    b'{"error":"Demo SSO password bridge is disabled in standup/production; use native OIDC login."}',
                    "application/json",
                    HTTPStatus.NOT_FOUND,
                )
                return
            fr_creds = {
                "admin": ("admin@eduoss.local", os.getenv("FRAPPE_PASSWORD", "admin")),
                "ir_analyst_user": ("ir_analyst@eduoss.local", os.getenv("FRAPPE_DEMO_PASSWORD", "analyst")),
                "provost_user": ("provost_user@eduoss.local", os.getenv("FRAPPE_PROVOST_PASSWORD", "provost")),
                "dean_eng_user": ("dean_eng_user@eduoss.local", os.getenv("FRAPPE_DEAN_PASSWORD", "deaneng")),
            }
            usr, pwd = fr_creds.get(role, fr_creds["provost_user"])
            set_cookies: list[str] = []
            try:
                fr_sess = requests.Session()
                fr_res = fr_sess.post(f"{FRAPPE_URL}/api/method/login", data={"usr": usr, "pwd": pwd}, timeout=10)
                if fr_res.ok:
                    for c in fr_sess.cookies:
                        set_cookies.append(f"{c.name}={c.value}; Path=/; SameSite=Lax")
            except requests.RequestException:
                pass
            self.send_response(HTTPStatus.FOUND)
            for sc in set_cookies:
                self.send_header("Set-Cookie", sc)
            safe_location = "/login" if not set_cookies else (
                "/helpdesk" if ("\r" in target_rd or "\n" in target_rd) else target_rd
            )
            self.send_header("Location", safe_location)
            self.end_headers()
            return
        if clean_path in {"/sso/openmetadata", "/sso/openmetadata/"}:
            import base64

            active_env = os.getenv("EDUOSS_ENV", EDUOSS_ENV).strip().lower() or "dev"
            if self._is_standup_mode() or active_env not in {"demo", "dev"}:
                self._send_bytes(
                    b'{"error":"Demo SSO password bridge is disabled in standup/production; use native OIDC login."}',
                    "application/json",
                    HTTPStatus.NOT_FOUND,
                )
                return
            if role not in {"admin", "ir_analyst_user", "provost_user"}:
                self.send_response(HTTPStatus.FORBIDDEN)
                self.end_headers()
                return
            pw_b64 = base64.b64encode(b"admin").decode()
            try:
                om_res = None
                for om_email in ("admin@open-metadata.org", "admin@localhost", "admin@eduoss.local"):
                    cand = requests.post(
                        f"{OPENMETADATA_URL}/api/v1/users/login",
                        json={"email": om_email, "password": pw_b64},
                        timeout=10,
                    )
                    om_res = cand
                    if cand.ok:
                        break
                assert om_res is not None
                om_res.raise_for_status()
                tokens = om_res.json()
                state_json = json.dumps(
                    {
                        "state": {
                            "oidcIdToken": str(tokens.get("accessToken", "")),
                            "refreshTokenKey": str(tokens.get("refreshToken", "")),
                        },
                        "version": 0,
                    }
                )
                bridge_html = (
                    "<!doctype html><html><head><meta charset='utf-8'></head><body>"
                    "<script>try{localStorage.setItem('om-session',"
                    + json.dumps(state_json)
                    + ");}catch(e){}window.location.replace('/my-data');</script>"
                    "</body></html>"
                )
                self._send_bytes(bridge_html.encode("utf-8"), "text/html; charset=utf-8")
                return
            except requests.RequestException:
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", "/signin")
                self.end_headers()
                return
        if clean_path in {"/portal", "/portal/"}:
            portal_mode = self.headers.get("X-Eduoss-Portal-Mode", "").strip().lower()
            portal_domain = self.headers.get("X-Eduoss-Domain", "").strip() or None
            portal_html = render_portal_html(
                role=role,
                domain=portal_domain,
                subdomain_mode=(portal_mode == "subdomains"),
            )
            self._send_bytes(portal_html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if clean_path == "/api/history":
            payload = {"entries": _read_ledger(20, role=role), "starters": _top_starters(role=role)}
            self._send_bytes(json.dumps(payload).encode("utf-8"), "application/json")
            return
        if clean_path == "/api/calendar":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            qs = parse_qs(_urlparse(self.path).query)
            dt_arg = (qs.get("date") or [None])[0]
            q_arg = (qs.get("quarter") or [None])[0]
            cal_payload = get_institutional_calendar_context(target_date=dt_arg, quarter_label=q_arg)
            self._send_bytes(json.dumps(cal_payload, default=str).encode("utf-8"), "application/json")
            return
        if clean_path == "/cookbook-api/session":
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            tabs_info = build_mod["get_cookbook_tab_summary"]()
            self._send_bytes(
                json.dumps({"role": role, "can_edit": role in COOKBOOK_EDIT_ROLES, **tabs_info}).encode("utf-8"),
                "application/json",
            )
            return
        if clean_path == "/cookbook-api/page":
            from urllib.parse import parse_qs
            from urllib.parse import urlparse as _urlparse

            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook editing requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            qs = parse_qs(_urlparse(self.path).query)
            rel_path = (qs.get("path") or [""])[0].strip()
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            editable = set(build_mod["get_editable_cookbook_pages"]())
            if rel_path not in editable:
                self._send_bytes(b'{"error":"Page is generated or not editable."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            target = (COOKBOOK_SOURCE_DIR / rel_path).resolve()
            if not str(target).startswith(str(COOKBOOK_SOURCE_DIR.resolve())) or not target.is_file():
                self._send_bytes(b'{"error":"Cookbook source page not found."}', "application/json", HTTPStatus.NOT_FOUND)
                return
            generated_pages = set(build_mod.get("GENERATED_COOKBOOK_PAGES", ()))
            self._send_bytes(
                json.dumps(
                    {
                        "path": rel_path,
                        "content": target.read_text(encoding="utf-8"),
                        "is_generated": rel_path in generated_pages,
                    }
                ).encode("utf-8"),
                "application/json",
            )
            return
        if clean_path.startswith("/api/jobs/"):
            job_id = clean_path.split("/api/jobs/", 1)[1].strip("/")
            status, job_payload = get_job_queue().get_job(job_id, caller_role=role)
            self._send_bytes(json.dumps(job_payload, default=str).encode("utf-8"), "application/json", status)
            return
        rendered = (
            HTML_PAGE.replace("__ACTIVE_ROLE__", role)
            .replace("__STARTERS_JSON__", json.dumps(_top_starters(role=role)))
        )
        self._send_bytes(rendered.encode("utf-8"), "text/html; charset=utf-8")

    def do_POST(self) -> None:
        self._bind_request_id()
        mfa_ok, mfa_reason = verify_mfa_claims(self.headers)
        if not mfa_ok:
            self._send_bytes(
                json.dumps({"error": mfa_reason}).encode("utf-8"),
                "application/json",
                HTTPStatus.FORBIDDEN,
            )
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        role = self._resolve_role()
        question = str(payload.get("question", "")).strip()

        if self.path == "/cookbook-api/create-tab":
            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook tab creation requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            title = re.sub(r"\s+", " ", str(payload.get("title", "")).strip())
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            max_len = int(build_mod["MAX_TAB_TITLE_LEN"])
            max_tabs = int(build_mod["MAX_TAB_SLOTS"])
            if not title or len(title) > max_len:
                self._send_bytes(
                    json.dumps({"error": f"Tab title must be 1-{max_len} characters."}).encode("utf-8"),
                    "application/json",
                    HTTPStatus.BAD_REQUEST,
                )
                return
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "custom-tab"
            rel_path = f"{slug}/index.md"
            target = (COOKBOOK_SOURCE_DIR / rel_path).resolve()
            if not str(target).startswith(str(COOKBOOK_SOURCE_DIR.resolve())):
                self._send_bytes(b'{"error":"Invalid cookbook tab path."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            with COOKBOOK_EDIT_LOCK:
                tabs_summary = build_mod["get_cookbook_tab_summary"]()
                if int(tabs_summary["tab_count"]) >= max_tabs:
                    self._send_bytes(
                        json.dumps({"error": f"Maximum of {max_tabs} Cookbook tab slots reached."}).encode("utf-8"),
                        "application/json",
                        HTTPStatus.BAD_REQUEST,
                    )
                    return
                tabs_file = COOKBOOK_SOURCE_DIR / "_custom_tabs.json"
                existing_raw = json.loads(tabs_file.read_text(encoding="utf-8")) if tabs_file.is_file() else []
                tab_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
                if slug in build_mod["ALLOWED_CUSTOM_SECTIONS"] or any(x.get("slug") == slug for x in tab_list):
                    self._send_bytes(b'{"error":"A Cookbook tab with that name already exists."}', "application/json", HTTPStatus.BAD_REQUEST)
                    return
                tab_list.append({"slug": slug, "title": title, "path": rel_path})
                tabs_file.parent.mkdir(parents=True, exist_ok=True)
                tabs_file.write_text(json.dumps(tab_list, indent=2) + "\n", encoding="utf-8")
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(f"# {title}\n\n## Overview\n\nAdd certified recipes, governance rules, or runbooks for **{title}** here.\n", encoding="utf-8")
                build_mod["main"]()
            log_event(LOGGER, logging.INFO, "Cookbook tab created", slug=slug, path=rel_path, role=role)
            self._send_bytes(json.dumps({"status": "created", "slug": slug, "path": rel_path, "url": f"/cookbook/{slug}/"}).encode("utf-8"), "application/json")
            return

        if self.path == "/cookbook-api/create":
            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook page creation requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            sec = str(payload.get("section", "")).strip().lower()
            title = re.sub(r"\s+", " ", str(payload.get("title", "")).strip())
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            allowed_sections = build_mod["get_allowed_sections"]()
            if sec not in allowed_sections or not title:
                self._send_bytes(b'{"error":"Invalid section or empty title."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "custom-page"
            rel_path = f"{sec}/{slug}.md"
            target = (COOKBOOK_SOURCE_DIR / rel_path).resolve()
            if not str(target).startswith(str(COOKBOOK_SOURCE_DIR.resolve())):
                self._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            with COOKBOOK_EDIT_LOCK:
                manifest_file = COOKBOOK_SOURCE_DIR / "_custom_pages.json"
                existing_raw = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else []
                custom_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
                if not any(x.get("path") == rel_path for x in custom_list):
                    custom_list.append({"section": sec, "path": rel_path, "title": title})
                    manifest_file.parent.mkdir(parents=True, exist_ok=True)
                    manifest_file.write_text(json.dumps(custom_list, indent=2) + "\n", encoding="utf-8")
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(f"# {title}\n\n## Overview\n\nAdd your institutional documentation or SQL recipes here.\n", encoding="utf-8")
                build_mod["main"]()
            log_event(LOGGER, logging.INFO, "Cookbook page created", path=rel_path, role=role)
            self._send_bytes(json.dumps({"status": "created", "path": rel_path}).encode("utf-8"), "application/json")
            return

        if self.path == "/cookbook-api/delete-page":
            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook page deletion requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            rel_path = str(payload.get("path", "")).strip()
            target = (COOKBOOK_SOURCE_DIR / rel_path).resolve()
            root_resolved = COOKBOOK_SOURCE_DIR.resolve()
            if not rel_path or not str(target).startswith(str(root_resolved) + os.sep):
                self._send_bytes(b'{"error":"Invalid cookbook page path."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            section_home_urls = {
                "cookbook": "/cookbook/cookbook/",
                "governance": "/cookbook/governance/business-glossary-and-metrics/",
                "runbooks": "/cookbook/architecture/dual-server-lakehouse/",
                "guides": "/cookbook/guides/campus-data-literacy/",
            }
            with COOKBOOK_EDIT_LOCK:
                manifest_file = COOKBOOK_SOURCE_DIR / "_custom_pages.json"
                existing_raw = json.loads(manifest_file.read_text(encoding="utf-8")) if manifest_file.is_file() else []
                custom_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
                matched = [x for x in custom_list if x.get("path") == rel_path]
                if not matched:
                    self._send_bytes(b'{"error":"Only custom Cookbook pages can be deleted."}', "application/json", HTTPStatus.BAD_REQUEST)
                    return
                sec = str(matched[0].get("section", "")).strip()
                remaining = [x for x in custom_list if x.get("path") != rel_path]
                manifest_file.write_text(json.dumps(remaining, indent=2) + "\n", encoding="utf-8")
                if target.is_file():
                    target.unlink()
                build_mod["main"]()
            redirect_url = section_home_urls.get(sec, f"/cookbook/{sec}/" if sec else "/cookbook/")
            log_event(LOGGER, logging.INFO, "Cookbook page deleted", path=rel_path, role=role)
            self._send_bytes(json.dumps({"status": "deleted", "path": rel_path, "redirect_url": redirect_url}).encode("utf-8"), "application/json")
            return

        if self.path == "/cookbook-api/delete-tab":
            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook tab deletion requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            slug = str(payload.get("slug", "")).strip()
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            if not slug or slug in build_mod["ALLOWED_CUSTOM_SECTIONS"]:
                self._send_bytes(b'{"error":"Built-in Cookbook tabs cannot be deleted."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            target_dir = (COOKBOOK_SOURCE_DIR / slug).resolve()
            root_resolved = COOKBOOK_SOURCE_DIR.resolve()
            if not str(target_dir).startswith(str(root_resolved) + os.sep) or target_dir == root_resolved:
                self._send_bytes(b'{"error":"Invalid cookbook tab slug."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            with COOKBOOK_EDIT_LOCK:
                tabs_file = COOKBOOK_SOURCE_DIR / "_custom_tabs.json"
                existing_raw = json.loads(tabs_file.read_text(encoding="utf-8")) if tabs_file.is_file() else []
                tab_list = [x for x in (existing_raw if isinstance(existing_raw, list) else []) if isinstance(x, dict)]
                if not any(x.get("slug") == slug for x in tab_list):
                    self._send_bytes(b'{"error":"Custom Cookbook tab not found."}', "application/json", HTTPStatus.NOT_FOUND)
                    return
                tabs_file.write_text(
                    json.dumps([x for x in tab_list if x.get("slug") != slug], indent=2) + "\n",
                    encoding="utf-8",
                )
                manifest_file = COOKBOOK_SOURCE_DIR / "_custom_pages.json"
                if manifest_file.is_file():
                    pages_raw = json.loads(manifest_file.read_text(encoding="utf-8"))
                    if isinstance(pages_raw, list):
                        kept = [x for x in pages_raw if isinstance(x, dict) and x.get("section") != slug]
                        manifest_file.write_text(json.dumps(kept, indent=2) + "\n", encoding="utf-8")
                if target_dir.is_dir():
                    shutil.rmtree(target_dir)
                build_mod["main"]()
            log_event(LOGGER, logging.INFO, "Cookbook tab deleted", slug=slug, role=role)
            self._send_bytes(json.dumps({"status": "deleted", "slug": slug, "redirect_url": "/cookbook/"}).encode("utf-8"), "application/json")
            return

        if self.path == "/cookbook-api/reset":
            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook reset requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            rel_path = str(payload.get("path", "")).strip()
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            generated_pages = set(build_mod.get("GENERATED_COOKBOOK_PAGES", ()))
            if rel_path not in generated_pages:
                self._send_bytes(b'{"error":"Only generated pages support reset."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            target = (COOKBOOK_SOURCE_DIR / rel_path).resolve()
            if not str(target).startswith(str(COOKBOOK_SOURCE_DIR.resolve())):
                self._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            with COOKBOOK_EDIT_LOCK:
                if target.is_file():
                    target.unlink()
                build_mod["main"]()
                refreshed = target.read_text(encoding="utf-8") if target.is_file() else ""
            self._send_bytes(json.dumps({"status": "reset", "path": rel_path, "content": refreshed}).encode("utf-8"), "application/json")
            return

        if self.path == "/cookbook-api/save":
            if role not in COOKBOOK_EDIT_ROLES:
                self._send_bytes(b'{"error":"Cookbook editing requires Admin or IR Analyst role."}', "application/json", HTTPStatus.FORBIDDEN)
                return
            rel_path = str(payload.get("path", "")).strip()
            new_content = payload.get("content")
            if not isinstance(new_content, str):
                self._send_bytes(b'{"error":"content must be a string."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            build_mod = runpy.run_path(str(COOKBOOK_MOD_PATH))
            editable = set(build_mod["get_editable_cookbook_pages"]())
            if rel_path not in editable:
                self._send_bytes(b'{"error":"Page is generated or not editable."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            target = (COOKBOOK_SOURCE_DIR / rel_path).resolve()
            if not str(target).startswith(str(COOKBOOK_SOURCE_DIR.resolve())):
                self._send_bytes(b'{"error":"Invalid cookbook path."}', "application/json", HTTPStatus.BAD_REQUEST)
                return
            with COOKBOOK_EDIT_LOCK:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(new_content, encoding="utf-8")
                build_mod["main"]()
            log_event(LOGGER, logging.INFO, "Cookbook page published", path=rel_path, role=role)
            self._send_bytes(json.dumps({"status": "published", "path": rel_path}).encode("utf-8"), "application/json")
            return

        if self.path == "/api/escalate":
            sql = str(payload.get("sql", ""))
            mod = runpy.run_path(str(AI_MOD_PATH))
            try:
                mod["validate_role_scoped_sql"](sql, role=role)
                superset_url = _create_superset_sandbox_query(role, question, sql)
                ticket_id, steward = _submit_to_frappe(role, question, sql, superset_url=superset_url)
                ticket_url = f"{FRAPPE_PUBLIC_ORIGIN}/helpdesk/tickets/{ticket_id}"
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
                out = json.dumps({"error": str(exc)}).encode("utf-8")
                self._send_bytes(out, "application/json", HTTPStatus.BAD_REQUEST)
            except requests.RequestException as exc:
                out = json.dumps({"error": str(exc)}).encode("utf-8")
                self._send_bytes(out, "application/json", HTTPStatus.BAD_GATEWAY)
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
            out = json.dumps(
                {
                    "error": str(exc),
                    "safe_reformulation": safe_ref,
                    "decider": verdict,
                }
            ).encode("utf-8")
            self._send_bytes(out, "application/json", HTTPStatus.BAD_REQUEST)
            return

        accepted, queue_payload = get_job_queue().enqueue(role=role, question=question)
        if not accepted:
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


def main() -> None:
    host = os.getenv("IR_AI_HOST", "127.0.0.1")
    port = int(os.getenv("IR_AI_PORT", "8502"))
    job_queue = get_job_queue()
    server = ThreadingHTTPServer((host, port), AssistantHandler)
    stop_event = threading.Event()

    def _request_shutdown(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _request_shutdown)
    signal.signal(signal.SIGTERM, _request_shutdown)

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    log_event(LOGGER, logging.INFO, "EduAI HTTP server started", host=host, port=port, env=EDUOSS_ENV)
    stop_event.wait()
    log_event(LOGGER, logging.INFO, "EduAI HTTP server shutting down", host=host, port=port)
    server.shutdown()
    server.server_close()
    job_queue.shutdown()


if __name__ == "__main__":
    main()
