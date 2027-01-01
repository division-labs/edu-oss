"""End-to-end tests for Composable RBAC, dynamic N x M taxonomy, authz-pdp sidecar, /settings/, and DuckDB redaction catalog (#293)."""

from __future__ import annotations

import json
import logging
import sys
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import duckdb
import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
_BI_DIR = str(REPO_ROOT / "04-bi-and-analytics")
_AI_DIR = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
for _p in (str(REPO_ROOT), _BI_DIR, _AI_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ai_assistant import cookbook_api, cookbook_audit_store, portal_ui
from eduoss.authz.pdp import make_pdp_handler
from eduoss.contracts.governance import load_classification_taxonomy
from eduoss.contracts.provision import (
    ConsoleAccessMatrix,
    DataPerimeterMatrix,
    PermissionMatrix,
    PrincipalAssignment,
    RoleDefinition,
    WorkflowGatesMatrix,
    WorkspaceProfileMatrix,
)
from eduoss.authz.store import RbacPolicyStore, check_permission, verify_rbac_audit_chain
from superset import duckdb_snapshots


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            body = json.loads(raw) if raw.strip().startswith("{") else {"raw": raw}
            return resp.status, dict(resp.headers.items()), body
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        body = json.loads(raw) if raw.strip().startswith("{") else {"raw": raw}
        return err.code, dict(err.headers.items()), body


def test_role_schema_enforces_analyst_l4_readonly_and_dual_axis_merge(tmp_path: Path) -> None:
    """Analysts can hold domain-scoped L4 read-only access, never admin_rw write-over on L4 records."""
    with pytest.raises(ValidationError, match="admin_rw"):
        RoleDefinition(
            role_id="rogue_analyst",
            display_name="Rogue Analyst",
            is_system=False,
            permissions=PermissionMatrix(
                data_perimeter=DataPerimeterMatrix(
                    sensitivity_ceiling="L4_Restricted",
                    allow_ferpa_student_records=True,
                ),
                workspaces=WorkspaceProfileMatrix(tabularis_tier="admin_rw"),
            ),
        )

    store = RbacPolicyStore(
        db_path=tmp_path / "rbac.db",
        audit_path=tmp_path / "rbac_audit.jsonl",
        env={"EDUOSS_ENV": "demo", "EDUOSS_SECURITY_PROFILE": "demo"},
    )
    fin_role = RoleDefinition(
        role_id="finance_analyst",
        display_name="Finance Analyst",
        description="Domain-scoped L4 read-only finance analyst (non-FERPA)",
        permissions=PermissionMatrix(
            consoles=ConsoleAccessMatrix(superset="write_trigger", cookbook="write_trigger", tabularis="read"),
            data_perimeter=DataPerimeterMatrix(
                sensitivity_ceiling="L4_Restricted",
                allow_ferpa_student_records=False,
                data_domains=["finance"],
                rls_scope="all",
            ),
            workflows=WorkflowGatesMatrix(cookbook_publish=True, cookbook_offices=["finance"]),
            workspaces=WorkspaceProfileMatrix(tabularis_tier="analyst_ro"),
        ),
    )
    store.upsert_role(fin_role, actor="admin@eduoss.local")
    store.upsert_assignment(
        PrincipalAssignment(principal_type="user", principal_id="fin@university.edu", role_id="finance_analyst"),
        actor="admin@eduoss.local",
    )

    eff = store.resolve_effective_access("fin@university.edu", [])
    assert eff.is_active is True
    assert eff.permissions.data_perimeter.sensitivity_ceiling == "L4_Restricted"
    assert eff.permissions.data_perimeter.allow_ferpa_student_records is False
    assert eff.permissions.data_perimeter.data_domains == ["finance"]
    assert check_permission(eff, "data:tier:L4_Restricted")[0] is True
    assert check_permission(eff, "data:ferpa:T1_Non_FERPA")[0] is True
    assert check_permission(eff, "data:ferpa:T3_Directory_Info")[0] is True
    assert check_permission(eff, "data:ferpa:T4_FERPA_Record")[0] is False
    assert check_permission(eff, "data:domain:finance")[0] is True
    assert check_permission(eff, "data:domain:surveys_irb")[0] is False
    assert check_permission(eff, "workflow:cookbook_office:finance")[0] is True
    assert check_permission(eff, "workflow:cookbook_office:registrar")[0] is False
    assert check_permission(eff, "console:settings:read")[0] is False


def test_dynamic_custom_campus_taxonomy_3x2_works_without_code_changes(tmp_path: Path) -> None:
    """Custom campus YAML taxonomies (e.g., 3-level P1-P3 x 2-state Privacy) drive RBAC & PDP dynamically."""
    custom_yaml = tmp_path / "custom_taxonomy.yaml"
    custom_yaml.write_text(
        """
version: "1.0"
taxonomy:
  name: campus_3x2
  sensitivity_axis_label: Risk
  privacy_axis_label: StudentPrivacy
  sensitivity_levels:
    - tag: P1_Open
      level: 1
      short_label: P1
    - tag: P2_Campus
      level: 2
      short_label: P2
    - tag: P3_HighRisk
      level: 3
      short_label: P3
  privacy_tiers:
    - tag: F1_Institutional
      level: 1
      short_label: F1
    - tag: F2_StudentRecord
      level: 2
      short_label: F2
""".strip()
        + "\n",
        encoding="utf-8",
    )
    tax = load_classification_taxonomy(taxonomy_path=custom_yaml)
    assert [t.tag for t in tax.sensitivity_levels] == ["P1_Open", "P2_Campus", "P3_HighRisk"]
    assert [t.tag for t in tax.privacy_tiers] == ["F1_Institutional", "F2_StudentRecord"]

    store = RbacPolicyStore(
        db_path=tmp_path / "rbac_custom.db",
        audit_path=tmp_path / "rbac_custom_audit.jsonl",
        env={"EDUOSS_ENV": "demo", "EDUOSS_ALLOW_UI_L4_GRANT": "false"},
        taxonomy=tax,
    )
    # Top tier in this custom taxonomy is P3_HighRisk; EDUOSS_ALLOW_UI_L4_GRANT=false blocks UI grants of P3_HighRisk.
    with pytest.raises(PermissionError, match="P3_HighRisk"):
        store.upsert_role(
            RoleDefinition(
                role_id="custom_high",
                display_name="High Risk Role",
                permissions=PermissionMatrix(
                    data_perimeter=DataPerimeterMatrix(
                        sensitivity_ceiling="P3_HighRisk",
                        allow_ferpa_student_records=True,
                    )
                ),
            ),
            actor="admin@eduoss.local",
        )

    store.upsert_role(
        RoleDefinition(
            role_id="custom_mid",
            display_name="Campus Mid Role",
            permissions=PermissionMatrix(
                consoles=ConsoleAccessMatrix(superset="read"),
                data_perimeter=DataPerimeterMatrix(
                    sensitivity_ceiling="P2_Campus",
                    allow_ferpa_student_records=False,
                ),
            ),
        ),
        actor="admin@eduoss.local",
    )
    store.upsert_assignment(
        PrincipalAssignment(principal_type="user", principal_id="mid@campus.edu", role_id="custom_mid"),
        actor="admin@eduoss.local",
    )
    eff = store.resolve_effective_access("mid@campus.edu", [])
    assert check_permission(eff, "data:tier:P2_Campus", taxonomy=tax)[0] is True
    assert check_permission(eff, "data:tier:P3_HighRisk", taxonomy=tax)[0] is False
    assert check_permission(eff, "data:privacy:F1_Institutional", taxonomy=tax)[0] is True
    assert check_permission(eff, "data:privacy:F2_StudentRecord", taxonomy=tax)[0] is False


def test_pause_revoke_auto_resume_last_admin_guard_and_audit_chain(tmp_path: Path) -> None:
    """Pause/Revoke overrides IdP groups, auto-expires paused_until, blocks last-admin lockout, and hash-chains audit."""
    audit_path = tmp_path / "rbac_audit.jsonl"
    store = RbacPolicyStore(
        db_path=tmp_path / "rbac.db",
        audit_path=audit_path,
        env={"EDUOSS_ENV": "demo", "EDUOSS_SECURITY_PROFILE": "demo"},
    )

    # Pause an IR analyst who has BOTH direct user grant AND IdP group membership.
    past = (datetime.now(UTC) - timedelta(minutes=5)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    future = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    store.set_override(
        "ir_analyst@eduoss.local",
        "paused",
        reason="Temporary sabbatical hold",
        paused_until=future,
        actor="admin@eduoss.local",
    )
    eff_paused = store.resolve_effective_access("ir_analyst@eduoss.local", ["eduoss-ir-analyst"])
    assert eff_paused.is_active is False
    assert eff_paused.status == "paused"
    assert check_permission(eff_paused, "console:dagster:read")[0] is False

    # Timed paused_until in the past auto-resumes transparently.
    store.set_override(
        "ir_analyst@eduoss.local",
        "paused",
        reason="Short maintenance pause",
        paused_until=past,
        actor="admin@eduoss.local",
    )
    eff_resumed = store.resolve_effective_access("ir_analyst@eduoss.local", ["eduoss-ir-analyst"])
    assert eff_resumed.is_active is True
    assert eff_resumed.status == "active"

    # Last-admin lockout guard: remove group admin assignment, then removing/pausing last user admin must fail.
    store.delete_assignment("group", "eduoss-admin", "admin", actor="admin@eduoss.local")
    with pytest.raises(ValueError, match="last active Admin"):
        store.set_override("admin@eduoss.local", "revoked", reason="Accidental lockout", actor="admin@eduoss.local")
    with pytest.raises(ValueError, match="last active Admin"):
        store.delete_assignment("user", "admin@eduoss.local", "admin", actor="admin@eduoss.local")

    # Audit hash chain verifies clean, and detects tampering immediately.
    valid, count, _ = verify_rbac_audit_chain(audit_path)
    assert valid is True and count >= 4
    tampered = audit_path.read_text(encoding="utf-8").replace("Short maintenance pause", "TAMPERED")
    audit_path.write_text(tampered, encoding="utf-8")
    valid_after, _, msg_after = verify_rbac_audit_chain(audit_path)
    assert valid_after is False and "Tampered" in msg_after


def test_authz_pdp_http_end_to_end_and_gitops_locked(tmp_path: Path) -> None:
    """Real HTTP tests for /healthz, /internal/authz, admin-only /settings/, REST CRUD, and gitops_locked."""
    store = RbacPolicyStore(
        db_path=tmp_path / "pdp.db",
        audit_path=tmp_path / "pdp_audit.jsonl",
        env={"EDUOSS_ENV": "demo", "EDUOSS_SECURITY_PROFILE": "demo"},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_pdp_handler(store))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    admin_hdr = {"X-Auth-Request-Email": "admin@eduoss.local", "X-Auth-Request-Groups": "eduoss-admin"}
    analyst_hdr = {"X-Auth-Request-Email": "ir_analyst@eduoss.local", "X-Auth-Request-Groups": "eduoss-ir-analyst"}

    try:
        st, _, body = _http_json(f"{base}/healthz")
        assert st == 200 and body["service"] == "authz-pdp"

        # PDP allows analyst on Dagster, denies analyst on /settings/ (admin-only).
        st_dag, hdr_dag, _ = _http_json(f"{base}/internal/authz?perm=console:dagster:read", headers=analyst_hdr)
        assert st_dag == 200
        assert hdr_dag["X-Eduoss-Role"] == "ir_analyst_user"
        assert hdr_dag["X-Eduoss-Max-Tier"] == "L4_Restricted"
        assert hdr_dag["X-Eduoss-Ferpa-Records"] == "true"

        st_set_anl, _, _ = _http_json(f"{base}/settings/", headers=analyst_hdr)
        assert st_set_anl == 403

        st_set_adm, _, body_adm = _http_json(f"{base}/settings/", headers=admin_hdr)
        assert st_set_adm == 200 and "Access &amp; People" in body_adm["raw"]

        st_state, _, state_body = _http_json(f"{base}/settings/api/state", headers=admin_hdr)
        assert st_state == 200 and len(state_body["roles"]) >= 4
        assert state_body["taxonomy"]["sensitivity_axis_label"] == "Sensitivity"
        assert len(state_body["taxonomy"]["privacy_tiers"]) == 4

        st_rec, _, rec_body = _http_json(f"{base}/settings/api/reconcile", method="POST", headers=admin_hdr, payload={})
        assert st_rec == 200 and len(rec_body["sync"]) == 6

        # Revoke analyst via API -> immediate 403 on /internal/authz!
        st_rev, _, _ = _http_json(
            f"{base}/settings/api/overrides",
            method="POST",
            headers=admin_hdr,
            payload={"principal_id": "ir_analyst@eduoss.local", "status": "revoked", "reason": "Offboarded"},
        )
        assert st_rev == 200
        st_denied, _, _ = _http_json(f"{base}/internal/authz?perm=console:dagster:read", headers=analyst_hdr)
        assert st_denied == 403
    finally:
        server.shutdown()
        server.server_close()

    # Verify gitops_locked blocks UI writes while allowing Read & Export.
    locked_store = RbacPolicyStore(
        db_path=tmp_path / "pdp.db",
        audit_path=tmp_path / "pdp_audit.jsonl",
        env={"EDUOSS_ENV": "demo", "EDUOSS_RBAC_MODE": "gitops_locked"},
    )
    assert locked_store.is_gitops_locked() is True
    assert "rbac" in locked_store.export_provision_fragment()
    with pytest.raises(PermissionError, match="gitops_locked"):
        locked_store.set_override("ir_analyst@eduoss.local", "paused", reason="Should fail", actor="admin@eduoss.local")


def test_duckdb_analyst_snapshot_publishes_v_policy_redacted_columns(tmp_path: Path) -> None:
    """Analyst DuckDB snapshot exposes `main_snapshots.v_policy_redacted_columns` documenting every excluded column."""
    src_db = tmp_path / "src.duckdb"
    anl_db = tmp_path / "analyst.duckdb"
    conn = duckdb.connect(str(src_db))
    conn.execute("CREATE SCHEMA main_snapshots")
    conn.execute(
        """
        CREATE TABLE main_snapshots.snp_student_term_snapshots (
            student_key VARCHAR,
            term_code VARCHAR,
            ssn VARCHAR,
            legal_first_name VARCHAR,
            birth_date DATE,
            is_frozen BOOLEAN,
            dbt_valid_to TIMESTAMP
        )
        """
    )
    conn.execute(
        "INSERT INTO main_snapshots.snp_student_term_snapshots VALUES ('S1', '202510', '123-45-6789', 'Alex', DATE '2003-04-01', TRUE, NULL)"
    )
    conn.close()

    exported = duckdb_snapshots.build_analyst_duckdb_snapshot(
        src_duckdb=src_db,
        analyst_duckdb=anl_db,
        manifest_path=tmp_path / "missing_manifest.json",
        policy={
            "enable_superset_analyst_db": True,
            "include_snapshots_schema": True,
            "include_silver_schema": False,
            "allow_student_names_and_contact": False,
            "allow_birth_date": False,
            "allow_ssn_hash_join_key": True,
        },
    )
    assert "main_snapshots.v_policy_redacted_columns" in exported

    verify = duckdb.connect(str(anl_db), read_only=True)
    rows = verify.execute(
        "SELECT table_name, column_name, policy_flag FROM main_snapshots.v_policy_redacted_columns ORDER BY column_name"
    ).fetchall()
    kept_cols = [
        r[0]
        for r in verify.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='main_snapshots' AND table_name='snp_student_term_snapshots'"
        ).fetchall()
    ]
    verify.close()

    assert "ssn" not in kept_cols and "legal_first_name" not in kept_cols and "birth_date" not in kept_cols
    assert {r[1] for r in rows} == {"birth_date", "legal_first_name", "ssn"}


def test_portal_settings_corner_is_admin_only_and_cookbook_office_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Portal lower-right dog-ear Settings gear is shown only for Admin (or explicit settings role), and Cookbook enforces offices/gitops_locked."""
    cal_stub = lambda: {  # noqa: E731
        "calendar_date": "2026-09-15",
        "fiscal_quarter_label": "FY27 Q1",
        "calendar_quarter_label": "2026 Q3",
        "planning_cycle_code": "FY27",
        "term_code": "202610",
        "active_events": [],
        "upcoming_events": [],
    }
    admin_html = portal_ui.render_portal_html("admin", calendar_provider=cal_stub, ml_enabled_override=False)
    analyst_html = portal_ui.render_portal_html("ir_analyst_user", calendar_provider=cal_stub, ml_enabled_override=False)
    custom_html = portal_ui.render_portal_html(
        "custom_bi",
        calendar_provider=cal_stub,
        ml_enabled_override=False,
        console_levels={"eduai": "none", "superset": "read", "settings": "read"},
    )
    assert 'class="edu-corner-trigger edu-corner-right"' in admin_html
    assert 'class="edu-corner-trigger edu-corner-right"' not in analyst_html
    assert 'class="edu-corner-trigger edu-corner-right"' in custom_html

    # Cookbook office desk & gitops_locked enforcement
    (tmp_path / "_custom_tabs.json").write_text(
        json.dumps([{"slug": "finance", "title": "Finance Desk", "owner_office": "finance"}]),
        encoding="utf-8",
    )

    class _DummyHandler:
        path = "/cookbook-api/save"

        def __init__(self, headers: dict[str, str]) -> None:
            self.headers = headers
            self.last_status: int | None = None

        def _resolve_user_email(self) -> str:
            return "user@university.edu"

        def _send_bytes(self, body: bytes, content_type: str, status: int = 200, *, extra_headers: Any = None) -> None:
            self.last_status = status

    ctx = cookbook_api.CookbookContext(
        source_dir=tmp_path,
        store=cookbook_audit_store.DocumentAuditStore(tmp_path / "cookbook_audit.db"),
        edit_lock=threading.Lock(),
        edit_roles=frozenset({"admin", "ir_analyst_user"}),
        lock_ttl_s=60.0,
        mod_path=tmp_path / "missing.py",
        frappe_url="http://127.0.0.1:8089",
        frappe_public_origin="http://127.0.0.1:8089",
        cookbook_public_url="http://127.0.0.1:8089/cookbook",
        role_emails={},
        logger=logging.getLogger("test.cookbook"),
        calendar_provider=cal_stub,
    )
    h_ok = _DummyHandler({"X-Eduoss-Cookbook-Offices": "finance"})
    assert cookbook_api._require_editor(h_ok, ctx, "finance_analyst", "Denied", rel_path="finance/budget.md") is True

    h_wrong = _DummyHandler({"X-Eduoss-Cookbook-Offices": "registrar"})
    assert cookbook_api._require_editor(h_wrong, ctx, "registrar_analyst", "Denied", rel_path="finance/budget.md") is False
    assert h_wrong.last_status == 403

    monkeypatch.setenv("EDUOSS_RBAC_MODE", "gitops_locked")
    h_locked = _DummyHandler({"X-Eduoss-Cookbook-Offices": "all"})
    assert cookbook_api._require_editor(h_locked, ctx, "admin", "Denied", rel_path="finance/budget.md") is False
    assert h_locked.last_status == 403


def test_custom_scoped_role_rls_propagates_to_eduai_and_superset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Custom `/settings/` role (`dean_bus` with `college:BUS`) never collapses to `ENG` in EduAI or Superset."""
    import duckdb

    from ai_assistant import eduai_engine
    from eduoss.authz.rls import parse_rls_scope
    from eduoss.authz.store import RbacPolicyStore
    from eduoss.contracts.provision import (
        ConsoleAccessMatrix,
        DataPerimeterMatrix,
        PermissionMatrix,
        PrincipalAssignment,
        RoleDefinition,
    )
    from superset.rbac import build_scoped_rls_specs

    store = RbacPolicyStore(tmp_path / "rbac.db")
    bus_role = RoleDefinition(
        role_id="dean_bus",
        display_name="Business Dean",
        description="College of Business scoped viewer",
        permissions=PermissionMatrix(
            consoles=ConsoleAccessMatrix(eduai="read", superset="read", helpdesk="read"),
            data_perimeter=DataPerimeterMatrix(
                sensitivity_ceiling="L2_Internal",
                rls_scope="college:BUS",
                duckdb_schemas=["gold", "semantic"],
            ),
        ),
    )
    store.upsert_role(bus_role, actor="admin@university.edu")
    store.upsert_assignment(
        PrincipalAssignment(
            principal_type="user",
            principal_id="dean.bus@university.edu",
            role_id="dean_bus",
        ),
        actor="admin@university.edu",
    )

    eff = store.resolve_effective_access("dean.bus@university.edu", [])
    assert eff.legacy_role == "dean_bus"
    hdrs = eff.to_headers()
    assert hdrs["X-Eduoss-RLS-Scope"] == "college:BUS"
    assert hdrs["X-Eduoss-Tabularis-Tier"] == "none"

    # Multi-value scope parsing and SQL injection rejection
    multi = parse_rls_scope("college:BUS,CAS")
    assert multi.sql_predicate("college_code") == "college_code IN ('BUS', 'CAS')"
    with pytest.raises(ValueError, match="Invalid rls_scope"):
        parse_rls_scope("college:BUS'; DROP TABLE x;--")

    # Point EduAI dynamic RBAC lookup at this store and verify isolated `:memory:` DuckDB returns ONLY BUS rows
    monkeypatch.setattr("eduoss.authz.store.DEFAULT_RBAC_DB_PATH", tmp_path / "rbac.db")
    bi_db = tmp_path / "bi.duckdb"
    con_w = duckdb.connect(str(bi_db))
    con_w.execute("CREATE SCHEMA main_gold; CREATE SCHEMA main_semantic;")
    con_w.execute(
        "CREATE TABLE main_gold.mart_course_bottlenecks (college_code VARCHAR, subject_code VARCHAR, dfw_rate_pct DOUBLE)"
    )
    con_w.execute(
        "INSERT INTO main_gold.mart_course_bottlenecks VALUES ('ENG', 'ENGR', 24.0), ('BUS', 'ACCT', 19.5)"
    )
    con_w.close()

    rls_con = eduai_engine._open_role_scoped_connection("dean_bus", duckdb_path=bi_db)
    try:
        rows = rls_con.execute("SELECT college_code, subject_code FROM main_gold.mart_course_bottlenecks").fetchall()
    finally:
        rls_con.close()
    assert rows == [("BUS", "ACCT")]

    # Fail-safe FERPA small-cell masking applies automatically to custom non-FERPA roles (`dean_bus`)
    masked = eduai_engine._suppress_small_cells(
        [{"college_code": "BUS", "headcount_n": 4}, {"college_code": "BUS", "headcount_n": 25}],
        role="dean_bus",
    )
    assert masked[0]["headcount_n"] == "Suppressed (n < 10)"
    assert masked[1]["headcount_n"] == 25

    # Superset RLS specs compile dynamic predicates for custom roles
    specs = build_scoped_rls_specs(
        datasets={"mart_ipeds_retention": 10, "mart_course_bottlenecks": 11},
        college_scoped={
            "main_gold.mart_ipeds_retention": "entry_college_code",
            "main_gold.mart_course_bottlenecks": "college_code",
        },
        roles_by_name={"EduOSS_Dean_ENG": 1, "EduOSS_dean_bus": 2},
    )
    clauses_by_role = {(role_id, tbl_id): clause for _n, _d, tbl_id, role_id, clause in specs}
    assert clauses_by_role[(1, 11)] == "college_code = 'ENG'"
    assert clauses_by_role[(2, 11)] == "college_code = 'BUS'"
    assert clauses_by_role[(2, 10)] == "entry_college_code = 'BUS'"
