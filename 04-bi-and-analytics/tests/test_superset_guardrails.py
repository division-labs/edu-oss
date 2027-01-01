"""Apache Superset dataset perimeter, FERPA suppression, native filters, and BI/Analyst DuckDB snapshots."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import REPO_ROOT, DASHBOARD_PATH

def test_dashboard_uses_only_semantic_and_gold_datasets() -> None:
    import runpy

    dash = json.loads(DASHBOARD_PATH.read_text(encoding="utf-8"))
    assert dash["certification_badge"] == "Institutionally Certified"
    assert dash["slug"] == "eduoss-executive-command-center"
    assert "snapshot_type = 'census'" in dash["snapshot_watermark"]
    assert len(dash["tabs"]) == 6

    for tab in dash["tabs"]:
        for ds in tab["datasets"]:
            assert ds.startswith(("main_semantic.", "main_gold.")), f"Disallowed dataset {ds}"
            assert not ds.endswith("_vw"), f"Live OLTP view {ds} disallowed in Superset"
        for chart in tab["charts"]:
            assert "source" not in chart, f"Invalid raw source reference in chart: {chart}"

    snap_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/duckdb_snapshots.py"))
    spec_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/dashboard_specs.py"))
    assert spec_mod["load_dashboard_spec"]() == dash
    eligible = snap_mod["get_bi_eligible_models"]()
    assert ("main_gold", "mart_acts_cohort_extract") not in eligible
    assert ("main_gold", "fct_survey_frame") not in eligible
    assert ("main_gold", "fct_survey_responses") not in eligible

    cb_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/build_cookbook.py"))
    catalog_md = cb_mod["_render_medallion_catalog_markdown"]()
    assert "Silver Intermediate & Conformed" in catalog_md
    assert "mart_cds_enrollment_admissions" in catalog_md
    assert "FORBIDDEN_SQL_PATTERNS" not in (REPO_ROOT / "05-service-delivery-and-pm/ticketing/build_cookbook.py").read_text(encoding="utf-8")


def test_dashboard_enforces_ferpa_suppression_rls_and_accessibility() -> None:
    dash = json.loads(DASHBOARD_PATH.read_text(encoding="utf-8"))
    assert dash["accessibility"]["summary_table_fallback"] is True
    assert "Okabe-Ito" in dash["color_palette"]["name"]
    assert "provost_user" in dash["rls_roles"]
    assert "dean_eng_user" in dash["rls_roles"]
    assert len(dash["rls_rules"]) == 2

    ret_tab = next(t for t in dash["tabs"] if t["id"] == "tab_retention_equity")
    metrics = ret_tab["charts"][0]["metrics"]
    assert "cohort_n_suppressed" in metrics
    assert "retention_rate_pct" in metrics
    assert "suppression_status" in ret_tab["charts"][1]["metrics"]


def test_superset_config_gates_oidc_on_production(monkeypatch: pytest.MonkeyPatch) -> None:
    import runpy

    monkeypatch.setenv("EDUOSS_ENV", "sandbox")
    sandbox_cfg = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/superset_config.py"))
    assert "OAUTH_PROVIDERS" not in sandbox_cfg
    assert "FLASK_APP_MUTATOR" not in sandbox_cfg

    monkeypatch.setenv("EDUOSS_ENV", "demo")
    demo_cfg = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/superset_config.py"))
    assert "FLASK_APP_MUTATOR" in demo_cfg
    assert demo_cfg["DEMO_PROXY_USER_MAP"]["dean_eng_user@eduoss.local"] == "dean_eng_user"
    assert demo_cfg["DEMO_PROXY_USER_MAP"]["ir_analyst@eduoss.local"] == "ir_analyst"
    assert demo_cfg["DEMO_PROXY_USER_MAP"]["admin@eduoss.local"] == "admin"

    monkeypatch.setenv("EDUOSS_ENV", "production")
    monkeypatch.setenv("REDIS_HOST", "superset-redis")
    monkeypatch.setenv("OIDC_ISSUER_URL", "https://sso.university.edu/realms/eduoss")
    monkeypatch.setenv("OIDC_CLIENT_ID", "eduoss-superset")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "Prod_Oidc_Secret_9988")
    prod_cfg = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/superset_config.py"))
    assert prod_cfg["AUTH_TYPE"] == 4
    assert prod_cfg["OAUTH_PROVIDERS"][0]["remote_app"]["client_id"] == "eduoss-superset"
    assert prod_cfg["AUTH_ROLES_MAPPING"]["eduoss-dean-eng"] == ["EduOSS_Dean_ENG"]
    assert prod_cfg["AUTH_ROLES_MAPPING"]["eduoss-provost"] == ["EduOSS_Provost"]
    assert prod_cfg["AUTH_ROLES_MAPPING"]["eduoss-ir-analyst"] == ["EduOSS_IR_Analyst"]
    assert "_build_oidc_security_manager" in prod_cfg
    assert prod_cfg["RATELIMIT_STORAGE_URI"] == "redis://superset-redis:6379/2"
    assert "SQLALCHEMY_DATABASE_URI" not in prod_cfg

    # superset.rbac strips can_csv / can_export_csv from EduOSS_Dean_ENG
    rbac_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/rbac.py"))
    sample_perms = [
        {"id": 1, "permission": {"name": "can_read"}, "view_menu": {"name": "Dashboard"}},
        {"id": 2, "permission": {"name": "can_csv"}, "view_menu": {"name": "Superset"}},
        {"id": 3, "permission": {"name": "can_export_csv"}, "view_menu": {"name": "Superset"}},
        {"id": 4, "permission": {"name": "datasource_access"}, "view_menu": {"name": "[eduoss_duckdb_bi].[mart_ipeds_retention](id:10)"}},
    ]
    dean_perms = rbac_mod["filter_dean_role_permissions"](sample_perms, [1, 2, 3], {"10"})
    assert dean_perms == [1, 4]

    monkeypatch.setenv("SUPERSET_SQLALCHEMY_DATABASE_URI", "postgresql+psycopg2://superset:pw@superset-db:5432/superset")
    pg_cfg = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/superset_config.py"))
    assert pg_cfg["SQLALCHEMY_DATABASE_URI"] == "postgresql+psycopg2://superset:pw@superset-db:5432/superset"


def test_bi_duckdb_snapshot_excludes_restricted_models(tmp_path: Path) -> None:
    import runpy

    import duckdb

    mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/duckdb_snapshots.py"))
    src_db = tmp_path / "src.duckdb"
    bi_db = tmp_path / "bi.duckdb"

    con = duckdb.connect(str(src_db))
    con.execute("CREATE SCHEMA main_gold")
    con.execute("CREATE SCHEMA main_semantic")
    con.execute("CREATE TABLE main_gold.dim_academic_calendar AS SELECT 1 AS id")
    con.execute("CREATE TABLE main_gold.mart_ipeds_retention AS SELECT 1 AS id")
    con.execute("CREATE TABLE main_gold.mart_acts_cohort_extract AS SELECT 1 AS id")
    con.execute("CREATE TABLE main_gold.fct_survey_frame AS SELECT 1 AS id")
    con.execute("CREATE TABLE main_gold.fct_survey_responses AS SELECT 1 AS id")
    con.execute("CREATE TABLE main_semantic.sem_enrollment_kpis AS SELECT 1 AS id")
    con.close()

    # Pre-populate a stale L4 table in bi_db to confirm atomic replacement removes it
    stale = duckdb.connect(str(bi_db))
    stale.execute("CREATE SCHEMA main_gold")
    stale.execute("CREATE TABLE main_gold.fct_survey_frame AS SELECT 99 AS id")
    stale.close()

    exported = mod["build_bi_duckdb_snapshot"](src_duckdb=src_db, bi_duckdb=bi_db)
    assert set(exported) == {
        "main_gold.dim_academic_calendar",
        "main_gold.mart_ipeds_retention",
        "main_semantic.sem_enrollment_kpis",
    }

    chk = duckdb.connect(str(bi_db), read_only=True)
    actual = {
        f"{r[0]}.{r[1]}"
        for r in chk.execute("SELECT table_schema, table_name FROM information_schema.tables").fetchall()
    }
    chk.close()
    assert actual == set(exported)
    assert "main_gold.mart_acts_cohort_extract" not in actual
    assert "main_gold.fct_survey_frame" not in actual
    assert "main_gold.fct_survey_responses" not in actual


def test_superset_tab_scoped_native_filters_and_column_descriptions() -> None:
    import runpy

    mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/dashboard_specs.py"))
    snap_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/duckdb_snapshots.py"))
    ds_ids = {
        "sem_enrollment_kpis": 1,
        "mart_ipeds_retention": 3,
        "mart_student_risk_holds": 4,
        "mart_course_bottlenecks": 5,
        "mart_net_tuition_aid": 6,
        "mart_cds_enrollment_admissions": 7,
        "mart_ipeds_fall_enrollment_gr": 8,
        "mart_ipeds_gr_om_outcomes": 9,
        "fct_institutional_planning_events": 13,
    }
    chart_groups = {
        "tab1_kpis": [1, 2, 3],
        "tab1_term_charts": [4, 5, 6],
        "tab2": [7, 8],
        "tab3": [11, 12, 13],
        "tab4": [14, 15, 16],
        "tab5_cds": [17, 18],
        "tab5_grad": [19, 20],
        "tab6_term": [22, 23, 24],
        "tab6_milestones": [22],
        "tab6_where_now": [25],
    }
    nfs = mod["build_dashboard_native_filters"](ds_ids, chart_groups, has_ftft_ret=True, has_ipeds_gr=True)
    by_id = {f["id"]: f for f in nfs}
    assert len(nfs) == 13
    # Enrollment Term Code excludes fixed latest-term KPI cards (1,2,3) and never leaks to other tabs
    assert by_id["NATIVE_FILTER-TERM"]["scope"] == {"rootPath": ["TAB-1"], "excluded": [1, 2, 3]}
    assert by_id["NATIVE_FILTER-TERM"]["chartsInScope"] == [4, 5, 6]
    # Student Campus applies strictly to TAB-1 & TAB-4 (never mart_course_bottlenecks)
    assert by_id["NATIVE_FILTER-CAMPUS"]["tabsInScope"] == ["TAB-1", "TAB-4"]
    assert set(by_id["NATIVE_FILTER-CAMPUS"]["chartsInScope"]) == {1, 2, 3, 4, 5, 6, 14, 15, 16}
    # Course DFW keeps class_campus_code distinct from student_campus_code
    assert by_id["NATIVE_FILTER-CLASS-CAMPUS"]["targets"][0]["column"]["name"] == "class_campus_code"
    assert by_id["NATIVE_FILTER-CLASS-CAMPUS"]["tabsInScope"] == ["TAB-3"]
    # Tab 5 separates CDS reporting_term_code from 6-yr IPEDS GR cohort_term_code
    assert by_id["NATIVE_FILTER-CDS-TERM"]["chartsInScope"] == [17, 18]
    assert by_id["NATIVE_FILTER-GRAD-COHORT-TERM"]["chartsInScope"] == [19, 20]
    # Tab 6 excludes fixed current-quarter Where Are We Now? table from Planning Term
    assert 25 in by_id["NATIVE_FILTER-PLANNING-TERM"]["scope"]["excluded"]
    assert 25 not in by_id["NATIVE_FILTER-PLANNING-TERM"]["chartsInScope"]

    # Cross-filter chart_configuration scopes each chart strictly within its own tab
    cc, gc = mod["build_dashboard_chart_configuration"](
        {"TAB-1": [1, 2, 3], "TAB-3": [11, 12, 13]}
    )
    assert cc["1"]["crossFilters"]["chartsInScope"] == [2, 3]
    assert cc["11"]["crossFilters"]["scope"]["rootPath"] == ["TAB-3"]
    assert set(gc["chartsInScope"]) == {1, 2, 3, 11, 12, 13}

    # Governance + dbt schema.yml descriptions cover both core role-playing & Data Refresh Calendar columns
    descs = snap_mod["load_column_governance_descriptions"]()
    assert "student_campus_code" in descs and "class_campus_code" in descs
    assert "cohort_term_code" in descs and "retention_term_code" in descs
    assert "data_element_id" in descs and "sla_max_latency_hours" in descs


def test_superset_tab345_modality_discount_yield_and_race_charts() -> None:
    dash = json.loads(DASHBOARD_PATH.read_text(encoding="utf-8"))
    tabs_by_id = {t["id"]: t for t in dash["tabs"]}
    expected_charts = {
        "tab_course_bottlenecks": "Campus & Modality DFW Comparison",
        "tab_net_tuition_aid": "Institutional Discount Rate (%) & Endowed Aid Offset",
        "tab_admissions_graduation": "CDS Admit Rate (%) & Yield Rate (%) Trend",
    }
    for tab_id, title in expected_charts.items():
        titles = {c["title"] for c in tabs_by_id[tab_id]["charts"]}
        assert title in titles, f"Missing {title} on {tab_id}"
    assert "IPEDS 150% 6-Year Graduation Rate by Race/Ethnicity" in {
        c["title"] for c in tabs_by_id["tab_admissions_graduation"]["charts"]
    }

    boot_src = (REPO_ROOT / "04-bi-and-analytics/superset/dashboard_specs.py").read_text(encoding="utf-8")
    om_src = (REPO_ROOT / "03-data-governance/scripts/load_openmetadata_governance.py").read_text(encoding="utf-8")
    for title in (
        "Campus & Modality DFW Comparison",
        "Institutional Discount Rate (%) & Endowed Aid Offset",
        "CDS Admit Rate (%) & Yield Rate (%) Trend",
        "IPEDS 150% 6-Year Graduation Rate by Race/Ethnicity",
    ):
        assert title in boot_src, f"{title} missing from dashboard_specs.py"
        assert title in om_src, f"{title} missing from load_openmetadata_governance.py chart_specs"

    gr_sql = (
        REPO_ROOT / "02-elt-and-orchestration/university_analytics/models/marts/federal/mart_ipeds_fall_enrollment_gr.sql"
    ).read_text(encoding="utf-8")
    assert "ferpa_suppress_value" in gr_sql and "ferpa_suppress_count" in gr_sql
    macro_sql = (
        REPO_ROOT / "02-elt-and-orchestration/university_analytics/macros/ferpa_suppression.sql"
    ).read_text(encoding="utf-8")
    assert "ferpa_suppress_value" in macro_sql and "ferpa_suppression_threshold" in macro_sql


def test_option_b_analyst_access_policy_snapshot_and_superset_role_isolation(tmp_path: Path) -> None:
    """Verify #260: AnalystAccessPolicy, snapshot vs. overnight Silver separation, plaintext SSN block & RBAC isolation."""
    import runpy

    import duckdb

    ps_mod = runpy.run_path(str(REPO_ROOT / "eduoss/contracts/provision.py"))
    cfg = ps_mod["EduossProvisionConfig"]()
    assert cfg.analyst_access.enable_superset_analyst_db is True
    assert cfg.analyst_access.allow_student_names_and_contact is True
    assert cfg.analyst_access.allow_birth_date is True
    assert cfg.analyst_access.allow_ssn_hash_join_key is True
    assert cfg.analyst_access.allow_l4_restricted_tables is False
    env_out = ps_mod["provision_to_env_overrides"](cfg)
    assert env_out["EDUOSS_ANALYST_ENABLE_SUPERSET_DB"] == "true"
    assert env_out["EDUOSS_ANALYST_ALLOW_L4"] == "false"

    bs_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/duckdb_snapshots.py"))
    rbac_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/rbac.py"))
    src_db = tmp_path / "src.duckdb"
    anl_db = tmp_path / "analyst.duckdb"
    manifest_p = tmp_path / "manifest.json"
    manifest_p.write_text(
        json.dumps(
            {
                "nodes": {
                    "model.u.stg_sis__students": {
                        "resource_type": "model",
                        "schema": "main_silver",
                        "name": "stg_sis__students",
                        "meta": {"sensitivity_level": "L3_Confidential"},
                    },
                    "model.u.stg_sis__financial_aid": {
                        "resource_type": "model",
                        "schema": "main_silver",
                        "name": "stg_sis__financial_aid",
                        "meta": {"sensitivity_level": "L4_Restricted"},
                    },
                    "snapshot.u.snp_student_term_snapshots": {
                        "resource_type": "snapshot",
                        "schema": "snapshots",
                        "name": "snp_student_term_snapshots",
                        "meta": {"sensitivity_level": "L3_Confidential"},
                    },
                    "snapshot.u.snp_financial_aid_snapshots": {
                        "resource_type": "snapshot",
                        "schema": "snapshots",
                        "name": "snp_financial_aid_snapshots",
                        "meta": {"sensitivity_level": "L4_Restricted"},
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    con = duckdb.connect(str(src_db))
    con.execute("CREATE SCHEMA main_silver; CREATE SCHEMA snapshots; CREATE SCHEMA main_gold;")
    con.execute(
        "CREATE TABLE main_silver.stg_sis__students "
        "(person_id INT, university_id VARCHAR, ssn VARCHAR, ssn_hash VARCHAR, legal_first_name VARCHAR, birth_date DATE)"
    )
    con.execute("INSERT INTO main_silver.stg_sis__students VALUES (1, 'U1001', '123-45-6789', 'hash_abc', 'Ada', DATE '2004-05-01')")
    con.execute("CREATE TABLE main_silver.stg_sis__financial_aid (person_id INT, sai INT)")
    con.execute("INSERT INTO main_silver.stg_sis__financial_aid VALUES (1, 1500)")
    con.execute(
        "CREATE TABLE snapshots.snp_student_term_snapshots "
        "(person_id INT, term_code VARCHAR, career_code VARCHAR, is_frozen BOOLEAN, dbt_valid_to TIMESTAMP)"
    )
    con.execute("INSERT INTO snapshots.snp_student_term_snapshots VALUES (1, '20253', 'UG', TRUE, NULL)")
    con.execute("CREATE TABLE snapshots.snp_financial_aid_snapshots (person_id INT, sai INT)")
    con.execute(
        "CREATE TABLE main_gold.dim_academic_calendar "
        "(term_code VARCHAR, career_code VARCHAR, academic_year VARCHAR, calendar_date DATE, is_census_day BOOLEAN, is_midterm_day BOOLEAN, is_eot_day BOOLEAN)"
    )
    con.execute("INSERT INTO main_gold.dim_academic_calendar VALUES ('20253', 'UG', '2025-26', DATE '2025-09-08', TRUE, FALSE, FALSE)")
    con.close()

    exported = bs_mod["build_analyst_duckdb_snapshot"](
        src_duckdb=src_db,
        analyst_duckdb=anl_db,
        manifest_path=manifest_p,
    )
    assert "main_silver.stg_sis__students" in exported
    assert "main_snapshots.snp_student_term_snapshots" in exported
    assert "main_snapshots.v_student_term_milestones" in exported
    assert "main_silver.stg_sis__financial_aid" not in exported
    assert "main_snapshots.snp_financial_aid_snapshots" not in exported

    con_r = duckdb.connect(str(anl_db), read_only=True)
    cols = {r[0] for r in con_r.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='main_silver' AND table_name='stg_sis__students'").fetchall()}
    assert "ssn" not in cols
    assert {"person_id", "university_id", "ssn_hash", "legal_first_name", "birth_date"} <= cols
    ms_rows = con_r.execute("SELECT snapshot_type FROM main_snapshots.v_student_term_milestones").fetchall()
    assert ms_rows == [("census",)]
    con_r.close()

    # Superset RBAC helpers: Provost locked strictly to eduoss_duckdb_bi; Analyst gets both DBs + sql_lab
    perms = [
        {"id": 1, "permission": {"name": "all_database_access"}, "view_menu": {"name": "all_database_access"}},
        {"id": 2, "permission": {"name": "all_datasource_access"}, "view_menu": {"name": "all_datasource_access"}},
        {"id": 3, "permission": {"name": "can_read"}, "view_menu": {"name": "Dashboard"}},
        {"id": 4, "permission": {"name": "database_access"}, "view_menu": {"name": "[eduoss_duckdb_bi].(id:1)"}},
        {"id": 5, "permission": {"name": "database_access"}, "view_menu": {"name": "[eduoss_duckdb_analyst].(id:2)"}},
        {"id": 6, "permission": {"name": "can_sqllab"}, "view_menu": {"name": "Superset"}},
        {"id": 7, "permission": {"name": "can_csv"}, "view_menu": {"name": "Superset"}},
    ]
    prov = rbac_mod["filter_provost_role_permissions"](perms, [1, 2, 3, 7])
    assert 4 in prov and 5 not in prov and 1 not in prov and 2 not in prov
    anl = rbac_mod["filter_analyst_role_permissions"](perms, [1, 2, 3, 7], [6])
    assert {3, 4, 5, 6, 7}.issubset(set(anl)) and 1 not in anl and 2 not in anl
