#!/usr/bin/env python3
"""Hash-chained Standards & Verification Attestation Ledger (`data/audit/verification_ledger.jsonl`).

Reuses the canonical SHA-256/SHA-384 hash-chaining primitives from
`04-bi-and-analytics/ai_assistant/audit_ledger.py` so `make verify SUITE=diamond`,
`make security REDTEAM=1`, `make doctor`, and `make audit` share one
tamper-evident attestation ledger aligned with NIST SP 800-53 CA-7, SLSA, and HECVAT 4.
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.api_contracts import VerificationLedgerEntry
from scripts.runtime_env import load_python_module
DEFAULT_VERIFICATION_LEDGER = REPO_ROOT / "data" / "audit" / "verification_ledger.jsonl"

AttestationStatus = Literal["PASS", "FAIL", "PROVISIONAL", "WAIVED"]
AttestationTier = Literal["tier1_ci", "tier2_live_local", "tier3_operator_cutover"]

VALID_STATUSES: frozenset[str] = frozenset({"PASS", "FAIL", "PROVISIONAL", "WAIVED"})
VALID_TIERS: frozenset[str] = frozenset({"tier1_ci", "tier2_live_local", "tier3_operator_cutover"})

_LEDGER_LOCK = threading.Lock()
_AUDIT_MOD: Any | None = None


def _get_audit_ledger_module() -> Any:
    global _AUDIT_MOD
    if _AUDIT_MOD is None:
        mod_path = REPO_ROOT / "04-bi-and-analytics" / "ai_assistant" / "audit_ledger.py"
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        _AUDIT_MOD = load_python_module("_eduoss_audit_ledger", mod_path)
    return _AUDIT_MOD


def _current_git_sha() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return res.stdout.strip() if res.returncode == 0 else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def record_attestation(
    *,
    suite: str,
    standard_id: str,
    tier: AttestationTier,
    status: AttestationStatus,
    mode: str,
    target: str,
    detail: str,
    evidence: dict[str, object] | None = None,
    ledger_path: Path = DEFAULT_VERIFICATION_LEDGER,
) -> dict[str, object]:
    """Append a tamper-evident hash-chained verification attestation record."""
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid attestation status {status!r}; expected one of {sorted(VALID_STATUSES)}")
    if tier not in VALID_TIERS:
        raise ValueError(f"Invalid attestation tier {tier!r}; expected one of {sorted(VALID_TIERS)}")

    audit_mod = _get_audit_ledger_module()
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_mod._audit_file_lock(ledger_path, _LEDGER_LOCK):
        prev_hash = audit_mod.last_audit_hash(ledger_path)
        alg = audit_mod._resolve_audit_hash_alg()
        entry: dict[str, object] = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "suite": suite,
            "standard_id": standard_id,
            "tier": tier,
            "status": status,
            "mode": mode,
            "target": target,
            "git_commit": _current_git_sha(),
            "host_os": platform.system().lower(),
            "host_arch": platform.machine().lower(),
            "detail": detail,
            "evidence": evidence or {},
            "hash_alg": alg,
            "prev_sha256": prev_hash,
        }
        entry["entry_sha256"] = audit_mod.canonical_entry_hash(entry, alg=alg)
        validated = VerificationLedgerEntry.model_validate(entry).model_dump()
        with ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(validated, sort_keys=True) + "\n")
    return validated


def verify_verification_ledger(
    ledger_path: Path = DEFAULT_VERIFICATION_LEDGER,
) -> tuple[bool, int]:
    """Verify hash-chain integrity across all entries in the verification ledger."""
    if not ledger_path.is_file():
        return True, 0
    audit_mod = _get_audit_ledger_module()
    expected_prev = "GENESIS"
    total = 0
    for ln in ledger_path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        total += 1
        try:
            rec = json.loads(ln)
        except json.JSONDecodeError:
            return False, total
        if not isinstance(rec, dict):
            return False, total
        sig = rec.get("entry_sha256")
        if rec.get("prev_sha256") != expected_prev or not isinstance(sig, str):
            return False, total
        body = {k: v for k, v in rec.items() if k != "entry_sha256"}
        alg = str(rec.get("hash_alg") or "sha256")
        if audit_mod.canonical_entry_hash(body, alg=alg) != sig:
            return False, total
        expected_prev = sig
    return True, total


def summarize_verification_ledger(
    ledger_path: Path = DEFAULT_VERIFICATION_LEDGER,
) -> dict[str, object]:
    """Compute latest-by-standard status summary and chain integrity for compliance & sign-off reports."""
    chain_valid, total_entries = verify_verification_ledger(ledger_path)
    latest_by_standard: dict[str, dict[str, object]] = {}
    if ledger_path.is_file():
        for ln in ledger_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                rec = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if isinstance(rec, dict) and rec.get("standard_id"):
                sid = str(rec["standard_id"])
                latest_by_standard[sid] = {
                    "suite": rec.get("suite"),
                    "tier": rec.get("tier"),
                    "status": rec.get("status"),
                    "mode": rec.get("mode"),
                    "target": rec.get("target"),
                    "timestamp_utc": rec.get("timestamp_utc"),
                    "git_commit": rec.get("git_commit"),
                    "detail": rec.get("detail"),
                }

    counts = {st: 0 for st in ("PASS", "FAIL", "PROVISIONAL", "WAIVED")}
    for item in latest_by_standard.values():
        st = str(item.get("status") or "")
        if st in counts:
            counts[st] += 1

    return {
        "status": "ok" if (chain_valid and counts["FAIL"] == 0) else ("tampered" if not chain_valid else "attention"),
        "chain_valid": chain_valid,
        "total_entries": total_entries,
        "standards_tracked": len(latest_by_standard),
        "counts_by_status": counts,
        "latest_by_standard": latest_by_standard,
    }
