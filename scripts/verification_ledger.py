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
    """Lazily load and cache the canonical ``audit_ledger`` hash-chaining module.

    Returns:
        Loaded Python module object for ``04-bi-and-analytics/ai_assistant/audit_ledger.py``.
    """
    # Load once per process so all verification ledger calls share identical hashing primitives.
    global _AUDIT_MOD
    if _AUDIT_MOD is None:
        mod_path = REPO_ROOT / "04-bi-and-analytics" / "ai_assistant" / "audit_ledger.py"
        # Ensure `scripts/` is on sys.path because audit_ledger imports shared runtime helpers.
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        # Cache the imported module globally to avoid re-executing module-level initialization.
        _AUDIT_MOD = load_python_module("_eduoss_audit_ledger", mod_path)
    return _AUDIT_MOD


def _current_git_sha() -> str:
    """Return the abbreviated HEAD Git commit SHA, or ``"unknown"`` if unavailable.

    Returns:
        Short Git SHA string for provenance tagging in ledger attestations.
    """
    try:
        # Query short HEAD SHA with a bounded timeout so offline/non-git hosts degrade gracefully.
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT,
            capture_output=True,
            # Capture UTF-8 stdout without raising when git is absent or outside a repo.
            text=True,
            timeout=3,
            check=False,
        )
        # Return trimmed commit hash only on zero exit status; otherwise fall back to "unknown".
        return res.stdout.strip() if res.returncode == 0 else "unknown"
    except (OSError, subprocess.SubprocessError):
        # Fall back to "unknown" when git is not installed or subprocess execution fails.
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
    """Append a tamper-evident hash-chained verification attestation record.

    Args:
        suite: Verification suite identifier (e.g. ``"validate-diamond"``).
        standard_id: Control or standard identifier being attested.
        tier: Execution tier (``"tier1_ci"``, ``"tier2_live_local"``, or ``"tier3_operator_cutover"``).
        status: Attestation outcome (``"PASS"``, ``"FAIL"``, ``"PROVISIONAL"``, or ``"WAIVED"``).
        mode: Execution mode string describing how the check ran.
        target: Target service, script, or artifact covered by the check.
        detail: Concise human-readable verification outcome message.
        evidence: Optional structured evidence payload stored in the ledger entry.
        ledger_path: Path to the JSONL verification ledger file.

    Returns:
        The finalized attestation entry dictionary including ``prev_sha256`` and ``entry_sha256``.

    Raises:
        ValueError: If ``status`` or ``tier`` is not in the allowed literal sets.
    """
    # Validate enum-like status and tier inputs before touching the ledger file.
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid attestation status {status!r}; expected one of {sorted(VALID_STATUSES)}")
    if tier not in VALID_TIERS:
        raise ValueError(f"Invalid attestation tier {tier!r}; expected one of {sorted(VALID_TIERS)}")

    # Ensure parent audit directory exists and serialize writes under a cross-process file lock.
    audit_mod = _get_audit_ledger_module()
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_mod._audit_file_lock(ledger_path, _LEDGER_LOCK):
        # Link the new entry to the tail hash using the configured hash algorithm.
        prev_hash = audit_mod.last_audit_hash(ledger_path)
        alg = audit_mod._resolve_audit_hash_alg()
        entry: dict[str, object] = {
            "timestamp_utc": datetime.now(UTC).isoformat(),
            # Record suite, compliance standard ID, verification tier, and outcome status.
            "suite": suite,
            "standard_id": standard_id,
            "tier": tier,
            "status": status,
            # Record execution context (mode, target, git commit, and host platform).
            "mode": mode,
            "target": target,
            "git_commit": _current_git_sha(),
            "host_os": platform.system().lower(),
            # Capture architecture, summary detail, evidence payload, and hash-chain links.
            "host_arch": platform.machine().lower(),
            "detail": detail,
            "evidence": evidence or {},
            "hash_alg": alg,
            # Anchor entry to the previous digest so retroactive edits break chain validation.
            "prev_sha256": prev_hash,
        }
        entry["entry_sha256"] = audit_mod.canonical_entry_hash(entry, alg=alg)
        # Validate entry schema and append deterministic sorted-key JSON line under the ledger lock.
        validated = VerificationLedgerEntry.model_validate(entry).model_dump()
        with ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(validated, sort_keys=True) + "\n")
    return validated


def verify_verification_ledger(
    ledger_path: Path = DEFAULT_VERIFICATION_LEDGER,
) -> tuple[bool, int]:
    """Verify hash-chain integrity across all entries in the verification ledger.

    Args:
        ledger_path: Path to the JSONL verification ledger file.

    Returns:
        Tuple ``(is_valid, entry_count)`` indicating chain integrity and non-empty lines verified.
    """
    # Treat an uninitialized ledger file as trivially valid with zero entries.
    if not ledger_path.is_file():
        return True, 0
    # Seed chain verification at the immutable GENESIS anchor before scanning lines.
    audit_mod = _get_audit_ledger_module()
    expected_prev = "GENESIS"
    total = 0
    # Recompute and verify each entry's predecessor link and canonical digest in sequence.
    for ln in ledger_path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        total += 1
        try:
            # Parse JSON line; malformed JSON immediately invalidates the ledger chain.
            rec = json.loads(ln)
        except json.JSONDecodeError:
            return False, total
        # Reject non-object JSON values because ledger entries must be key-value records.
        if not isinstance(rec, dict):
            return False, total
        # Verify predecessor link matches the previous entry's digest and signature is present.
        sig = rec.get("entry_sha256")
        if rec.get("prev_sha256") != expected_prev or not isinstance(sig, str):
            return False, total
        # Recompute digest over all non-signature fields using the entry's declared algorithm.
        body = {k: v for k, v in rec.items() if k != "entry_sha256"}
        alg = str(rec.get("hash_alg") or "sha256")
        if audit_mod.canonical_entry_hash(body, alg=alg) != sig:
            return False, total
        # Advance expected predecessor hash to the verified signature of this entry.
        expected_prev = sig
    return True, total


def summarize_verification_ledger(
    ledger_path: Path = DEFAULT_VERIFICATION_LEDGER,
) -> dict[str, object]:
    """Compute latest-by-standard status summary and chain integrity for compliance & sign-off reports.

    Args:
        ledger_path: Path to the JSONL verification ledger file.

    Returns:
        Summary dictionary with overall ``status``, ``chain_valid``, counts, and latest records.
    """
    # Verify hash-chain integrity first so tampered ledgers are surfaced prominently.
    chain_valid, total_entries = verify_verification_ledger(ledger_path)
    latest_by_standard: dict[str, dict[str, object]] = {}
    if ledger_path.is_file():
        # Retain the newest well-formed attestation per `standard_id` in chronological order.
        for ln in ledger_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                # Skip corrupt JSON lines here; chain_valid already flags tampering above.
                rec = json.loads(ln)
            except json.JSONDecodeError:
                continue
            # Project compliance-relevant metadata for each tracked standard identifier.
            if isinstance(rec, dict) and rec.get("standard_id"):
                sid = str(rec["standard_id"])
                latest_by_standard[sid] = {
                    "suite": rec.get("suite"),
                    # Capture verification tier, status, execution mode, and target component.
                    "tier": rec.get("tier"),
                    "status": rec.get("status"),
                    "mode": rec.get("mode"),
                    "target": rec.get("target"),
                    # Capture timestamp, git provenance, and diagnostic detail for auditors.
                    "timestamp_utc": rec.get("timestamp_utc"),
                    "git_commit": rec.get("git_commit"),
                    "detail": rec.get("detail"),
                }

    # Tally latest statuses across all tracked standards for executive sign-off dashboards.
    counts = {st: 0 for st in ("PASS", "FAIL", "PROVISIONAL", "WAIVED")}
    # Accumulate counts strictly for recognized status literals.
    for item in latest_by_standard.values():
        st = str(item.get("status") or "")
        if st in counts:
            counts[st] += 1

    # Derive overall compliance readiness status from chain validity and failing standard counts.
    return {
        "status": "ok" if (chain_valid and counts["FAIL"] == 0) else ("tampered" if not chain_valid else "attention"),
        "chain_valid": chain_valid,
        "total_entries": total_entries,
        # Include total tracked standards, per-status tallies, and latest attestation details.
        "standards_tracked": len(latest_by_standard),
        "counts_by_status": counts,
        "latest_by_standard": latest_by_standard,
    }
