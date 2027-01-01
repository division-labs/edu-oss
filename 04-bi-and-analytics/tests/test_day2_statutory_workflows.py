"""Verification tests for Issue #292: Day-2 Operational Workflows, Statutory Vault, Dual-Control Restatement & Quiet Freshness."""

from __future__ import annotations

import hashlib
import http.client
import json
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
BI_DIR = REPO_ROOT / "04-bi-and-analytics"
AI_DIR = BI_DIR / "ai_assistant"
for _p in (str(REPO_ROOT), str(REPO_ROOT / "scripts"), str(BI_DIR), str(AI_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from eduoss.services.minio_iam import build_iam_policies
from eduoss.contracts.provision import OfficeWorkspaceSpec, PrincipalAssignment, UserQuotaConfig
from eduoss.authz.store import RbacPolicyStore
from eduoss.engines.statutory_vault import (
    DualControlRestatementRequest,
    PlatformStatusSummary,
    archive_filing_receipt,
    list_recent_restatements,
    list_vault_bundles,
    load_platform_status,
    publish_statutory_filing_vault,
    validate_and_record_restatement,
    write_platform_status,
)
from eduoss.services.workspace_broker import BrokerConfig, MountSource, build_user_container_spec


class _FakeMinio:
    def __init__(self) -> None:
        self.buckets: set[str] = set()
        self.objects: dict[tuple[str, str], bytes] = {}

    def bucket_exists(self, bucket_name: str) -> bool:
        return bucket_name in self.buckets

    def make_bucket(self, bucket_name: str) -> None:
        self.buckets.add(bucket_name)

    def fput_object(self, bucket_name: str, object_name: str, file_path: str) -> object:
        self.objects[(bucket_name, object_name)] = Path(file_path).read_bytes()
        return {"bucket": bucket_name, "object": object_name}


class _FakeFrappe:
    def __init__(self) -> None:
        self.comments: list[tuple[str, str]] = []

    def add_ticket_comment(self, ticket_id: str, comment_text: str) -> dict[str, object]:
        self.comments.append((ticket_id, comment_text))
        return {"ok": True, "ticket_id": ticket_id}


def _make_rbac_store(tmp_path: Path) -> RbacPolicyStore:
    store = RbacPolicyStore(tmp_path / "rbac_test.db")
    for email, role_id in (
        ("ir-director@university.edu", "admin"),
        ("registrar@university.edu", "ir_analyst_user"),
        ("provost@university.edu", "provost_user"),
        ("paused-steward@university.edu", "ir_analyst_user"),
    ):
        store.upsert_assignment(
            PrincipalAssignment(
                principal_type="user",
                principal_id=email,
                role_id=role_id,
            ),
            actor="pytest",
        )
    store.set_override(
        "paused-steward@university.edu",
        "paused",
        reason="On sabbatical leave",
        actor="pytest",
    )
    return store


def test_statutory_vault_publish_manifest_reconciliation_and_receipts(tmp_path: Path) -> None:
    dcs_file = tmp_path / "ipeds_dcs_batch_upload.txt"
    dcs_file.write_text("UNITID|SURVSECT=EF1|PART=A|VAL=14200\n", encoding="utf-8")
    slds_file = tmp_path / "state_slds_202610.psv"
    slds_file.write_text("person_id|term_code|cip\n1001|202610|110701\n", encoding="utf-8")
    reconcile_path = tmp_path / "reconciliation_report.json"
    reconcile_path.write_text(
        json.dumps(
            {
                "status": "Reconciled",
                "marts": [
                    {"mart": "mart_census_control_totals", "variance": 0, "status": "PASS"},
                    {"mart": "mart_ipeds_ef_key_value_upload", "variance": 0, "status": "PASS"},
                ],
            }
        ),
        encoding="utf-8",
    )

    minio = _FakeMinio()
    frappe = _FakeFrappe()
    mirror_dir = tmp_path / "vault_mirror"

    result = publish_statutory_filing_vault(
        cycle="ipeds-fall",
        term_code="202610",
        artifact_paths=[dcs_file, slds_file],
        snapshot_version=1,
        invocation_id="inv-test-202610",
        frappe_ticket_id="HD-2026-101",
        bucket="lakehouse-statutory-filings",
        minio_client=minio,
        frappe_client=frappe,
        reconcile_report_path=reconcile_path,
        mirror_dir=mirror_dir,
        minio_public_url="https://data.university.edu/storage",
    )

    assert result["artifact_count"] == 2
    assert result["reconciliation_status"] == "Reconciled"
    assert ("lakehouse-statutory-filings", "ipeds-fall/202610/ipeds_dcs_batch_upload.txt") in minio.objects
    assert ("lakehouse-statutory-filings", "ipeds-fall/202610/manifest.json") in minio.objects
    assert ("lakehouse-statutory-filings", "ipeds-fall/202610/MANIFEST.sha256") in minio.objects
    assert len(frappe.comments) == 1
    assert "HD-2026-101" == frappe.comments[0][0]
    assert "ipeds_dcs_batch_upload.txt" in frappe.comments[0][1]

    manifest_raw = json.loads(minio.objects[("lakehouse-statutory-filings", "ipeds-fall/202610/manifest.json")].decode())
    expected_sha = hashlib.sha256(dcs_file.read_bytes()).hexdigest()
    assert manifest_raw["artifact_hashes"]["ipeds_dcs_batch_upload.txt"] == expected_sha

    receipt_pdf = tmp_path / "nces_dcs_receipt_202610.txt"
    receipt_pdf.write_text("NCES DCS Confirmation #998877\n", encoding="utf-8")
    receipt_res = archive_filing_receipt(
        cycle="ipeds-fall",
        term_code="202610",
        receipt_path=receipt_pdf,
        bucket="lakehouse-statutory-filings",
        minio_client=minio,
        mirror_dir=mirror_dir,
    )
    assert receipt_res["object_key"] == "ipeds-fall/202610/receipts/nces_dcs_receipt_202610.txt"
    assert ("lakehouse-statutory-filings", "ipeds-fall/202610/receipts/nces_dcs_receipt_202610.txt") in minio.objects

    bundles = list_vault_bundles(mirror_dir)
    assert len(bundles) == 1
    assert bundles[0]["cycle"] == "ipeds-fall"
    assert bundles[0]["receipts"] == ["nces_dcs_receipt_202610.txt"]


def test_dual_control_restatement_rejects_self_approval_and_unauthorized(tmp_path: Path) -> None:
    store = _make_rbac_store(tmp_path)
    ledger = tmp_path / "restatement_ledger.jsonl"

    # Self-approval rejected at schema validation layer
    with pytest.raises(ValidationError, match="two distinct approver principals"):
        DualControlRestatementRequest(
            term_code="202610",
            prev_snapshot_version=1,
            new_snapshot_version=2,
            approver_1_email="ir-director@university.edu",
            approver_2_email="IR-DIRECTOR@university.edu",
            frappe_ticket_id="HD-2026-042",
            reason="CIP mapping correction for late-approved graduate certificate.",
        )

    # Non-monotonic snapshot version rejected
    with pytest.raises(ValidationError, match="new_snapshot_version must exceed prev_snapshot_version"):
        DualControlRestatementRequest(
            term_code="202610",
            prev_snapshot_version=2,
            new_snapshot_version=2,
            approver_1_email="ir-director@university.edu",
            approver_2_email="registrar@university.edu",
            frappe_ticket_id="HD-2026-042",
            reason="Attempted overwrite of immutable snapshot v2.",
        )

    # Unauthorized principal (Provost does not hold workflows.restatement_dual_approve) rejected
    unauth_req = DualControlRestatementRequest(
        term_code="202610",
        prev_snapshot_version=1,
        new_snapshot_version=2,
        approver_1_email="ir-director@university.edu",
        approver_2_email="provost@university.edu",
        frappe_ticket_id="HD-2026-043",
        reason="Correction of residency flag on 14 transfer records.",
    )
    with pytest.raises(PermissionError, match="restatement_dual_approve"):
        validate_and_record_restatement(unauth_req, rbac_store=store, ledger_path=ledger)

    # Paused principal rejected
    paused_req = DualControlRestatementRequest(
        term_code="202610",
        prev_snapshot_version=1,
        new_snapshot_version=2,
        approver_1_email="ir-director@university.edu",
        approver_2_email="paused-steward@university.edu",
        frappe_ticket_id="HD-2026-044",
        reason="Correction of dual-enrollment cohort flag after census freeze.",
    )
    with pytest.raises(PermissionError, match="paused"):
        validate_and_record_restatement(paused_req, rbac_store=store, ledger_path=ledger)

    # Two distinct active authorized principals succeed and hash-chain cleanly
    ok_req_1 = DualControlRestatementRequest(
        term_code="202610",
        prev_snapshot_version=1,
        new_snapshot_version=2,
        approver_1_email="ir-director@university.edu",
        approver_2_email="registrar@university.edu",
        frappe_ticket_id="HD-2026-045",
        reason="Added 6-digit CIP crosswalk for new BS Data Engineering plan.",
    )
    entry_1 = validate_and_record_restatement(ok_req_1, rbac_store=store, ledger_path=ledger)
    assert entry_1["entry_sha256"]
    assert entry_1["new_snapshot_version"] == 2

    ok_req_2 = DualControlRestatementRequest(
        term_code="202610",
        prev_snapshot_version=2,
        new_snapshot_version=3,
        approver_1_email="registrar@university.edu",
        approver_2_email="ir-director@university.edu",
        frappe_ticket_id="HD-2026-046",
        reason="Corrected duplicate merged person_id on 2 FTFT transfer records.",
    )
    entry_2 = validate_and_record_restatement(ok_req_2, rbac_store=store, ledger_path=ledger)
    assert entry_2["prev_sha256"] == entry_1["entry_sha256"]
    recent = list_recent_restatements(ledger)
    assert len(recent) == 2
    assert recent[0]["frappe_ticket_id"] == "HD-2026-046"


def test_quiet_platform_status_and_minio_iam_and_vscodium_mount(tmp_path: Path) -> None:
    status_path = tmp_path / "platform_status.json"
    summary = PlatformStatusSummary(
        refreshed_at_utc="2026-04-20T03:34:00+00:00",
        refreshed_display="Apr 20, 03:34 UTC",
        active_term_code="202610",
        active_term_label="Fall 2026",
        snapshot_version=1,
        reconciliation_status="Reconciled",
        quarantine_count=0,
    )
    write_platform_status(summary, status_path=status_path)
    loaded = load_platform_status(status_path)
    assert loaded is not None
    assert loaded["status_line"] == "Refreshed Apr 20, 03:34 UTC · Fall 2026 Census v1 · Reconciled"

    delayed = PlatformStatusSummary(
        refreshed_at_utc="2026-04-20T03:34:00+00:00",
        refreshed_display="Apr 20, 03:34 UTC",
        open_failure_ticket_id="HD-900",
        delay_note="Overnight refresh delayed",
    )
    assert delayed.format_quiet_line() == "Overnight refresh delayed · Tracking #HD-900"

    policies = build_iam_policies()
    assert "statutory-reader" in policies
    sr_stmts: list[dict[str, Any]] = policies["statutory-reader"]["Statement"]  # type: ignore[assignment]
    put_stmt = [s for s in sr_stmts if "s3:PutObject" in s["Action"]]
    assert len(put_stmt) == 1
    assert put_stmt[0]["Resource"] == ["arn:aws:s3:::lakehouse-statutory-filings/*/receipts/*"]

    gw_stmts: list[dict[str, Any]] = policies["gold-writer"]["Statement"]  # type: ignore[assignment]
    assert any(
        "arn:aws:s3:::lakehouse-statutory-filings/*" in s["Resource"]
        for s in gw_stmts
    )

    cfg = BrokerConfig(
        docker_host="tcp://docker-socket-proxy:2375",
        vscodium_image="ghcr.io/division-labs/eduoss-vscodium:0.5.0",
        tabularis_image="ghcr.io/division-labs/eduoss-tabularis:0.5.0",
        internal_network="eduoss_eduoss_data_internal",
        users_root=tmp_path / "users",
        offices_root=tmp_path / "offices",
        bi_data_root=tmp_path / "bi",
        users_mount=MountSource(mount_type="bind", source=str(tmp_path / "users")),
        offices_mount=MountSource(mount_type="bind", source=str(tmp_path / "offices")),
        bi_data_mount=MountSource(mount_type="bind", source=str(tmp_path / "bi")),
        offices=(
            OfficeWorkspaceSpec(
                office_id="ir",
                display_name="Institutional Research",
                oidc_groups=["eduoss-ir-analyst"],
                minio_prefix="offices/ir/",
                pgbouncer_role="role_ir_analyst",
            ),
        ),
        quotas=UserQuotaConfig(),
        statutory_reporting_mount=MountSource(mount_type="bind", source="/srv/eduoss/06-federal-reporting-accreditation-plan"),
    )
    _cname, spec = build_user_container_spec(
        email="analyst@university.edu",
        uid="analyst-1234",
        authorized_offices=cfg.offices,
        cfg=cfg,
        kind="ide",
    )
    targets = {m["Target"]: m["ReadOnly"] for m in spec["HostConfig"]["Mounts"]}
    assert targets["/home/eduoss/workspace/statutory_reporting"] is True
    assert "MINIO_BUCKET_STATUTORY=lakehouse-statutory-filings" in spec["Env"]


def test_tabularis_reconciliation_sql_recipes_exist_and_readonly() -> None:
    expected = [
        "03_reconcile_census_control_totals.sql",
        "04_audit_unmapped_cip_quarantine.sql",
        "05_ipeds_ef_cell_drilldown.sql",
        "06_nsc_cohort_audit.sql",
        "07_sfa_aid_reconciliation.sql",
    ]
    sql_dir = REPO_ROOT / "workspace" / "sql"
    for fname in expected:
        p = sql_dir / fname
        assert p.is_file(), f"Missing Tabularis SQL recipe: {fname}"
        text = p.read_text(encoding="utf-8")
        assert "SELECT" in text.upper()
        for forbidden in ("DELETE ", "DROP ", "TRUNCATE ", "UPDATE ", "INSERT "):
            assert forbidden not in text.upper()


def test_portal_and_eduai_http_day2_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ai_assistant import web_app

    store = _make_rbac_store(tmp_path)
    status_path = tmp_path / "platform_status.json"
    mirror_dir = tmp_path / "vault_mirror"
    ledger_path = tmp_path / "restatement_ledger.jsonl"

    write_platform_status(
        PlatformStatusSummary(
            refreshed_at_utc="2026-04-20T03:34:00+00:00",
            refreshed_display="Apr 20, 03:34 UTC",
            active_term_code="202610",
            active_term_label="Fall 2026",
            snapshot_version=1,
            reconciliation_status="Reconciled",
            quarantine_count=0,
        ),
        status_path=status_path,
    )
    sample_file = tmp_path / "ipeds_dcs_batch_upload.txt"
    sample_file.write_text("UNITID|VAL=100\n", encoding="utf-8")
    publish_statutory_filing_vault(
        cycle="ipeds-fall",
        term_code="202610",
        artifact_paths=[sample_file],
        mirror_dir=mirror_dir,
        reconcile_report_path=tmp_path / "missing_reconcile.json",
    )

    monkeypatch.setenv("EDUOSS_PLATFORM_STATUS_PATH", str(status_path))
    monkeypatch.setenv("EDUOSS_STATUTORY_MIRROR_DIR", str(mirror_dir))
    monkeypatch.setenv("EDUOSS_RESTATEMENT_LEDGER_PATH", str(ledger_path))
    monkeypatch.setenv("EDUOSS_RBAC_DB", str(store.db_path))

    server = ThreadingHTTPServer(("127.0.0.1", 0), web_app.AssistantHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

        # Portal renders unified 3-column freshness footer with campus-timezone seconds timestamp and live clock
        conn.request("GET", "/portal", headers={"X-Auth-Request-Groups": "eduoss-admin"})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "Refreshed Apr 19, 23:34:00 EDT · Fall 2026 · 0 Quarantined" in body
        assert "edu-freshness-bar" in body
        assert "edu-portal-clock" in body
        assert "edu-vault-modal" not in body

        # EduAI renders concise freshness line in left sidebar with full tooltip (no redundant bottom-notes bar)
        conn.request("GET", "/", headers={"X-Auth-Request-Groups": "eduoss-admin"})
        resp = conn.getresponse()
        ai_body = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "Apr 20 · Fall 2026 v1 · Reconciled" in ai_body
        assert "Refreshed Apr 20, 03:34 UTC" in ai_body
        assert 'class="bottom-notes"' not in ai_body

        # GET /eduai/api/statutory-vault/status returns mirrored bundles
        conn.request("GET", "/eduai/api/statutory-vault/status", headers={"X-Auth-Request-Groups": "eduoss-admin"})
        resp = conn.getresponse()
        vault_json = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert len(vault_json["bundles"]) == 1
        assert vault_json["can_dual_approve"] is True

        # POST /eduai/api/restatement/approve rejects self-approval with 400
        self_payload = json.dumps(
            {
                "term_code": "202610",
                "prev_snapshot_version": 1,
                "new_snapshot_version": 2,
                "approver_1_email": "ir-director@university.edu",
                "approver_2_email": "ir-director@university.edu",
                "frappe_ticket_id": "HD-2026-099",
                "reason": "Self-approval must fail loudly with HTTP 400.",
            }
        )
        conn.request(
            "POST",
            "/eduai/api/restatement/approve",
            body=self_payload,
            headers={"Content-Type": "application/json", "X-Auth-Request-Groups": "eduoss-admin"},
        )
        resp = conn.getresponse()
        err_json = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 400
        assert "two distinct" in err_json["error"].lower()

        # POST /eduai/api/restatement/approve rejects Provost role with 403
        ok_payload = json.dumps(
            {
                "term_code": "202610",
                "prev_snapshot_version": 1,
                "new_snapshot_version": 2,
                "approver_1_email": "ir-director@university.edu",
                "approver_2_email": "registrar@university.edu",
                "frappe_ticket_id": "HD-2026-100",
                "reason": "Verified CIP crosswalk backfill after Registrar sign-off.",
            }
        )
        conn.request(
            "POST",
            "/eduai/api/restatement/approve",
            body=ok_payload,
            headers={"Content-Type": "application/json", "X-Auth-Request-Groups": "eduoss-provost"},
        )
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 403

        # POST /eduai/api/restatement/approve succeeds for two authorized principals
        conn.request(
            "POST",
            "/eduai/api/restatement/approve",
            body=ok_payload,
            headers={"Content-Type": "application/json", "X-Auth-Request-Groups": "eduoss-admin"},
        )
        resp = conn.getresponse()
        signed = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200
        assert signed["entry_sha256"]
        assert signed["frappe_ticket_id"] == "HD-2026-100"
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
