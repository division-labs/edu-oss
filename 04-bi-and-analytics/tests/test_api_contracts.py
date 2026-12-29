"""Focused tests for Pydantic v2 HTTP API, JSON manifest, /projects/, retention, and export contracts (#379)."""

from __future__ import annotations

import json
import logging
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
_BI_DIR = str(REPO_ROOT / "04-bi-and-analytics")
_AI_DIR = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
_TICKET_DIR = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
for _p in (str(REPO_ROOT), _BI_DIR, _AI_DIR, _TICKET_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import frappe_webhook_router
from ai_assistant import cookbook_api, cookbook_audit_store
from scripts import verification_ledger
from scripts.api_contracts import (
    CookbookCreateTabRequest,
    CookbookSaveRequest,
    CustomTabSpec,
    EduAiEscalateRequest,
    EduAiQueryRequest,
    EffortBandSpec,
    EffortScaleConfig,
    EpicSpec,
    ExportBundleManifest,
    QuarantineAlertPayload,
    RetentionPolicyRule,
    WorkReportSummary,
    WorkspaceResolveQuery,
    format_validation_error,
)


def test_eduai_and_cookbook_request_models_validate_and_reject_bad_types(tmp_path: Path) -> None:
    """EduAI and Cookbook request models coerce whitespace and reject non-string or unsafe fields cleanly."""
    q = EduAiQueryRequest.model_validate({"question": "  Fall census headcount?  "})
    assert q.question == "Fall census headcount?"
    with pytest.raises(ValidationError) as q_err:
        EduAiQueryRequest.model_validate({"question": ["not", "a", "string"]})
    assert "question" in format_validation_error(q_err.value)

    esc = EduAiEscalateRequest.model_validate({"question": "Retention", "sql": "SELECT 1"})
    assert esc.sql == "SELECT 1"

    save_ok = CookbookSaveRequest.model_validate(
        {"path": "runbooks/test.md", "content": "# Title\n", "expected_revision": 2}
    )
    assert save_ok.expected_revision == 2
    with pytest.raises(ValidationError):
        CookbookSaveRequest.model_validate({"path": "runbooks/test.md", "content": 12345})
    with pytest.raises(ValidationError):
        CookbookSaveRequest.model_validate({"path": "runbooks/test.md", "content": "ok", "expected_revision": -1})

    with pytest.raises(ValidationError):
        CookbookCreateTabRequest.model_validate({"title": "Finance", "owner_office": "../bad"})

    # Verify Cookbook handler returns HTTP 400 on malformed save payload via _validate_payload.
    class _CaptureHandler:
        path = "/cookbook-api/save"
        headers: dict[str, str] = {}

        def __init__(self) -> None:
            self.status: int | None = None
            self.body: dict[str, Any] = {}

        def _resolve_user_email(self) -> str:
            return "admin@eduoss.local"

        def _send_bytes(self, body: bytes, content_type: str, status: int = 200, *, extra_headers: Any = None) -> None:
            self.status = status
            self.body = json.loads(body.decode("utf-8"))

    ctx = cookbook_api.CookbookContext(
        source_dir=tmp_path,
        store=cookbook_audit_store.DocumentAuditStore(tmp_path / "cb.db"),
        edit_lock=threading.Lock(),
        edit_roles=frozenset({"admin"}),
        lock_ttl_s=60.0,
        mod_path=tmp_path / "missing.py",
        frappe_url="http://127.0.0.1:8089",
        frappe_public_origin="http://127.0.0.1:8089",
        cookbook_public_url="http://127.0.0.1:8089/cookbook",
        role_emails={},
        logger=logging.getLogger("test.contracts"),
        calendar_provider=lambda: {},
    )
    h = _CaptureHandler()
    cookbook_api._handle_save(h, ctx, "admin", {"path": "runbooks/a.md", "content": 999})
    assert h.status == 400 and "content" in str(h.body.get("error", ""))


def test_custom_tab_manifest_workspace_query_webhook_and_verification_ledger(tmp_path: Path) -> None:
    """CustomTabSpec, WorkspaceResolveQuery, QuarantineAlertPayload, and VerificationLedgerEntry enforce strict schemas."""
    (tmp_path / "_custom_tabs.json").write_text(
        json.dumps(
            [
                {"slug": "INVALID SLUG!", "title": "Bad", "owner_office": "bad"},
                {"slug": "finance", "title": "Finance Desk", "owner_office": "finance"},
            ]
        ),
        encoding="utf-8",
    )
    assert cookbook_api.office_id_for_path(tmp_path, "finance/budget.md") == "finance"
    assert CustomTabSpec(slug="ir", title="  IR   Desk  ", owner_office="ir").title == "IR Desk"

    ws_ok = WorkspaceResolveQuery.model_validate(
        {"kind": "tabularis", "email": "Analyst@University.EDU", "groups": ("eduoss-ir-analyst",)}
    )
    assert ws_ok.email == "analyst@university.edu" and ws_ok.kind == "tabularis"
    with pytest.raises(ValidationError):
        WorkspaceResolveQuery.model_validate({"kind": "invalid_kind", "email": "a@b.edu"})
    with pytest.raises(ValidationError):
        WorkspaceResolveQuery.model_validate({"kind": "ide", "email": "not-an-email"})

    routed = frappe_webhook_router.route_quarantine_alert("UNMAPPED_FUND_CODE", "Unknown fund F-99")
    assert routed["assigned_steward"] == "Financial_Aid_Director"
    with pytest.raises(ValidationError):
        QuarantineAlertPayload.model_validate({"alert_code": "bad code!"})

    ledger_file = tmp_path / "verification_ledger.jsonl"
    rec = verification_ledger.record_attestation(
        suite="contracts_test",
        standard_id="NIST-CA-7",
        tier="tier1_ci",
        status="PASS",
        mode="demo",
        target="https://localhost",
        detail="Validated via VerificationLedgerEntry",
        ledger_path=ledger_file,
    )
    assert rec["status"] == "PASS" and len(str(rec["entry_sha256"])) >= 64


def test_projects_capacity_retention_export_contracts_and_stdlib_purity() -> None:
    """/projects/, retention, and export contracts validate cleanly, and pure-stdlib helpers stay dependency-free."""
    scale = EffortScaleConfig()
    assert [b.display_label() for b in scale.bands] == [
        "1d · XS",
        "2-3d · S",
        "5-7d · M",
        "10-15d · L",
    ]
    assert scale.coordination_buffers.cross_office_days == 10
    assert scale.coordination_buffers.external_vendor_days == 15
    with pytest.raises(ValidationError):
        EffortBandSpec(band="S", min_days=5.0, max_days=2.0, default_days=3.0)

    epic = EpicSpec(
        epic_id="ipeds-fall-2026",
        title="IPEDS Fall Enrollment Filing",
        work_category="statutory_reporting",
        owner_office="ir",
        epic_fte=0.5,
        start_date="2026-09-01",
        target_end_date="2026-10-30",
        sop_id="SOP-01",
    )
    assert epic.epic_id == "ipeds-fall-2026"
    with pytest.raises(ValidationError):
        EpicSpec(epic_id="bad", title="Bad Date", start_date="09/01/2026")

    # Dignity guardrail: WorkReportSummary forbids arbitrary extra fields (e.g. per-analyst rankings).
    report = WorkReportSummary(
        period_label="FY27",
        fte_share_by_category={"statutory_reporting": 0.45, "strategic_project": 0.35},
        median_active_business_days=3.2,
        median_wait_on_hold_days=8.5,
    )
    assert report.period_label == "FY27"
    with pytest.raises(ValidationError):
        WorkReportSummary.model_validate({"period_label": "FY27", "analyst_leaderboard": []})

    rule = RetentionPolicyRule(
        record_class="title_iv_financial_aid",
        authority="34 CFR 668.24",
        min_retention_days=1095,
        max_retention_days=2555,
    )
    assert rule.disposition_action == "archive_worm"
    with pytest.raises(ValidationError):
        RetentionPolicyRule(record_class="bad", authority="GLBA", min_retention_days=730, max_retention_days=365)

    manifest = ExportBundleManifest(
        profile="statutory",
        created_at_utc="2026-12-28T20:00:00Z",
        git_sha="018e9c5",
        artifact_hashes={"ipeds_ef.txt": "a" * 64},
    )
    assert manifest.schema_version == "1.0"

    # Keep minimal runtime helper scripts strictly stdlib-only (no pydantic imports).
    for rel in (
        "scripts/runtime_env.py",
        "scripts/brand_tokens.py",
        "scripts/http_security.py",
        "scripts/structured_log.py",
    ):
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "import pydantic" not in src and "from pydantic" not in src, f"{rel} must stay stdlib-only"
