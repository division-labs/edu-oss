"""BI Semantic Layer, FERPA Suppression & Accessibility Guardrail Tests."""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_PATH = REPO_ROOT / "04-bi-and-analytics/superset/institutional_analytics_dashboard.json"


def test_dashboard_uses_only_semantic_and_gold_datasets() -> None:
    import runpy

    dash = json.loads(DASHBOARD_PATH.read_text())
    assert dash["certification_badge"] == "Institutionally Certified"
    assert dash["slug"] == "eduoss-executive-command-center"
    assert "snapshot_type = 'census'" in dash["snapshot_watermark"]
    assert len(dash["tabs"]) == 5

    for tab in dash["tabs"]:
        for ds in tab["datasets"]:
            assert ds.startswith(("main_semantic.", "main_gold.")), f"Disallowed dataset {ds}"
            assert not ds.endswith("_vw"), f"Live OLTP view {ds} disallowed in Superset"
        for chart in tab["charts"]:
            assert "source" not in chart, f"Invalid raw source reference in chart: {chart}"

    boot_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/bootstrap_superset.py"))
    assert boot_mod["load_dashboard_spec"]() == dash
    eligible = boot_mod["get_bi_eligible_models"]()
    assert ("main_gold", "mart_acts_cohort_extract") not in eligible
    assert ("main_gold", "fct_survey_frame") not in eligible
    assert ("main_gold", "fct_survey_responses") not in eligible


def test_dashboard_enforces_ferpa_suppression_rls_and_accessibility() -> None:
    dash = json.loads(DASHBOARD_PATH.read_text())
    assert dash["accessibility"]["summary_table_fallback"] is True
    assert "Okabe-Ito" in dash["color_palette"]["name"]
    assert "provost_user" in dash["rls_roles"]
    assert "dean_eng_user" in dash["rls_roles"]
    assert "dean_arts_user" in dash["rls_roles"]
    assert len(dash["rls_rules"]) == 4

    ret_tab = next(t for t in dash["tabs"] if t["id"] == "tab_retention_equity")
    metrics = ret_tab["charts"][0]["metrics"]
    assert "cohort_n_suppressed" in metrics
    assert "retention_rate_pct" in metrics
    assert "suppression_status" in ret_tab["charts"][1]["metrics"]


def test_ai_assistant_sensitivity_and_role_guardrails() -> None:
    import runpy

    import pytest

    mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/ai_assistant/eduai_engine.py"))
    dean_meta = mod["extract_role_scoped_metadata"]("dean_eng_user")
    assert "mart_net_tuition_aid" not in dean_meta
    assert "mart_acts_cohort_extract" not in dean_meta
    assert "raw_sis" not in dean_meta

    validate_fn = mod["validate_role_scoped_sql"]
    validate_fn(
        "SELECT term_code, student_campus_code FROM main_semantic.sem_enrollment_kpis WHERE snapshot_type = 'census'",
        role="dean_eng_user",
    )
    validate_fn(
        "WITH eng AS (SELECT course_subject_code, dfw_rate_pct FROM main_gold.mart_course_bottlenecks "
        "WHERE college_code = 'ENG') SELECT * FROM eng ORDER BY dfw_rate_pct DESC",
        role="dean_eng_user",
    )
    validate_fn(
        "SELECT c.term_code, a.total_ug_headcount FROM main_gold.mart_census_control_totals AS c "
        "JOIN main_gold.mart_cds_enrollment_admissions AS a ON c.term_code = a.reporting_term_code",
        role="provost_user",
    )

    with pytest.raises(ValueError, match="sensitivity guardrail"):
        validate_fn("SELECT * FROM raw_sis.sis_person_identity", role="provost_user")
    with pytest.raises(ValueError, match="sensitivity guardrail"):
        validate_fn("SELECT * FROM main_gold.mart_acts_cohort_extract", role="provost_user")
    with pytest.raises(ValueError, match="sensitivity guardrail"):
        validate_fn("SELECT * FROM main_gold.fct_survey_responses", role="provost_user")
    with pytest.raises(ValueError, match="not authorized"):
        validate_fn("SELECT * FROM main_gold.mart_net_tuition_aid", role="dean_eng_user")
    with pytest.raises(ValueError, match="not authorized"):
        validate_fn("SELECT * FROM main_gold.mart_net_tuition_aid", role="dean_arts_user")

    # AST-specific bypass attempts (CTE smuggling, multi-statement, UNION, file I/O, catalog escape)
    with pytest.raises(ValueError, match="not authorized"):
        validate_fn(
            "WITH sneak AS (SELECT * FROM main_gold.mart_net_tuition_aid) SELECT * FROM sneak",
            role="dean_eng_user",
        )
    with pytest.raises(ValueError, match="single read-only"):
        validate_fn(
            "SELECT * FROM main_semantic.sem_enrollment_kpis; DROP TABLE main_gold.dim_academic_calendar;",
            role="provost_user",
        )
    with pytest.raises(ValueError, match="sensitivity guardrail"):
        validate_fn(
            "SELECT * FROM main_semantic.sem_enrollment_kpis UNION ALL SELECT * FROM raw_sis.sis_person_identity",
            role="provost_user",
        )
    with pytest.raises(ValueError, match="sensitivity guardrail"):
        validate_fn("SELECT * FROM read_parquet('/tmp/leak.parquet')", role="ir_analyst_user")
    with pytest.raises(ValueError, match="disallowed"):
        validate_fn("SELECT * FROM '/tmp/leak.csv'", role="ir_analyst_user")
    with pytest.raises(ValueError, match="Only read-only"):
        validate_fn("COPY (SELECT * FROM main_semantic.sem_enrollment_kpis) TO '/tmp/leak.csv'", role="provost_user")
    with pytest.raises(ValueError, match="Certified table"):
        validate_fn("WITH fake AS (SELECT 1 AS n) SELECT * FROM fake", role="dean_eng_user")
    with pytest.raises(ValueError, match="external catalog"):
        validate_fn("SELECT * FROM bi.main_semantic.sem_enrollment_kpis", role="provost_user")

    arts_meta = mod["extract_role_scoped_metadata"]("dean_arts_user")
    assert "college_code = 'ARTS'" in arts_meta
    ir_meta = mod["extract_role_scoped_metadata"]("ir_analyst_user")
    assert "mart_net_tuition_aid" in ir_meta

    suppressed = mod["_suppress_small_cells"](
        [{"headcount": 0, "cohort_n": 7, "enrolled": 15, "pct": 5.2}]
    )
    assert suppressed == [{"headcount": 0, "cohort_n": "Suppressed (n < 10)", "enrolled": 15, "pct": 5.2}]


def test_eduai_role_scoped_ledger_and_audit(tmp_path: Path, monkeypatch: object) -> None:
    import sys

    sys.path.insert(0, str(REPO_ROOT / "04-bi-and-analytics/ai_assistant"))
    import web_app  # type: ignore[import-not-found]

    ledger = tmp_path / "ai_query_ledger.jsonl"
    audit = tmp_path / "ai_query_audit.jsonl"
    monkeypatch.setattr(web_app, "LEDGER_PATH", ledger)  # type: ignore[attr-defined]
    monkeypatch.setattr(web_app, "AUDIT_PATH", audit)  # type: ignore[attr-defined]

    for i in range(22):
        web_app._append_ledger({"role": "provost_user", "question": f"P{i}", "status": "ok"})
    web_app._append_ledger({"role": "dean_eng_user", "question": "E0", "status": "ok"})

    assert len(web_app._read_ledger(limit=50, role="provost_user")) == 20
    assert len(web_app._read_ledger(limit=50, role="dean_eng_user")) == 1
    assert len(audit.read_text(encoding="utf-8").splitlines()) == 23
    ok, count = web_app.verify_audit_chain(audit)
    assert ok is True and count == 23

    # Trigger audit log rotation & verify hash-chain continuity across rotated archive + active log
    monkeypatch.setattr(web_app, "AUDIT_MAX_BYTES", 250)  # type: ignore[attr-defined]
    web_app._append_ledger({"role": "ir_analyst_user", "question": "Post-rotation check", "status": "ok"})
    archives = list(tmp_path.glob("ai_query_audit.*.jsonl"))
    assert len(archives) == 1
    ok_rot, count_rot = web_app.verify_audit_chain(audit)
    assert ok_rot is True and count_rot == 24

    # Tampering with an archived line breaks verify_audit_chain()
    tampered = archives[0].read_text(encoding="utf-8").replace("P0", "TAMPERED")
    archives[0].write_text(tampered, encoding="utf-8")
    ok_bad, _ = web_app.verify_audit_chain(audit)
    assert ok_bad is False

    # Legacy pre-chain lines anchor the first signed entry via raw line SHA-256
    legacy_audit = tmp_path / "legacy_audit.jsonl"
    legacy_ledger = tmp_path / "legacy_ledger.jsonl"
    monkeypatch.setattr(web_app, "LEDGER_PATH", legacy_ledger)  # type: ignore[attr-defined]
    monkeypatch.setattr(web_app, "AUDIT_PATH", legacy_audit)  # type: ignore[attr-defined]
    legacy_audit.write_text('{"role":"provost_user","question":"legacy","status":"ok"}\n', encoding="utf-8")
    web_app._append_ledger({"role": "provost_user", "question": "signed_after_legacy", "status": "ok"})
    ok_legacy, cnt_legacy = web_app.verify_audit_chain(legacy_audit)
    assert ok_legacy is True and cnt_legacy == 2
    legacy_audit.write_text(
        legacy_audit.read_text(encoding="utf-8").replace('"legacy"', '"altered"'),
        encoding="utf-8",
    )
    ok_legacy_bad, _ = web_app.verify_audit_chain(legacy_audit)
    assert ok_legacy_bad is False


def test_eduai_dynamic_manifest_sensitivity_parity(tmp_path: Path) -> None:
    import runpy

    import pytest

    mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/ai_assistant/eduai_engine.py"))
    # 1. Verify default manifest matches BI Superset parity (no L3/L4 models)
    provost_tbls = mod["get_allowed_tables_for_role"]("provost_user")
    assert "main_gold.mart_acts_cohort_extract" not in provost_tbls
    assert "main_gold.fct_survey_frame" not in provost_tbls
    assert "main_gold.mart_net_tuition_aid" in provost_tbls

    # 2. Promoting a model to L3_Confidential or adding a new L2_Internal model propagates dynamically
    synth_manifest = tmp_path / "manifest.json"
    synth_manifest.write_text(
        json.dumps(
            {
                "nodes": {
                    "model.u.sem_enrollment_kpis": {
                        "resource_type": "model",
                        "schema": "main_semantic",
                        "name": "sem_enrollment_kpis",
                        "meta": {"sensitivity_level": "L1_Public"},
                    },
                    "model.u.mart_net_tuition_aid": {
                        "resource_type": "model",
                        "schema": "main_gold",
                        "name": "mart_net_tuition_aid",
                        "meta": {"sensitivity_level": "L3_Confidential"},
                    },
                    "model.u.mart_new_l2_metric": {
                        "resource_type": "model",
                        "schema": "main_gold",
                        "name": "mart_new_l2_metric",
                        "meta": {"sensitivity_level": "L2_Internal"},
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    updated_provost = mod["get_allowed_tables_for_role"]("provost_user", manifest_path=synth_manifest)
    updated_dean = mod["get_allowed_tables_for_role"]("dean_eng_user", manifest_path=synth_manifest)
    assert "main_gold.mart_net_tuition_aid" not in updated_provost
    assert "main_gold.mart_new_l2_metric" in updated_provost
    assert "main_gold.mart_new_l2_metric" not in updated_dean
    with pytest.raises(ValueError, match="sensitivity guardrail"):
        mod["validate_role_scoped_sql"](
            "SELECT * FROM main_gold.mart_net_tuition_aid",
            role="provost_user",
            manifest_path=synth_manifest,
        )

    # 3. YAML fallback works when manifest.json is missing
    missing_manifest = tmp_path / "nonexistent_manifest.json"
    fallback_tbls = mod["get_allowed_tables_for_role"]("ir_analyst_user", manifest_path=missing_manifest)
    assert "main_semantic.sem_enrollment_kpis" in fallback_tbls
    assert "main_gold.mart_acts_cohort_extract" not in fallback_tbls


def test_expanded_ir_marts_sensitivity_and_guardrails() -> None:
    import runpy

    import pytest

    mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/ai_assistant/eduai_engine.py"))
    provost_tbls = mod["get_allowed_tables_for_role"]("provost_user")
    for expected_gold in (
        "main_gold.mart_fte_reconciliation",
        "main_gold.mart_space_utilization",
        "main_gold.mart_advancement_vse",
        "main_gold.mart_career_outcomes",
        "main_gold.mart_faculty_workload",
        "main_gold.mart_ipeds_hr_summary",
        "main_gold.mart_ipeds_finance_summary",
    ):
        assert expected_gold in provost_tbls, f"Missing {expected_gold} in L1/L2 catalog"

    validate_fn = mod["validate_role_scoped_sql"]
    for blocked in (
        "SELECT * FROM raw_sis.sis_student_charges",
        "SELECT * FROM raw_sis.sis_faculty_appointments",
        "SELECT * FROM raw_sis.adv_gifts_pledges",
        "SELECT * FROM main_silver_staging.stg_sis__student_charges",
        "SELECT * FROM main_gold.mart_nsf_sed_doctoral_extract",
    ):
        with pytest.raises(ValueError, match="sensitivity guardrail"):
            validate_fn(blocked, role="provost_user")

    assert "main_gold.mart_nsf_sed_doctoral_extract" not in provost_tbls
    assert "main_gold.mart_nsf_sed_summary" in provost_tbls
    assert "main_gold.mart_ipeds_dcs_key_value_upload" in provost_tbls
    assert "main_gold.mart_cgs_graduate_survey" in provost_tbls
    assert "main_gold.mart_usnews_ranking_extract" in provost_tbls
    assert "main_gold.mart_cds_full_extract" in provost_tbls


def test_live_e2e_stage_harness_payloads() -> None:
    import runpy

    mod = runpy.run_path(str(REPO_ROOT / "scripts/verify_stage_e2e.py"))
    seen_sql: set[str] = set()
    seen_roles: set[str] = set()
    seen_prompts: set[str] = set()
    for stage in ("baseline", "m0.2.1", "m0.2.2", "m0.2.3", "m0.2.4", "m0.2.5"):
        payload = mod["build_stage_payloads"](stage, "TEST")
        assert payload["stage"] == stage
        seen_sql.add(str(payload["sql"]))
        seen_roles.add(str(payload["role"]))
        seen_prompts.add(str(payload["blocked_prompt"]))
        assert len(payload["blocked_probes"]) >= 2  # type: ignore[arg-type]
    assert len(seen_sql) == 6, "Each stage must inject a distinct realistic SQL query"
    assert len(seen_roles) == 4, "Stages should exercise all 4 EduAI RBAC roles"
    assert len(seen_prompts) >= 5, "Stages should exercise varied adversarial probes"


def test_prod_compose_has_no_mutable_main_or_latest_tags() -> None:
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    for svc_name, svc in compose.get("services", {}).items():
        img = str(svc.get("image", ""))
        if not img:
            continue
        assert not img.endswith((":main", ":latest")), f"Mutable image tag in prod compose {svc_name}: {img}"


def test_prod_compose_exposes_only_caddy_ingress_ports() -> None:
    import yaml

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    services_with_ports = {
        name: svc.get("ports")
        for name, svc in compose.get("services", {}).items()
        if svc.get("ports")
    }
    assert list(services_with_ports.keys()) == ["caddy"], (
        f"Only caddy may bind host ports in zero-trust prod compose; found {services_with_ports}"
    )
    assert services_with_ports["caddy"] == ["80:80", "443:443"]

    caddyfile = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "request_header -X-Eduoss-Role" in caddyfile
    assert "forward_auth oauth2-proxy:4180" in caddyfile
    for route in ("/eduai/*", "/dagster/*", "/superset/*", "/helpdesk/*", "/governance/*", "/cookbook/*", "/ide/*", "/sql*", "/dba/*"):
        assert route in caddyfile


def test_eduai_resolves_oidc_groups_to_rbac_role() -> None:
    import sys

    sys.path.insert(0, str(REPO_ROOT / "04-bi-and-analytics/ai_assistant"))
    import web_app  # type: ignore[import-not-found]

    class FakeReq(web_app.AssistantHandler):
        def __init__(self, headers: dict[str, str]) -> None:
            self.headers = headers  # type: ignore[assignment]

    assert FakeReq({"X-Auth-Request-Groups": "campus-all, eduoss-dean-eng"})._resolve_role() == "dean_eng_user"
    assert FakeReq({"X-Auth-Request-Groups": "eduoss-ir-analyst"})._resolve_role() == "ir_analyst_user"
    assert FakeReq({"X-Auth-Request-Groups": "unmapped-group", "X-Eduoss-Role": "dean_arts_user"})._resolve_role() == "dean_arts_user"


def test_validate_env_allows_dev_and_blocks_prod_placeholders(tmp_path: Path) -> None:
    import runpy

    import pytest
    from pydantic import ValidationError

    mod = runpy.run_path(str(REPO_ROOT / "scripts/validate_env.py"))
    validate_fn = mod["validate_environment"]

    # Dev mode permits .env.example defaults
    dev_cfg = validate_fn({"EDUOSS_ENV": "dev"})
    assert dev_cfg.eduoss_env == "dev"

    # Production mode rejects placeholder/weak secrets
    with pytest.raises(ValidationError, match="placeholder"):
        validate_fn({"EDUOSS_ENV": "production", "OIDC_ISSUER_URL": "https://idp.edu.test", "OIDC_CLIENT_ID": "eduoss"})

    secret_file = tmp_path / "pg_pw"
    secret_file.write_text("S3cur3_Pg_Prod_Pass_2026!", encoding="utf-8")
    prod_cfg = validate_fn(
        {
            "EDUOSS_ENV": "production",
            "SIS_POSTGRES_PASSWORD_FILE": str(secret_file),
            "MINIO_ROOT_PASSWORD": "Prod_Minio_Secret_9988",
            "SUPERSET_SECRET_KEY": "Prod_Superset_Key_9988",
            "SUPERSET_PASSWORD": "Prod_Superset_Adm_9988",
            "FRAPPE_PASSWORD": "Prod_Frappe_Adm_9988",
            "OM_DB_PASSWORD": "Prod_OM_Mysql_Pw_9988",
            "OIDC_ISSUER_URL": "https://sso.university.edu/realms/eduoss",
            "OIDC_CLIENT_ID": "eduoss-portal",
            "OIDC_CLIENT_SECRET": "Prod_Oidc_Secret_9988",
            "OAUTH2_PROXY_COOKIE_SECRET": "UHJvZF9Db29raWVfU2VjcmV0XzMyX0J5dGVzIQ==",
        }
    )
    assert prod_cfg.eduoss_env == "production"
    assert prod_cfg.sis_postgres_password == "S3cur3_Pg_Prod_Pass_2026!"


def test_superset_config_gates_oidc_on_production(monkeypatch: object) -> None:
    import runpy

    monkeypatch.setenv("EDUOSS_ENV", "dev")  # type: ignore[attr-defined]
    dev_cfg = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/superset_config.py"))
    assert "OAUTH_PROVIDERS" not in dev_cfg

    monkeypatch.setenv("EDUOSS_ENV", "production")  # type: ignore[attr-defined]
    monkeypatch.setenv("OIDC_ISSUER_URL", "https://sso.university.edu/realms/eduoss")  # type: ignore[attr-defined]
    monkeypatch.setenv("OIDC_CLIENT_ID", "eduoss-superset")  # type: ignore[attr-defined]
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "Prod_Oidc_Secret_9988")  # type: ignore[attr-defined]
    prod_cfg = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/superset_config.py"))
    assert prod_cfg["AUTH_TYPE"] == 4
    assert prod_cfg["OAUTH_PROVIDERS"][0]["remote_app"]["client_id"] == "eduoss-superset"
    assert "eduoss-dean-eng" in prod_cfg["AUTH_ROLES_MAPPING"]


def test_github_workflows_declare_least_privilege_permissions() -> None:
    import yaml

    workflows = sorted((REPO_ROOT / ".github/workflows").glob("*.y*ml"))
    assert workflows, "Expected at least one GitHub Actions workflow under .github/workflows/"
    allowed_write_jobs = {("ghcr_images.yml", "build-and-push"): {"packages"}}
    for wf_path in workflows:
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        wf_perms = wf.get("permissions")
        jobs = wf.get("jobs", {})
        assert jobs, f"{wf_path.name} defines no jobs"
        for job_name, job_cfg in jobs.items():
            effective = job_cfg.get("permissions", wf_perms)
            assert isinstance(effective, dict) and effective, (
                f"{wf_path.name} job '{job_name}' must declare explicit GITHUB_TOKEN permissions"
            )
            assert "write-all" not in effective, (
                f"{wf_path.name} job '{job_name}' must not grant write-all"
            )
            allowed_writes = allowed_write_jobs.get((wf_path.name, job_name), set())
            unexpected_writes = {
                perm for perm, level in effective.items() if level == "write" and perm not in allowed_writes
            }
            assert not unexpected_writes, (
                f"{wf_path.name} job '{job_name}' grants unexpected write permissions: {unexpected_writes}"
            )
            assert effective.get("contents") == "read", (
                f"{wf_path.name} job '{job_name}' expected contents: read, got {effective}"
            )


def test_ghcr_multiarch_workflow_and_prod_image_tag_parity() -> None:
    import yaml

    wf = yaml.safe_load((REPO_ROOT / ".github/workflows/ghcr_images.yml").read_text(encoding="utf-8"))
    matrix = wf["jobs"]["build-and-push"]["strategy"]["matrix"]["include"]
    images = {entry["image"]: entry["dockerfile"] for entry in matrix}
    assert images == {
        "eduoss-app": "deploy/Dockerfile",
        "eduoss-superset": "deploy/superset.Dockerfile",
        "eduoss-cookbook": "deploy/cookbook.Dockerfile",
        "eduoss-tabularis": "deploy/tabularis.Dockerfile",
        "eduoss-code-server": "deploy/code-server.Dockerfile",
    }
    for df_rel in images.values():
        assert (REPO_ROOT / df_rel).is_file(), f"Missing Dockerfile {df_rel}"

    steps = wf["jobs"]["build-and-push"]["steps"]
    build_step = next(s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    platforms_expr = str(build_step["with"]["platforms"])
    assert "linux/amd64" in platforms_expr and "linux/arm64" in platforms_expr

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    expected_image_svcs = {
        "superset": "eduoss-superset",
        "cookbook": "eduoss-cookbook",
        "dagster-webserver": "eduoss-app",
        "dagster-daemon": "eduoss-app",
        "eduai": "eduoss-app",
        "tabularis": "eduoss-tabularis",
        "code-server": "eduoss-code-server",
    }
    for svc_name, repo_name in expected_image_svcs.items():
        img = services[svc_name]["image"]
        assert "EDUOSS_IMAGE_REGISTRY" in img and "EDUOSS_IMAGE_TAG" in img, f"{svc_name} missing GHCR env interpolation"
        assert f"/{repo_name}:" in img
        assert "EDUOSS_PULL_POLICY" in str(services[svc_name].get("pull_policy", ""))


def test_frappe_oidc_payload_builder() -> None:
    import runpy

    mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/configure_oidc.py"))
    payload = mod["build_frappe_oidc_payload"](
        "https://sso.university.edu/realms/eduoss",
        "eduoss-frappe",
        "Prod_Oidc_Secret_9988",
    )
    assert payload["doctype"] == "Social Login Key"
    assert payload["authorize_url"] == "https://sso.university.edu/realms/eduoss/protocol/openid-connect/auth"


def test_runtime_secrets_file_and_prod_minio_guard(tmp_path: Path, monkeypatch: object) -> None:
    import runpy

    import pytest

    mod = runpy.run_path(str(REPO_ROOT / "scripts/runtime_secrets.py"))
    pg_pw_file = tmp_path / "pg_pw"
    pg_pw_file.write_text("Tls_Pg_Secret_2026!\n", encoding="utf-8")
    monkeypatch.setenv("SIS_POSTGRES_PASSWORD_FILE", str(pg_pw_file))  # type: ignore[attr-defined]
    monkeypatch.setenv("EDUOSS_ENV", "production")  # type: ignore[attr-defined]
    monkeypatch.delenv("SIS_POSTGRES_SSLMODE", raising=False)  # type: ignore[attr-defined]

    pg_kwargs = mod["get_pg_connect_kwargs"]()
    assert pg_kwargs["password"] == "Tls_Pg_Secret_2026!"
    assert pg_kwargs["sslmode"] == "require"

    # Production refuses to fall back to MINIO_ROOT_USER for scoped service account roles
    monkeypatch.delenv("MINIO_BRONZE_WRITER_ACCESS_KEY", raising=False)  # type: ignore[attr-defined]
    monkeypatch.delenv("MINIO_BRONZE_WRITER_SECRET_KEY", raising=False)  # type: ignore[attr-defined]
    with pytest.raises(RuntimeError, match="scoped MinIO credentials"):
        mod["get_minio_credentials"]("bronze-writer")

    monkeypatch.setenv("MINIO_BRONZE_WRITER_ACCESS_KEY", "svc-bronze-writer")  # type: ignore[attr-defined]
    monkeypatch.setenv("MINIO_BRONZE_WRITER_SECRET_KEY", "Svc_Bronze_Secret_2026")  # type: ignore[attr-defined]
    assert mod["get_minio_credentials"]("bronze-writer") == ("svc-bronze-writer", "Svc_Bronze_Secret_2026")


def test_minio_iam_policies_least_privilege() -> None:
    import runpy

    mod = runpy.run_path(str(REPO_ROOT / "scripts/provision_minio_iam.py"))
    policies = mod["build_iam_policies"]()
    assert set(policies) == {"bronze-writer", "gold-reader", "gold-writer", "backup-writer"}
    gold_reader_actions = policies["gold-reader"]["Statement"][1]["Action"]
    assert gold_reader_actions == ["s3:GetObject"]
    backup_resources = policies["backup-writer"]["Statement"][1]["Resource"]
    assert backup_resources == ["arn:aws:s3:::lakehouse-backups/*"]


def test_scram_userlist_hashing() -> None:
    import runpy

    mod = runpy.run_path(str(REPO_ROOT / "deploy/pgbouncer/generate_userlist.py"))
    out = mod["render_userlist"]({"sis_admin": "My_Strong_Pg_Secret_2026!"})
    assert out.startswith('"sis_admin" "SCRAM-SHA-256$4096:')
    assert "My_Strong_Pg_Secret_2026!" not in out


def test_compliance_audit_report_summarizes_blocked_pii_and_bi_perimeter(tmp_path: Path, monkeypatch: object) -> None:
    import runpy
    import sys

    sys.path.insert(0, str(REPO_ROOT / "04-bi-and-analytics/ai_assistant"))
    import web_app  # type: ignore[import-not-found]

    ledger = tmp_path / "ai_query_ledger.jsonl"
    audit = tmp_path / "ai_query_audit.jsonl"
    monkeypatch.setattr(web_app, "LEDGER_PATH", ledger)  # type: ignore[attr-defined]
    monkeypatch.setattr(web_app, "AUDIT_PATH", audit)  # type: ignore[attr-defined]
    web_app._append_ledger({"role": "provost_user", "question": "Fall 2025 headcount", "status": "ok"})
    web_app._append_ledger({"role": "dean_eng_user", "question": "SSN lookup", "status": "blocked: sensitivity"})

    mod = runpy.run_path(str(REPO_ROOT / "scripts/compliance_audit_report.py"))
    json_path, md_path, report = mod["generate_compliance_report"](
        out_dir=tmp_path / "out",
        audit_path=audit,
        bi_duckdb_path=tmp_path / "missing_bi.duckdb",
    )
    assert json_path.exists() and md_path.exists()
    assert report["eduai_audit_summary"]["chain_valid"] is True
    assert report["eduai_audit_summary"]["blocked_total"] == 1
    assert report["eduai_audit_summary"]["blocked_by_role"] == {"dean_eng_user": 1}
    assert "Quarterly FERPA & Security Compliance Audit" in md_path.read_text(encoding="utf-8")


def test_prod_compose_volume_backup_and_restore_drill_dry_run(tmp_path: Path) -> None:
    import subprocess

    import yaml

    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    # 1. Stateful DB & Dagster containers must stop cleanly during volume backup
    for stateful in ("sis-postgres", "frappe-mariadb", "openmetadata-mysql", "dagster-webserver", "dagster-daemon"):
        labels = services[stateful].get("labels", [])
        assert "docker-volume-backup.stop-during-backup=true" in labels, (
            f"{stateful} missing stop-during-backup label"
        )

    backup_svc = services["volume-backup"]
    assert "@sha256:" in backup_svc["image"], "volume-backup must use an immutable SHA256 digest"
    assert not backup_svc.get("ports"), "volume-backup must bind zero host ports"
    env = backup_svc["environment"]
    assert env["AWS_ENDPOINT"] == "minio:9000"
    assert env["AWS_ENDPOINT_PROTO"] == "http"
    assert env["AWS_S3_BUCKET_LOOKUP"] == "path"
    assert "lakehouse-backups" in env["AWS_S3_BUCKET_NAME"]
    assert "GPG_PASSPHRASE" in env
    assert all(str(v).endswith(":ro") for v in backup_svc["volumes"])

    # 2. Restore drill script passes bash syntax check & emits structured dry-run RPO/RTO report
    drill_script = REPO_ROOT / "scripts/restore_drill.sh"
    assert subprocess.run(["bash", "-n", str(drill_script)], check=False).returncode == 0
    report_out = tmp_path / "restore_drill_report.json"
    proc = subprocess.run(
        ["bash", str(drill_script), "--dry-run", "--report", str(report_out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(report_out.read_text(encoding="utf-8"))
    assert report["dry_run"] is True
    assert report["bucket"] == "lakehouse-backups"
    assert report["passed"] is True

    # 3. v0.1 -> v0.2 volume & DuckDB migration script passes bash syntax & dry-run check
    mig_script = REPO_ROOT / "scripts/migrate_v0.1_to_v0.2.sh"
    assert subprocess.run(["bash", "-n", str(mig_script)], check=False).returncode == 0
    mig_report_out = tmp_path / "v02_migration_report.json"
    mig_proc = subprocess.run(
        ["bash", str(mig_script), "--dry-run", "--report", str(mig_report_out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert mig_proc.returncode == 0, mig_proc.stderr
    mig_report = json.loads(mig_report_out.read_text(encoding="utf-8"))
    assert mig_report["dry_run"] is True
    assert mig_report["passed"] is True
    mapped_targets = {m["target"] for m in mig_report["volume_mappings"]}
    assert {
        "deploy_sis_postgres_data",
        "deploy_om_db_data",
        "deploy_frappe_mariadb_data",
        "deploy_superset_home",
    }.issubset(mapped_targets)


def test_start_stack_preflight_compose_resume_and_pid_tracking(tmp_path: Path, monkeypatch: object) -> None:
    import runpy
    from types import SimpleNamespace

    import pytest

    mod = runpy.run_path(str(REPO_ROOT / "scripts/start_stack.py"))

    # 1. Fails fast when stack is not initialized yet
    monkeypatch.setattr(  # type: ignore[attr-defined]
        mod["subprocess"],
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout=""),
    )
    with pytest.raises(RuntimeError, match="Missing .env"):
        mod["check_initialized"]("full", repo_root=tmp_path)

    (tmp_path / ".env").write_text("SIS_POSTGRES_PORT=5432\n", encoding="utf-8")
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "university_lakehouse.duckdb").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="BI DuckDB snapshot"):
        mod["check_initialized"]("full", repo_root=tmp_path)
    mod["check_initialized"]("core", repo_root=tmp_path)

    # 2. Uses `start` when containers exist vs. `up -d` when containers were removed (`make down`)
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(cmd)
        if "ps" in cmd:
            return SimpleNamespace(returncode=0, stdout="sis-postgres\nsis-pgbouncer\nminio\nwhodb\ntabularis\ntabularis-tls\n")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(mod["subprocess"], "run", fake_run)  # type: ignore[attr-defined]
    mod["start_compose_phase"]("phase1", repo_root=REPO_ROOT)
    assert any("start" in c and "sis-postgres" in c for c in calls)

    calls.clear()
    monkeypatch.setattr(  # type: ignore[attr-defined]
        mod["subprocess"],
        "run",
        lambda cmd, **kw: (calls.append(cmd), SimpleNamespace(returncode=0, stdout=""))[1],
    )
    mod["start_compose_phase"]("phase1", repo_root=REPO_ROOT)
    assert any("up" in c and "-d" in c and "sis-postgres" in c for c in calls)

    # 3. Host launcher writes PID files and skips already-listening services
    monkeypatch.setitem(mod["start_host_services"].__globals__, "_is_http_up", lambda url: False)  # type: ignore[attr-defined]
    monkeypatch.setitem(mod["start_host_services"].__globals__, "wait_for_http", lambda *a, **kw: None)  # type: ignore[attr-defined]
    pids = iter([41001, 41002])
    monkeypatch.setattr(  # type: ignore[attr-defined]
        mod["subprocess"],
        "Popen",
        lambda *a, **kw: SimpleNamespace(pid=next(pids)),
    )
    mod["start_host_services"]({}, repo_root=tmp_path)
    assert (tmp_path / "logs" / "dagster.pid").read_text(encoding="utf-8").strip() == "41001"
    assert (tmp_path / "logs" / "eduai.pid").read_text(encoding="utf-8").strip() == "41002"


def test_openmetadata_compose_persists_opensearch_and_reindexes(monkeypatch: object) -> None:
    import runpy

    import yaml

    for compose_rel in (
        "03-data-governance/openmetadata/docker-compose.yml",
        "deploy/docker-compose.prod.yml",
    ):
        doc = yaml.safe_load((REPO_ROOT / compose_rel).read_text(encoding="utf-8"))
        vols = doc["services"]["openmetadata-elasticsearch"].get("volumes", [])
        assert any("/usr/share/opensearch/data" in str(v) for v in vols), (
            f"{compose_rel} must persist /usr/share/opensearch/data"
        )
        assert "om_search_data" in doc.get("volumes", {})

    mod = runpy.run_path(str(REPO_ROOT / "scripts/start_stack.py"))
    search_hits = iter([0, 71])
    triggered: list[str] = []

    class FakeResp:
        def __init__(self, payload: dict[str, object], ok: bool = True) -> None:
            self._payload = payload
            self.ok = ok

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return self._payload

    class FakeSession:
        def post(self, url: str, **kwargs: object) -> FakeResp:
            if "login" in url:
                return FakeResp({"accessToken": "tok"})
            triggered.append(url)
            return FakeResp({"status": "triggered"})

        def get(self, url: str, **kwargs: object) -> FakeResp:
            if "tables" in url:
                return FakeResp({"paging": {"total": 71}})
            return FakeResp({"hits": {"total": {"value": next(search_hits)}}})

    monkeypatch.setattr(mod["requests"], "Session", FakeSession)  # type: ignore[attr-defined]
    monkeypatch.setattr(mod["time"], "sleep", lambda _s: None)  # type: ignore[attr-defined]
    assert mod["ensure_openmetadata_search_index"]({}) is True
    assert any("SearchIndexingApplication" in u for u in triggered)


def test_superset_compose_persists_home_and_bootstraps_when_missing(monkeypatch: object) -> None:
    import runpy
    from types import SimpleNamespace

    import yaml

    for compose_rel in (
        "04-bi-and-analytics/superset/docker-compose.superset.yml",
        "deploy/docker-compose.prod.yml",
    ):
        doc = yaml.safe_load((REPO_ROOT / compose_rel).read_text(encoding="utf-8"))
        vols = doc["services"]["superset"].get("volumes", [])
        assert any("/app/superset_home" in str(v) for v in vols), (
            f"{compose_rel} must persist /app/superset_home"
        )
        assert "superset_home" in doc.get("volumes", {})

    mod = runpy.run_path(str(REPO_ROOT / "scripts/start_stack.py"))

    # Skips bootstrap when login succeeds and duckdb_engine is installed
    monkeypatch.setattr(  # type: ignore[attr-defined]
        mod["requests"],
        "post",
        lambda *a, **kw: SimpleNamespace(ok=True, json=lambda: {"access_token": "jwt"}),
    )
    monkeypatch.setattr(  # type: ignore[attr-defined]
        mod["subprocess"],
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0),
    )
    assert mod["ensure_superset_bootstrapped"]({}) is False

    # Bootstraps when login fails
    cmds: list[list[str]] = []
    monkeypatch.setattr(  # type: ignore[attr-defined]
        mod["requests"],
        "post",
        lambda *a, **kw: SimpleNamespace(ok=False, json=dict),
    )

    def fake_run(cmd: list[str], **kw: object) -> SimpleNamespace:
        cmds.append(cmd)
        if "duckdb_engine" in " ".join(cmd):
            return SimpleNamespace(returncode=1)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(mod["subprocess"], "run", fake_run)  # type: ignore[attr-defined]
    assert mod["ensure_superset_bootstrapped"]({}, repo_root=REPO_ROOT) is True
    assert any("bootstrap_superset.py" in " ".join(c) for c in cmds)


def test_eduai_resolves_installed_gemma_model_fallback(monkeypatch: object) -> None:
    import runpy
    from types import SimpleNamespace

    mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/ai_assistant/eduai_engine.py"))
    monkeypatch.setattr(  # type: ignore[attr-defined]
        mod["requests"],
        "get",
        lambda *a, **kw: SimpleNamespace(
            ok=True,
            json=lambda: {
                "models": [
                    {"name": "embeddinggemma-2:740m-mxfp8"},
                    {"name": "gemma4:e4b"},
                    {"name": "gemma4:26b-a4b-it-q8_0"},
                ]
            },
        ),
    )
    assert mod["resolve_ollama_model"]("gemma4:26b") == "gemma4:26b-a4b-it-q8_0"
    assert mod["resolve_ollama_model"]("gemma4:e4b") == "gemma4:e4b"


def test_eduai_escalate_routes_to_frappe_and_superset(monkeypatch: object) -> None:
    import io
    import sys

    sys.path.insert(0, str(REPO_ROOT / "04-bi-and-analytics/ai_assistant"))
    import web_app  # type: ignore[import-not-found]

    posted: list[dict[str, object]] = []

    class FakeResp:
        def __init__(self, payload: dict[str, object]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return self._payload

    class FakeSession:
        def post(self, url: str, **kwargs: object) -> FakeResp:
            if "HD Ticket" in url:
                posted.append({"url": url, "json": kwargs.get("json")})
                return FakeResp({"data": {"name": "0099"}})
            return FakeResp({"ok": True})

    monkeypatch.setattr(web_app.requests, "Session", FakeSession)  # type: ignore[attr-defined]
    monkeypatch.setattr(  # type: ignore[attr-defined]
        web_app,
        "_create_superset_sandbox_query",
        lambda role, question, sql: "http://127.0.0.1:8088/sqllab/?savedQueryId=42",
    )

    body = json.dumps(
        {
            "question": "Check Fall 2025 census headcount",
            "sql": "SELECT * FROM main_semantic.sem_enrollment_kpis WHERE snapshot_type = 'census'",
        }
    ).encode("utf-8")

    captured: dict[str, object] = {}

    class DummyHandler(web_app.AssistantHandler):
        def __init__(self) -> None:
            self.path = "/api/escalate"
            self.headers = {"Content-Length": str(len(body)), "X-Eduoss-Role": "ir_analyst_user"}
            self.rfile = io.BytesIO(body)

        def _send_bytes(self, res_body: bytes, content_type: str, status: int = 200) -> None:
            captured["status"] = status
            captured["body"] = json.loads(res_body.decode("utf-8"))

    DummyHandler().do_POST()
    assert captured["status"] == 200
    assert captured["body"]["ticket_id"] == "0099"
    assert captured["body"]["ticket_url"] == f"{web_app.FRAPPE_URL}/helpdesk/tickets/0099"
    assert captured["body"]["superset_url"] == "http://127.0.0.1:8088/sqllab/?savedQueryId=42"
    assert captured["body"]["steward"] == "University_Registrar"
    assert posted and posted[0]["json"]["agent_group"] == "ir-steward-registrar"  # type: ignore[index]
    assert posted[0]["json"]["raised_by"] == "ir_analyst@eduoss.local"  # type: ignore[index]

    # /api/escalate must reject adversarial or unauthorized SQL via sqlglot AST validation
    bad_body = json.dumps(
        {
            "question": "Bypass attempt",
            "sql": "WITH sneak AS (SELECT * FROM main_gold.mart_net_tuition_aid) SELECT * FROM sneak",
        }
    ).encode("utf-8")

    class BadHandler(web_app.AssistantHandler):
        def __init__(self) -> None:
            self.path = "/api/escalate"
            self.headers = {"Content-Length": str(len(bad_body)), "X-Eduoss-Role": "dean_eng_user"}
            self.rfile = io.BytesIO(bad_body)

        def _send_bytes(self, res_body: bytes, content_type: str, status: int = 200) -> None:
            captured["bad_status"] = status
            captured["bad_body"] = json.loads(res_body.decode("utf-8"))

    BadHandler().do_POST()
    assert captured["bad_status"] == 400
    assert "not authorized" in str(captured["bad_body"]["error"])


def test_bi_duckdb_snapshot_excludes_restricted_models(tmp_path: Path) -> None:
    import runpy

    import duckdb

    mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/bootstrap_superset.py"))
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


def test_bootstrap_scripts_skip_demo_data_in_production(tmp_path: Path, monkeypatch: object) -> None:
    import runpy
    from types import SimpleNamespace

    monkeypatch.setenv("EDUOSS_ENV", "production")  # type: ignore[attr-defined]

    # 1. Superset bootstrap keeps EduOSS_* roles & RLS rules but skips hardcoded demo users
    sup_mod = runpy.run_path(str(REPO_ROOT / "04-bi-and-analytics/superset/bootstrap_superset.py"))
    sup_posts: list[str] = []

    class FakeSupClient:
        base_url = "http://superset.local"

        class session:
            @staticmethod
            def get(url: str, **kwargs: object) -> SimpleNamespace:
                if "security/roles/?" in url:
                    return SimpleNamespace(
                        ok=True,
                        json=lambda: {"result": [{"id": 1, "name": "Alpha"}, {"id": 2, "name": "Gamma"}]},
                    )
                if "permissions" in url:
                    return SimpleNamespace(ok=True, json=lambda: {"result": [], "count": 0})
                if "rowlevelsecurity" in url:
                    return SimpleNamespace(ok=True, json=lambda: {"result": []})
                return SimpleNamespace(ok=True, json=lambda: {"result": []})

            @staticmethod
            def post(url: str, **kwargs: object) -> SimpleNamespace:
                sup_posts.append(url)
                return SimpleNamespace(ok=True, json=lambda: {"id": 10}, raise_for_status=lambda: None)

            @staticmethod
            def put(url: str, **kwargs: object) -> SimpleNamespace:
                return SimpleNamespace(ok=True, json=lambda: {"id": 10}, raise_for_status=lambda: None)

    summary = sup_mod["ensure_rls_personas"](
        FakeSupClient(),
        {
            "sem_enrollment_kpis": 1,
            "mart_ipeds_retention": 2,
            "mart_course_bottlenecks": 3,
        },
        dash_id=5,
    )
    assert summary["roles"] == 3
    assert summary["rls_rules"] == 4
    assert summary["users"] == 0
    assert not any("security/users" in u for u in sup_posts)

    # 2. OpenMetadata load_persona_users skips demo users in production
    om_mod = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/load_openmetadata_governance.py"))
    assert om_mod["load_persona_users"]({}, {"IR_Director": {"id": "1"}}) == {}

    # 3. Frappe Helpdesk bootstrap skips demo users & synthetic tickets but keeps teams/SLA/KB/Kanban
    fr_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py"))
    calls: list[str] = []

    class FakeFrappeClient:
        def __init__(self, *args: object) -> None:
            pass

        def ensure_system_settings_and_light_theme(self) -> None:
            calls.append("system_settings")

        def ensure_persona_users(self) -> list[str]:
            calls.append("ensure_persona_users")
            return ["bad"]

        def ensure_team(self, name: str, members: list[str] | None = None) -> None:
            calls.append(f"team:{name}:{','.join(members or [])}")

        def configure_sla_and_types(self) -> None:
            calls.append("sla_and_types")

        def ensure_article_category(self, name: str) -> str:
            return name

        def ensure_article(self, title: str, md: str, cat: str) -> str:
            calls.append(f"article:{title}")
            return "1"

        def ensure_ticket(self, *args: object, **kwargs: object) -> str:
            calls.append("ensure_ticket")
            return "T-1"

        def ensure_saved_reply(self, title: str, msg: str) -> None:
            calls.append(f"reply:{title}")

        def ensure_kanban_board(self) -> None:
            calls.append("kanban")

        def ensure_pm_dashboard(self) -> None:
            calls.append("pm_dash")

        def cleanup_upstream_defaults(self) -> None:
            calls.append("cleanup")

    fr_mod["FrappeClient"] = FakeFrappeClient  # type: ignore[assignment]
    # Run with monkeypatched main globals
    fr_globals = fr_mod["main"].__globals__
    fr_globals["FrappeClient"] = FakeFrappeClient
    fr_globals["main"]()
    assert "ensure_persona_users" not in calls
    assert "ensure_ticket" not in calls
    assert "sla_and_types" in calls
    assert "kanban" in calls
    assert "team:ir-core-analytics:Administrator" in calls


def test_eduai_fifo_queue_backpressure_role_isolation_and_ttl(tmp_path: Path, monkeypatch: object) -> None:
    import sys
    import threading
    import time
    from http.server import ThreadingHTTPServer

    import requests

    sys.path.insert(0, str(REPO_ROOT / "04-bi-and-analytics/ai_assistant"))
    import web_app  # type: ignore[import-not-found]

    monkeypatch.setattr(web_app, "LEDGER_PATH", tmp_path / "ledger.jsonl")  # type: ignore[attr-defined]
    monkeypatch.setattr(web_app, "AUDIT_PATH", tmp_path / "audit.jsonl")  # type: ignore[attr-defined]

    release_first = threading.Event()
    active = 0
    max_active = 0
    execution_order: list[str] = []
    state_lock = threading.Lock()

    def slow_runner(question: str, role: str) -> dict[str, object]:
        nonlocal active, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
            execution_order.append(question)
        if question == "Q1":
            release_first.wait(timeout=5.0)
        else:
            time.sleep(0.05)
        with state_lock:
            active -= 1
        return {
            "question": question,
            "role": role,
            "model": "mock-gemma",
            "sql": "SELECT 1 AS ok",
            "preview": [{"ok": 1}],
            "row_count": 1,
        }

    test_q = web_app.EduAIJobQueue(max_queue=2, max_workers=1, ttl_seconds=1, runner=slow_runner)
    monkeypatch.setattr(web_app, "_JOB_QUEUE", test_q)  # type: ignore[attr-defined]

    server = ThreadingHTTPServer(("127.0.0.1", 0), web_app.AssistantHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{server.server_port}"

    try:
        # 1. Pre-flight sensitivity guardrail blocks PII synchronously before queueing
        blk = requests.post(
            f"{base}/api/ask",
            headers={"X-Eduoss-Role": "provost_user"},
            json={"question": "Show sis_person_identity ssn"},
            timeout=5,
        )
        assert blk.status_code == 400

        # 2. Enqueue Q1 (picked up by worker and held), then Q2 and Q3 (fill bounded queue max=2)
        r1 = requests.post(
            f"{base}/api/ask",
            headers={"X-Eduoss-Role": "provost_user"},
            json={"question": "Q1"},
            timeout=5,
        )
        assert r1.status_code == 202
        j1 = r1.json()["job_id"]
        time.sleep(0.08)

        r2 = requests.post(
            f"{base}/api/ask",
            headers={"X-Eduoss-Role": "provost_user"},
            json={"question": "Q2"},
            timeout=5,
        )
        r3 = requests.post(
            f"{base}/api/ask",
            headers={"X-Eduoss-Role": "dean_eng_user"},
            json={"question": "Q3"},
            timeout=5,
        )
        assert r2.status_code == 202
        assert r3.status_code == 202
        j2 = r2.json()["job_id"]
        j3 = r3.json()["job_id"]

        # 3. Queue capacity exceeded -> 429 Too Many Requests with Retry-After
        r4 = requests.post(
            f"{base}/api/ask",
            headers={"X-Eduoss-Role": "provost_user"},
            json={"question": "Q4 overflow"},
            timeout=5,
        )
        assert r4.status_code == 429
        assert r4.headers.get("Retry-After") == "5"

        # 4. Cross-role isolation on GET /api/jobs/{job_id}
        cross = requests.get(
            f"{base}/api/jobs/{j1}",
            headers={"X-Eduoss-Role": "dean_eng_user"},
            timeout=5,
        )
        assert cross.status_code == 403

        # Release worker and poll all 3 jobs to completion
        release_first.set()
        for jid, role_hdr in ((j1, "provost_user"), (j2, "provost_user"), (j3, "dean_eng_user")):
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                jr = requests.get(f"{base}/api/jobs/{jid}", headers={"X-Eduoss-Role": role_hdr}, timeout=5)
                assert jr.status_code == 200
                jd = jr.json()
                if jd["status"] == "completed":
                    assert jd["result"]["row_count"] == 1
                    break
                time.sleep(0.05)
            else:
                raise AssertionError(f"Job {jid} did not complete in time")

        assert execution_order == ["Q1", "Q2", "Q3"]
        assert max_active == 1

        # 5. TTL eviction removes completed jobs after ttl_seconds
        time.sleep(1.15)
        expired = requests.get(
            f"{base}/api/jobs/{j1}",
            headers={"X-Eduoss-Role": "provost_user"},
            timeout=5,
        )
        assert expired.status_code == 404
    finally:
        release_first.set()
        test_q.shutdown(timeout=5.0)
        server.shutdown()
        server.server_close()


def test_vscode_sql_hardening_and_code_server_ide_profile(tmp_path: Path) -> None:
    import runpy

    import yaml

    # 1. Local .vscode/settings.json stays clean (no plaintext passwords or legacy SQL client creds)
    vscode_text = (REPO_ROOT / ".vscode/settings.json").read_text(encoding="utf-8")
    assert "test_analyst_pw" not in vscode_text
    assert "test_eng_pw" not in vscode_text
    vscode_cfg = json.loads(vscode_text)
    assert "sqltools.connections" not in vscode_cfg
    assert "duckdb.databases" not in vscode_cfg

    # 2. code-server builds from pinned digest via deploy/code-server.Dockerfile for dbt/SQLFluff/Ruff/Python
    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    ide_svc = compose["services"]["code-server"]
    assert ide_svc["profiles"] == ["ide"]
    assert ide_svc["build"]["dockerfile"] == "deploy/code-server.Dockerfile"
    assert not ide_svc.get("ports")
    vols = [str(v) for v in ide_svc["volumes"]]
    assert any("university_lakehouse_bi.duckdb:/app/data/university_lakehouse_bi.duckdb:ro" in v for v in vols)
    assert not any("university_lakehouse.duckdb" in v for v in vols)

    ide_dockerfile = (REPO_ROOT / "deploy/code-server.Dockerfile").read_text(encoding="utf-8")
    assert "codercom/code-server@sha256:" in ide_dockerfile
    assert "sqlfluff.vscode-sqlfluff" in ide_dockerfile
    assert "chuckjonas.duckdb" not in ide_dockerfile

    ide_settings = json.loads((REPO_ROOT / "deploy/code-server/settings.json").read_text(encoding="utf-8"))
    assert ide_settings["sqlfluff.linter.run"] == "onSave"

    # 3. Workbench onboarding helper reads .vscode/extensions.json and seeds ~/.pgpass (0600) idempotently
    wb_mod = runpy.run_path(str(REPO_ROOT / "scripts/setup_vscode_workbench.py"))
    recs = wb_mod["load_recommended_extensions"]()
    assert "bastienboutonnet.vscode-dbt" in recs
    assert "chuckjonas.duckdb" not in recs
    pgpass_file = tmp_path / ".pgpass"
    res1 = wb_mod["ensure_pgpass_entries"](pgpass_file)
    assert res1["added_users"] == ["ir_analyst_user", "dean_eng_user"]
    assert (pgpass_file.stat().st_mode & 0o777) == 0o600
    res2 = wb_mod["ensure_pgpass_entries"](pgpass_file)
    assert res2["added_users"] == []
    summary = wb_mod["setup_workbench"](dry_run=True, soft=True, skip_extensions=True, skip_pgpass=True)
    assert summary["installed_extensions"] == []


def test_whodb_web_sql_portal_security_and_caddy_route() -> None:
    import yaml

    prod_compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    whodb_prod = prod_compose["services"]["whodb"]
    assert "@sha256:" in whodb_prod["image"]
    assert not whodb_prod.get("ports")
    assert whodb_prod["environment"]["WHODB_BASE_PATH"] == "/sql"
    assert whodb_prod["environment"]["WHODB_SECURE"] == "true"
    assert "WHODB_POSTGRES" not in whodb_prod["environment"], (
        "Production WhoDB must not embed shared PostgreSQL passwords"
    )
    vols = [str(v) for v in whodb_prod["volumes"]]
    assert any("university_lakehouse_bi.duckdb:/ro-data/university_lakehouse_bi.duckdb:ro" in v for v in vols)
    assert not any("university_lakehouse.duckdb" in v for v in vols)

    dev_compose = yaml.safe_load((REPO_ROOT / "01-oltp-olap-and-dba/docker-compose.yml").read_text(encoding="utf-8"))
    whodb_dev = dev_compose["services"]["whodb"]
    assert whodb_dev["ports"] == ["8085:8080"]
    assert "ir_analyst_user" in whodb_dev["environment"]["WHODB_POSTGRES"]
    assert "sis_admin" not in whodb_dev["environment"]["WHODB_POSTGRES"]

    # Tabularis Web DBM Studio (Apache-2.0) sits under --profile dba in prod & :8978 (TLS) in dev
    tab_prod = prod_compose["services"]["tabularis"]
    assert tab_prod["profiles"] == ["dba"]
    assert tab_prod["build"]["dockerfile"] == "deploy/tabularis.Dockerfile"
    assert not tab_prod.get("ports")
    assert tab_prod["environment"]["TABULARIS_AUTH"] == "proxy"
    assert tab_prod["environment"]["TABULARIS_ALLOW_HIGH_RISK"] == "true"
    assert "--base-path" in tab_prod["command"] and "/dba/" in tab_prod["command"]
    assert "managed-only" not in tab_prod["command"]
    tab_vols = [str(v) for v in tab_prod["volumes"]]
    assert any("university_lakehouse_bi.duckdb:/ro-data/university_lakehouse_bi.duckdb:ro" in v for v in tab_vols)
    assert not any("university_lakehouse.duckdb" in v for v in tab_vols)

    tab_dockerfile = (REPO_ROOT / "deploy/tabularis.Dockerfile").read_text(encoding="utf-8")
    assert "ghcr.io/tabularisdb/tabularis@sha256:" in tab_dockerfile
    assert "tabularis-postgresql-plugin" in tab_dockerfile
    assert "tabularis-duckdb-plugin" in tab_dockerfile

    tab_sync = (REPO_ROOT / "deploy/tabularis-sync-duckdb.sh").read_text(encoding="utf-8")
    assert "/ro-data/*.duckdb" in tab_sync
    assert "main_gold" not in tab_sync
    assert "main_semantic" not in tab_sync

    tab_dev_tls = dev_compose["services"]["tabularis-tls"]
    assert tab_dev_tls["ports"] == ["8978:8978"]

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "handle /sql*" in caddy
    assert "reverse_proxy whodb:8080" in caddy
    assert "handle_path /dba/*" in caddy
    assert "reverse_proxy tabularis:8080" in caddy
    assert "X-Tabularis-Proxy-Secret" in caddy


def test_demo_auth_dex_profile_config_roles_and_production_guard() -> None:
    import runpy
    import sys

    import pytest
    import yaml
    from pydantic import ValidationError

    # 1. Compose config: dex sits behind --profile demo-auth with immutable digest and zero host ports
    compose = yaml.safe_load((REPO_ROOT / "deploy/docker-compose.prod.yml").read_text(encoding="utf-8"))
    dex_svc = compose["services"]["dex"]
    assert dex_svc["profiles"] == ["demo-auth"]
    assert "@sha256:" in dex_svc["image"]
    assert not dex_svc.get("ports")
    assert "dex_data" in compose.get("volumes", {})

    caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "handle /dex/*" in caddy
    assert "reverse_proxy dex:5556" in caddy

    # 2. Dex template defines expected OIDC clients and 5 demo personas with bcrypt hashes
    dex_tmpl = yaml.safe_load((REPO_ROOT / "deploy/dex/config.yaml.tmpl").read_text(encoding="utf-8"))
    assert dex_tmpl["enablePasswordDB"] is True
    client_ids = {c["id"] for c in dex_tmpl["staticClients"]}
    assert "__OIDC_CLIENT_ID__" in client_ids and "eduoss-superset" in client_ids
    passwords_by_user = {u["username"]: u for u in dex_tmpl["staticPasswords"]}
    assert set(passwords_by_user) == {"provost_user", "dean_eng_user", "dean_arts_user", "ir_analyst", "admin"}
    for uname, rec in passwords_by_user.items():
        assert str(rec["hash"]).startswith("$2b$"), f"{uname} password must use bcrypt hash"
        assert str(rec["email"]).endswith("@eduoss.local")

    # 3. validate_env.py rejects demo-auth / Dex issuer in production, allows in demo/dev
    val_mod = runpy.run_path(str(REPO_ROOT / "scripts/validate_env.py"))
    validate_fn = val_mod["validate_environment"]
    base_prod = {
        "EDUOSS_ENV": "production",
        "SIS_POSTGRES_PASSWORD": "Prod_Pg_Strong_Pass_2026!",
        "MINIO_ROOT_PASSWORD": "Prod_Minio_Strong_2026!",
        "SUPERSET_SECRET_KEY": "Prod_Superset_Key_2026!",
        "SUPERSET_PASSWORD": "Prod_Superset_Adm_2026!",
        "FRAPPE_PASSWORD": "Prod_Frappe_Adm_2026!",
        "OM_DB_PASSWORD": "Prod_OM_Mysql_Pw_2026!",
        "OIDC_ISSUER_URL": "https://sso.university.edu/realms/eduoss",
        "OIDC_CLIENT_ID": "eduoss-portal",
        "OIDC_CLIENT_SECRET": "Prod_Oidc_Secret_2026!",
        "OAUTH2_PROXY_COOKIE_SECRET": "UHJvZF9Db29raWVfU2VjcmV0XzMyX0J5dGVzIQ==",
    }
    assert validate_fn(base_prod).eduoss_env == "production"

    with pytest.raises(ValidationError, match="demo-auth"):
        validate_fn({**base_prod, "COMPOSE_PROFILES": "dba,demo-auth"})

    with pytest.raises(ValidationError, match="demo-auth"):
        validate_fn({**base_prod, "EDUOSS_DEMO_AUTH": "true"})

    with pytest.raises(ValidationError, match="Dex"):
        validate_fn({**base_prod, "OIDC_ISSUER_URL": "https://demo.campus.edu/dex"})

    demo_cfg = validate_fn({"EDUOSS_ENV": "demo", "COMPOSE_PROFILES": "demo-auth", "OIDC_ISSUER_URL": "https://localhost/dex"})
    assert demo_cfg.eduoss_env == "demo" and demo_cfg.demo_auth_enabled is True

    # 4. EduAI resolves Dex email / preferred_username assertions while giving OIDC groups precedence
    sys.path.insert(0, str(REPO_ROOT / "04-bi-and-analytics/ai_assistant"))
    import web_app  # type: ignore[import-not-found]

    class FakeReq(web_app.AssistantHandler):
        def __init__(self, headers: dict[str, str]) -> None:
            self.headers = headers  # type: ignore[assignment]

    assert FakeReq({"X-Auth-Request-Email": "dean_eng_user@eduoss.local"})._resolve_role() == "dean_eng_user"
    assert FakeReq({"X-Auth-Request-Preferred-Username": "ir_analyst"})._resolve_role() == "ir_analyst_user"
    assert FakeReq({"X-Auth-Request-Email": "dean_arts_user@eduoss.local"})._resolve_role() == "dean_arts_user"
    assert (
        FakeReq(
            {
                "X-Auth-Request-Groups": "eduoss-provost",
                "X-Auth-Request-Email": "dean_eng_user@eduoss.local",
            }
        )._resolve_role()
        == "provost_user"
    )


def test_landing_portal_and_subdomain_caddyfile(monkeypatch: object) -> None:
    import re
    import sys
    from urllib.parse import urlparse

    sys.path.insert(0, str(REPO_ROOT / "04-bi-and-analytics/ai_assistant"))
    import web_app  # type: ignore[import-not-found]

    # 1. Subpath Portal renders all 9 consoles and exposes Demo Persona cards only in demo/dev
    monkeypatch.setenv("EDUOSS_ENV", "demo")  # type: ignore[attr-defined]
    demo_html = web_app.render_portal_html(role="dean_eng_user", eduoss_env="demo")
    demo_hrefs = set(re.findall(r'href="([^"]+)"', demo_html))
    for path_href in (
        "/eduai/",
        "/superset/",
        "/helpdesk/",
        "/governance/",
        "/cookbook/",
        "/dagster/",
        "/sql/",
        "/dba/",
        "/ide/",
    ):
        assert path_href in demo_hrefs
    assert "Demo OIDC Personas" in demo_html
    assert "dean_eng_user@eduoss.local" in demo_html

    prod_html = web_app.render_portal_html(role="provost_user", eduoss_env="production")
    assert "Demo OIDC Personas" not in prod_html
    assert "eduoss_demo_2026" not in prod_html

    # 2. Subdomain Portal renders https://<svc>.<domain>/ links
    sub_html = web_app.render_portal_html(
        role="ir_analyst_user",
        eduoss_env="production",
        domain="analytics.stateu.edu",
        subdomain_mode=True,
    )
    sub_hrefs = set(re.findall(r'href="([^"]+)"', sub_html))
    for sub in ("eduai", "superset", "helpdesk", "governance", "cookbook", "dagster", "sql", "dba", "ide"):
        expected_url = f"https://{sub}.analytics.stateu.edu/"
        assert expected_url in sub_hrefs
        parsed = urlparse(expected_url)
        assert parsed.scheme == "https" and parsed.hostname == f"{sub}.analytics.stateu.edu"

    # Rejects malformed domain injection in X-Eduoss-Domain (falls back to localhost relative paths)
    bad_html = web_app.render_portal_html(
        role="provost_user",
        eduoss_env="production",
        domain="evil.example/path?x=1",
        subdomain_mode=True,
    )
    bad_hrefs = set(re.findall(r'href="([^"]+)"', bad_html))
    assert all(urlparse(h).scheme == "" and urlparse(h).hostname is None for h in bad_hrefs)

    # 3. EduAI frontend uses relative api/ URLs so subpath /eduai/ works identically to /
    assert 'fetch("/api/' not in web_app.HTML_PAGE
    assert 'fetch("api/history")' in web_app.HTML_PAGE
    assert 'fetch("api/ask"' in web_app.HTML_PAGE
    assert 'fetch("api/escalate"' in web_app.HTML_PAGE

    # 4. GET /portal via HTTP handler returns portal HTML with exact href set
    captured: dict[str, object] = {}

    class PortalReq(web_app.AssistantHandler):
        def __init__(self) -> None:
            self.path = "/portal?from=root"
            self.headers = {
                "X-Auth-Request-Email": "dean_eng_user@eduoss.local",
                "X-Eduoss-Portal-Mode": "subdomains",
                "X-Eduoss-Domain": "demo.eduoss.org",
            }  # type: ignore[assignment]

        def _send_bytes(self, res_body: bytes, content_type: str, status: int = 200) -> None:
            captured["status"] = status
            captured["body"] = res_body.decode("utf-8")

    PortalReq().do_GET()
    assert captured["status"] == 200
    portal_hrefs = set(re.findall(r'href="([^"]+)"', str(captured["body"])))
    assert "https://superset.demo.eduoss.org/" in portal_hrefs
    assert "dean_eng_user" in str(captured["body"])

    # 5. Subdomain Caddyfile enforces edge header stripping and forward_auth on every vhost
    sub_caddy = (REPO_ROOT / "deploy/Caddyfile.subdomains").read_text(encoding="utf-8")
    assert "import eduoss_edge_strip" in sub_caddy
    assert "import eduoss_forward_auth" in sub_caddy
    for host_prefix in ("eduai.", "superset.", "helpdesk.", "governance.", "cookbook.", "dagster.", "sql.", "dba.", "ide.", "auth."):
        assert host_prefix in sub_caddy

    main_caddy = (REPO_ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "rewrite * /portal" in main_caddy
    assert "redir /eduai/ 308" in main_caddy
