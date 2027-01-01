"""Unit tests for Central IT & CISO Sign-Off Packet, PQC CBOM, and Access Recertification Report."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.governance import compliance_audit as compliance_audit_report
from eduoss.verify import ledger as verification_ledger


def test_it_signoff_packet_includes_local_ai_proof_crosswalk_pqc_cbom_and_ledger(tmp_path: Path) -> None:
    ledger = tmp_path / "verification_ledger.jsonl"
    verification_ledger.record_attestation(
        suite="validate-diamond",
        standard_id="DIAMOND.superset_tabs_filters_and_dean_rls",
        tier="tier2_live_local",
        status="PASS",
        mode="demo",
        target="https://localhost",
        detail="0 rejected filters",
        ledger_path=ledger,
    )
    audit_log = tmp_path / "ai_query_audit.jsonl"
    json_path, md_path, packet = compliance_audit_report.generate_it_signoff_packet(
        out_dir=tmp_path / "out",
        audit_path=audit_log,
        bi_duckdb_path=tmp_path / "missing_bi.duckdb",
        verification_ledger_path=ledger,
        env_map={"EDUOSS_CRYPTO_PROFILE": "pqc_hybrid"},
        pg_inspector=lambda: {"status": "ok", "role_count": 4, "privileged_roles": [], "pgaudit_installed": True},
    )
    assert json_path.is_file() and md_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")

    # Leads with One-Line Local-AI Proof Callout and covers all required frameworks
    assert "One-Line Local-AI Proof" in md_text
    for kw in ("HECVAT 4.1.6", "NIST SP 800-53", "NIST SP 800-190", "NIST AI RMF", "CIS", "VPAT 2.5Rev", "FERPA", "GLBA"):
        assert kw in md_text, f"Missing framework {kw} in IT sign-off packet"

    # PQC CBOM reflects pqc_hybrid profile (TLS 1.3, X25519MLKEM768, sha384, age)
    cbom = packet["cryptographic_bom"]
    assert isinstance(cbom, dict)
    assert cbom["crypto_profile"] == "pqc_hybrid"
    assert cbom["tls_ingress"]["min_protocol"] == "tls1.3"
    assert cbom["tls_ingress"]["pqc_hybrid_ready"] is True
    assert cbom["audit_hash_chain"]["algorithm"] == "sha384"
    assert cbom["backup_encryption"]["active_backend"] == "age"

    # Verification ledger evidence is ingested with valid hash chain
    vl = packet["live_controls"]["standards_verification_ledger"]
    assert vl["chain_valid"] is True
    assert vl["counts_by_status"]["PASS"] == 1


def test_access_review_report_diffs_idp_owners_and_flags_bypassrls_drift(tmp_path: Path) -> None:
    custom_map = json.dumps({"admin": ["campus-ir-admins"], "provost": ["campus-execs"]})
    json_path, md_path, report = compliance_audit_report.generate_access_review_report(
        out_dir=tmp_path / "out",
        env_map={"OIDC_ROLE_MAPPING_JSON": custom_map},
        pg_inspector=lambda: {
            "status": "ok",
            "role_count": 3,
            "privileged_roles": [{"role": "rogue_analyst", "superuser": False, "createrole": False, "bypassrls": True}],
            "pgaudit_installed": True,
        },
    )
    assert json_path.is_file() and md_path.is_file()
    assert report["idp_role_mapping"]["admin"] == ["campus-ir-admins"]
    assert "IR_Director" in report["openmetadata_domain_owners"]
    findings = report["findings"]
    assert findings["status"] == "attention"
    assert len(findings["non_admin_privileged_pg_roles"]) == 1
    assert "campus-ir-admins" in md_path.read_text(encoding="utf-8")
