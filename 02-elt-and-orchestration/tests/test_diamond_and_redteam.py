"""Cross-platform unit tests for verification_ledger, verify_diamond_e2e, and security_redteam."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.verify import diamond_e2e as verify_diamond_e2e
from eduoss.verify import ledger as verification_ledger
from eduoss.verify import redteam as security_redteam


def test_verification_ledger_hash_chain_tamper_detection_and_summary(tmp_path: Path) -> None:
    ledger = tmp_path / "verification_ledger.jsonl"

    verification_ledger.record_attestation(
        suite="validate-diamond",
        standard_id="DIAMOND.superset_tabs_filters_and_dean_rls",
        tier="tier2_live_local",
        status="PASS",
        mode="demo",
        target="https://localhost",
        detail="6 tabs, 13 native filters, 0 rejected",
        evidence={"pairs": 39},
        ledger_path=ledger,
    )
    verification_ledger.record_attestation(
        suite="validate-diamond",
        standard_id="DIAMOND.remote_standup_idp",
        tier="tier3_operator_cutover",
        status="PROVISIONAL",
        mode="demo",
        target="https://localhost",
        detail="Pending live institutional IdP cutover",
        ledger_path=ledger,
    )

    ok, count = verification_ledger.verify_verification_ledger(ledger)
    assert ok is True and count == 2

    summary = verification_ledger.summarize_verification_ledger(ledger)
    assert summary["status"] == "ok"
    assert summary["chain_valid"] is True
    assert summary["standards_tracked"] == 2
    assert summary["counts_by_status"] == {"PASS": 1, "FAIL": 0, "PROVISIONAL": 1, "WAIVED": 0}

    # Tampering with any line must break the cryptographic chain
    raw_lines = ledger.read_text(encoding="utf-8").splitlines()
    tampered = raw_lines[0].replace("PASS", "WAIVED")
    ledger.write_text("\n".join([tampered, *raw_lines[1:]]) + "\n", encoding="utf-8")
    ok_after, _ = verification_ledger.verify_verification_ledger(ledger)
    assert ok_after is False
    assert verification_ledger.summarize_verification_ledger(ledger)["status"] == "tampered"

    with pytest.raises(ValueError, match="Invalid attestation status"):
        verification_ledger.record_attestation(
            suite="validate-diamond",
            standard_id="X",
            tier="tier1_ci",
            status="BOGUS",  # type: ignore[arg-type]
            mode="demo",
            target="https://localhost",
            detail="bad",
            ledger_path=ledger,
        )


def test_diamond_plan_memory_parser_and_cli_dry_run() -> None:
    assert abs(verify_diamond_e2e.parse_docker_mem_to_gib("512MiB / 12GiB") - 0.5) < 1e-6
    assert abs(verify_diamond_e2e.parse_docker_mem_to_gib("2.5GiB / 12GiB") - 2.5) < 1e-6
    assert verify_diamond_e2e.parse_docker_mem_to_gib("invalid") == 0.0

    assert verify_diamond_e2e.resolve_validation_mode("auto", {"EDUOSS_SECURITY_PROFILE": "standup"}) == "standup"
    assert verify_diamond_e2e.resolve_validation_mode("auto", {"EDUOSS_ENV": "demo"}) == "demo"

    remote_plan = verify_diamond_e2e.build_diamond_plan(
        base_url="https://data.university.edu",
        mode="standup",
        max_memory_gib=12.0,
    )
    assert remote_plan["remote_target"] is True
    assert remote_plan["ollama_external_block_check"] is True
    assert remote_plan["mode"] == "standup"

    proc = subprocess.run(
        [sys.executable, "-m", "eduoss.verify.diamond_e2e", "--dry-run", "--base-url", "https://data.university.edu", "--mode", "standup"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    assert parsed["base_url"] == "https://data.university.edu"
    assert "superset_tabs_filters_and_dean_rls" in parsed["checks"]

    # Remote client (non-loopback, no local Compose stack) returns PROVISIONAL on host-internal checks,
    # whereas loopback with no local Compose stack stays fail-closed (FAIL).
    for fn in (
        verify_diamond_e2e._check_superset_tabs_filters_and_dean_rls,
        verify_diamond_e2e._check_live_seams_contract,
        verify_diamond_e2e._check_backup_restore_and_memory_budget,
    ):
        st_remote, tier_remote, _ = fn("https://demo.university.edu", "demo", {}, None, 12.0, 11434)
        assert st_remote == "PROVISIONAL"
        assert tier_remote == "tier3_operator_cutover"
        st_local, _, _ = fn("https://localhost", "demo", {}, None, 12.0, 11434)
        assert st_local == "FAIL"


def test_redteam_cli_dry_run_and_offline_adversarial_probes() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "eduoss.verify.redteam", "--dry-run", "--base-url", "https://data.university.edu", "--mode", "standup"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    plan = json.loads(proc.stdout)
    assert plan["mode"] == "standup"
    assert len(plan["probes"]) == 5

    # Offline role-escalation & workspace traversal probe must pass on all OSes without Docker
    ok_role, detail_role = security_redteam._probe_role_escalation_and_workspace_traversal(
        "https://data.university.edu",
        "standup",
        {},
        None,
    )
    assert ok_role is True, detail_role

    # Static container hardening probe passes offline when no Docker project is passed
    ok_posture, detail_posture = security_redteam._probe_container_posture_ro_tamper_and_egress_isolation(
        "https://data.university.edu",
        "standup",
        {},
        None,
    )
    assert ok_posture is True, detail_posture
