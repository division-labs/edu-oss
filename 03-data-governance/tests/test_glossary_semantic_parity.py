"""Glossary-to-Semantic-Layer, Dual-Axis Classification & Ownership CI Parity Gate."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
GLOSSARY_PATH = REPO_ROOT / "03-data-governance/glossary/higher_ed_business_glossary.yaml"
FERPA_PATH = REPO_ROOT / "03-data-governance/glossary/ferpa_classification_tags.yaml"
GOLD_AND_SEMANTIC_SCHEMAS = (
    REPO_ROOT / "02-elt-and-orchestration/university_analytics/models/marts/ir/schema.yml",
    REPO_ROOT / "02-elt-and-orchestration/university_analytics/models/marts/federal/schema.yml",
    REPO_ROOT / "02-elt-and-orchestration/university_analytics/models/marts/cds/schema.yml",
    REPO_ROOT / "02-elt-and-orchestration/university_analytics/models/semantic/schema.yml",
)
CANONICAL_STEWARD_TEAMS = {
    "University_Registrar",
    "Financial_Aid_Director",
    "IR_Director",
    "Provost_Academic_Affairs",
    "CFO_Budget",
    "CISO_Security",
}


def test_glossary_and_ferpa_tags_are_valid() -> None:
    glossary = yaml.safe_load(GLOSSARY_PATH.read_text(encoding="utf-8"))
    ferpa = yaml.safe_load(FERPA_PATH.read_text(encoding="utf-8"))

    terms = glossary["glossary"]["terms"]
    assert len(terms) >= 12, "Business glossary must define at least 12 governed terms."

    valid_tiers = {t["tag"] for t in ferpa["taxonomy"]["tiers"]}
    assert valid_tiers == {
        "T1_Non_FERPA",
        "T2_Deidentified_Suppressed",
        "T3_Directory_Info",
        "T4_FERPA_Record",
    }
    valid_sens = {s["tag"] for s in ferpa["taxonomy"]["sensitivity_levels"]}
    assert valid_sens == {
        "L4_Restricted",
        "L3_Confidential",
        "L2_Internal",
        "L1_Public",
    }

    for term in terms:
        assert term.get("domain_owner") in CANONICAL_STEWARD_TEAMS, (
            f"{term['id']} invalid domain_owner {term.get('domain_owner')}"
        )
        assert term.get("ferpa_tier") in valid_tiers, f"{term['id']} invalid ferpa_tier"
        assert term.get("sensitivity_level") in valid_sens, f"{term['id']} invalid sensitivity_level"
        assert term.get("snapshot_rule") in {"census", "midterm", "eot"}


def test_gold_and_semantic_marts_have_glossary_and_dual_axis_parity() -> None:
    glossary = yaml.safe_load(GLOSSARY_PATH.read_text(encoding="utf-8"))
    ferpa = yaml.safe_load(FERPA_PATH.read_text(encoding="utf-8"))

    valid_tiers = {t["tag"] for t in ferpa["taxonomy"]["tiers"]}
    valid_sens = {s["tag"] for s in ferpa["taxonomy"]["sensitivity_levels"]}
    glossary_models = {
        m for term in glossary["glossary"]["terms"] for m in term.get("dbt_models", [])
    }

    for schema_path in GOLD_AND_SEMANTIC_SCHEMAS:
        schema_doc = yaml.safe_load(schema_path.read_text(encoding="utf-8"))
        for model in schema_doc["models"]:
            name = model["name"]
            meta = model.get("meta", {})
            assert meta.get("ferpa_tier") in valid_tiers, f"{name} missing valid meta.ferpa_tier"
            assert meta.get("sensitivity_level") in valid_sens, (
                f"{name} missing valid meta.sensitivity_level"
            )
            assert meta.get("domain_owner") in CANONICAL_STEWARD_TEAMS, (
                f"{name} invalid meta.domain_owner {meta.get('domain_owner')}"
            )
            assert name in glossary_models, f"{name} is not mapped in higher_ed_business_glossary.yaml"


def test_column_governance_catalog_covers_gold_semantic_and_blocks_l3_l4_samples() -> None:
    import json
    import runpy

    col_catalog_path = REPO_ROOT / "03-data-governance/glossary/column_governance_catalog.yaml"
    col_catalog = yaml.safe_load(col_catalog_path.read_text(encoding="utf-8"))["columns"]
    glossary = yaml.safe_load(GLOSSARY_PATH.read_text(encoding="utf-8"))
    valid_glossary_fqns = {f"{glossary['glossary']['name']}.{t['id']}" for t in glossary["glossary"]["terms"]}

    for cname, meta in col_catalog.items():
        assert str(meta.get("description", "")).strip(), f"Column '{cname}' missing description"
        for g_fqn in meta.get("glossary_terms", []) or []:
            assert g_fqn in valid_glossary_fqns, f"Column '{cname}' references unknown glossary term '{g_fqn}'"

    catalog_path = REPO_ROOT / "02-elt-and-orchestration/university_analytics/target/catalog.json"
    if catalog_path.exists():
        cat_nodes = json.loads(catalog_path.read_text(encoding="utf-8")).get("nodes", {})
        for node in cat_nodes.values():
            schema = node.get("metadata", {}).get("schema", "")
            if schema in {"main_gold", "main_semantic"}:
                for col_name in node.get("columns", {}):
                    assert col_name.lower() in col_catalog, (
                        f"Gold/Semantic column '{schema}.{node['metadata']['name']}.{col_name}' missing from column_governance_catalog.yaml"
                    )

    loader = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/load_openmetadata_governance.py"))
    assert loader["is_sample_data_allowed"]("L1_Public") is True
    assert loader["is_sample_data_allowed"]("L2_Internal") is True
    assert loader["is_sample_data_allowed"]("L3_Confidential") is False
    assert loader["is_sample_data_allowed"]("L4_Restricted") is False


def test_api_lineage_targets_cover_required_bronze_tables() -> None:
    import runpy
    from unittest.mock import patch

    loader = runpy.run_path(
        str(REPO_ROOT / "03-data-governance/scripts/load_openmetadata_governance.py")
    )

    lineage_calls = []
    endpoint_methods = {}

    def fake_om_put(headers, path, payload):
        if path == "/apiEndpoints":
            endpoint_methods[payload["name"]] = payload["requestMethod"]
            return {"id": f"endpoint-{payload['name']}"}

        if path == "/lineage":
            lineage_calls.append(payload["edge"])

        return {"id": "mock-id"}

    owners = {
        "Provost_Academic_Affairs": {},
        "University_Registrar": {},
        "IR_Director": {},
        "Financial_Aid_Director": {},
    }

    ext_fqns = {
        "canvas_enrollments": "table-canvas-enrollments",
        "canvas_submissions": "table-canvas-submissions",
        "crm_prospects_apps": "table-crm-prospects-apps",
        "nsc_student_tracker": "table-nsc-student-tracker",
    }

    with patch.dict(loader["load_api_services"].__globals__, {"om_put": fake_om_put}):
        loader["load_api_services"]({}, owners, ext_fqns)

    actual_edges = {
        (edge["fromEntity"]["id"], edge["toEntity"]["id"])
        for edge in lineage_calls
    }

    expected_edges = {
        ("endpoint-list_enrollments", "table-canvas-enrollments"),
        ("endpoint-list_enrollments", "table-canvas-submissions"),
        ("endpoint-run_applicants_query", "table-crm-prospects-apps"),
        ("endpoint-submit_cohort", "table-nsc-student-tracker"),
    }
    assert actual_edges == expected_edges
    assert endpoint_methods["list_enrollments"] == "GET"
    assert endpoint_methods["run_applicants_query"] == "GET"
    assert endpoint_methods["submit_cohort"] == "POST"


def test_openmetadata_native_dq_containers_pipelines_glossary_and_qa_table() -> None:
    import json
    import runpy
    from unittest.mock import patch

    glossary = yaml.safe_load(GLOSSARY_PATH.read_text(encoding="utf-8"))
    term_ids = {t["id"] for t in glossary["glossary"]["terms"]}
    for term in glossary["glossary"]["terms"]:
        for rt in term.get("related_terms", []) or []:
            assert rt in term_ids, f"Glossary term '{term['id']}' references unknown related_term '{rt}'"

    col_catalog = yaml.safe_load(
        (REPO_ROOT / "03-data-governance/glossary/column_governance_catalog.yaml").read_text(encoding="utf-8")
    )["columns"]
    for cname, cmeta in col_catalog.items():
        for tag in cmeta.get("tags", []) or []:
            assert str(tag).startswith(("FERPA.", "Sensitivity.")), (
                f"Column '{cname}' should use unified Dual-Axis tags only, got {tag!r}"
            )

    loader = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/load_openmetadata_governance.py"))
    assert loader["resolve_tier_tag"]("main_semantic", "L1_Public") == "Tier.Tier1"
    assert loader["resolve_tier_tag"]("main_silver", "L3_Confidential") == "Tier.Tier2"
    assert loader["resolve_tier_tag"]("raw_external", "L4_Restricted") == "Tier.Tier3"

    avail = {"columnValuesToBeNotNull", "columnValuesToBeUnique", "columnValuesToBeInSet", "tableCustomSQLQuery"}
    table_fqn = "eduoss_university_analytics.university_lakehouse.main_gold.mart_census_control_totals"
    d1, l1, p1 = loader["map_dbt_test_to_openmetadata"](
        "test.not_null",
        {"test_metadata": {"name": "not_null"}, "column_name": "term_code"},
        table_fqn,
        avail,
    )
    assert (d1, l1, p1) == ("columnValuesToBeNotNull", f"<#E::table::{table_fqn}::columns::term_code>", [])

    d2, l2, p2 = loader["map_dbt_test_to_openmetadata"](
        "test.acc",
        {"test_metadata": {"name": "accepted_values", "kwargs": {"values": ["census", "eot"]}}, "column_name": "snapshot_type"},
        table_fqn,
        avail,
    )
    assert d2 == "columnValuesToBeInSet"
    assert l2 == f"<#E::table::{table_fqn}::columns::snapshot_type>"
    assert json.loads(p2[0]["value"]) == ["census", "eot"]

    d3, _, p3 = loader["map_dbt_test_to_openmetadata"](
        "test.singular",
        {"compiled_code": "SELECT * FROM main_gold.mart_census_control_totals WHERE unduplicated_headcount < 0"},
        table_fqn,
        avail,
    )
    assert d3 == "tableCustomSQLQuery"
    assert "unduplicated_headcount < 0" in p3[0]["value"]

    # Storage containers (#49), Dagster pipelines (#50), and KPIs (#53)
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_put(_hdrs: dict[str, str], path: str, payload: dict[str, object]) -> dict[str, object]:
        calls.append((path, payload))
        return {"id": f"id-{payload.get('name', 'x')}"}

    owners = {k: {"id": k, "type": "team"} for k in CANONICAL_STEWARD_TEAMS}
    with patch.dict(loader["load_storage_containers"].__globals__, {"om_put": fake_put}):
        loader["load_storage_containers"]({}, owners, {"mart_census_control_totals": "tbl-census"})
        loader["load_dagster_pipelines"]({}, owners)
        loader["load_governance_kpis_and_alerts"]({}, owners)

    paths = [p for p, _ in calls]
    assert "/services/storageServices" in paths
    assert "/containers" in paths
    assert "/services/pipelineServices" in paths
    assert "/pipelines" in paths
    assert "/kpi" in paths

    # Downstream QA classification reference table & MAX high-water-mark check (#119)
    sync_mod = runpy.run_path(str(REPO_ROOT / "03-data-governance/scripts/sync_column_governance.py"))
    rows = sync_mod["build_column_governance_rows"]()
    assert len(rows) >= 500
    seed_csv = REPO_ROOT / "02-elt-and-orchestration/university_analytics/seeds/seed_column_governance.csv"
    assert b"\r\n" not in seed_csv.read_bytes()
    l1_summary = sync_mod["compute_analysis_max_classification"](
        rows, [("main_semantic", "sem_enrollment_kpis", "headcount_by_student_campus")]
    )
    assert l1_summary["max_sensitivity_level"] == "L1_Public"
    assert l1_summary["any_pii"] is False

    mixed_summary = sync_mod["compute_analysis_max_classification"](
        rows,
        [
            ("main_semantic", "sem_enrollment_kpis", "term_code"),
            ("main_silver_staging", "stg_sis__students", "ssn_hash"),
            ("main_gold", "fct_survey_responses", "aapor_disposition_code"),
        ],
    )
    assert mixed_summary["max_sensitivity_level"] == "L4_Restricted"
    assert mixed_summary["max_ferpa_tier"] == "T4_FERPA_Record"
    assert mixed_summary["any_pii"] is True


def test_all_dbt_and_glossary_tags_match_classification_taxonomy() -> None:
    """Every dbt model/source/snapshot/seed and glossary tag must exist in ClassificationTaxonomy."""
    from scripts.governance_manifest import load_classification_taxonomy

    tax = load_classification_taxonomy()
    valid_sens = {t.tag for t in tax.sensitivity_levels}
    valid_ferpa = {t.tag for t in tax.privacy_tiers}
    invalid: list[str] = []

    dbt_root = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
    for yml in sorted(dbt_root.rglob("*.yml")):
        if "dbt_packages" in yml.parts or "target" in yml.parts:
            continue
        data = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            continue
        for section in ("models", "sources", "snapshots", "seeds"):
            for item in data.get(section) or []:
                if not isinstance(item, dict):
                    continue
                entries = [item] + [t for t in (item.get("tables") or []) if isinstance(t, dict)]
                for entry in entries:
                    meta = entry.get("meta") or (entry.get("config") or {}).get("meta") or {}
                    if not isinstance(meta, dict):
                        continue
                    ename = str(entry.get("name", "?"))
                    s_tag = meta.get("sensitivity_level") or meta.get("sensitivity")
                    f_tag = meta.get("ferpa_tier")
                    if s_tag and s_tag not in valid_sens:
                        invalid.append(f"{yml.relative_to(REPO_ROOT)}:{ename} sensitivity={s_tag!r}")
                    if f_tag and f_tag not in valid_ferpa:
                        invalid.append(f"{yml.relative_to(REPO_ROOT)}:{ename} ferpa_tier={f_tag!r}")

    glossary = yaml.safe_load(GLOSSARY_PATH.read_text(encoding="utf-8")) or {}
    for term in glossary.get("glossary", {}).get("terms", []) or []:
        tid = str(term.get("id", "?"))
        s_tag = term.get("sensitivity_level")
        f_tag = term.get("ferpa_tier")
        if s_tag and s_tag not in valid_sens:
            invalid.append(f"glossary:{tid} sensitivity_level={s_tag!r}")
        if f_tag and f_tag not in valid_ferpa:
            invalid.append(f"glossary:{tid} ferpa_tier={f_tag!r}")

    assert invalid == [], "Unknown Sensitivity or FERPA tags would fail OpenMetadata sync:\n" + "\n".join(invalid)


def test_discover_champion_mlflow_models_degrades_cleanly_without_mlflow_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slim containers without `mlflow` installed degrade locally to [] and discover HTTP `@champion` models via REST."""
    import sys
    from typing import cast

    import requests

    if str(REPO_ROOT / "03-data-governance" / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "03-data-governance" / "scripts"))
    import om_profiler_and_dq
    from scripts.service_clients import discover_mlflow_champion_models_rest

    monkeypatch.setitem(sys.modules, "mlflow", None)
    monkeypatch.setitem(sys.modules, "mlflow.exceptions", None)
    assert (
        om_profiler_and_dq.discover_champion_mlflow_models(
            "file:///tmp/unused", mlflow_public_url="https://localhost/mlflow"
        )
        == []
    )

    class _FakeResp:
        def __init__(self, status_code: int, payload: object = None) -> None:
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self._payload = payload

        def json(self) -> object:
            return self._payload

    class _FakeSession:
        def get(self, url: str, *, params: dict[str, str] | None = None, timeout: float = 5.0) -> _FakeResp:
            if url.endswith("/health"):
                return _FakeResp(200)
            if url.endswith("/registered-models/search"):
                return _FakeResp(200, {"registered_models": [{"name": "gateway_dfw_risk_xgboost"}]})
            if url.endswith("/registered-models/alias") and params == {"name": "gateway_dfw_risk_xgboost", "alias": "champion"}:
                return _FakeResp(200, {"model_version": {"version": "2", "run_id": "r1", "source": "s3://models/v2"}})
            if url.endswith("/runs/get") and params == {"run_id": "r1"}:
                return _FakeResp(
                    200,
                    {
                        "run": {
                            "data": {
                                "metrics": [{"key": "roc_auc", "value": 0.91}, {"key": "demographic_parity_diff", "value": 0.04}],
                                "tags": [{"key": "input_tables", "value": "mart_course_dfw_analytics"}],
                                "params": [],
                            }
                        }
                    },
                )
            return _FakeResp(404)

        def close(self) -> None:
            pass

    models = discover_mlflow_champion_models_rest(
        "http://mlflow:5000/mlflow",
        mlflow_public_url="https://localhost/mlflow",
        session=cast(requests.Session, _FakeSession()),
    )
    assert len(models) == 1
    assert models[0].name == "gateway_dfw_risk_xgboost"
    assert models[0].version == "2"
    assert models[0].roc_auc == 0.91
    assert models[0].fairlearn_status == "PASS"


def test_load_openmetadata_mlmodels_only_flag_syncs_against_existing_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify load_openmetadata_governance.py --mlmodels-only syncs MLflow models without re-pushing 164 tables."""
    import sys

    if str(REPO_ROOT / "03-data-governance" / "scripts") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "03-data-governance" / "scripts"))
    import load_openmetadata_governance as lom

    called: list[str] = []

    class _TablesResp:
        ok = True

        def json(self) -> dict[str, object]:
            return {
                "data": [{"name": "mart_ipeds_retention", "id": "tbl-ret"}],
                "paging": {},
            }

    monkeypatch.setattr(lom, "om_login", lambda: {"Authorization": "Bearer fake"})
    monkeypatch.setattr(lom, "load_steward_teams", lambda _h: {"IR_Director": {"id": "team-ir", "type": "team"}})
    monkeypatch.setattr(lom._OM_SESSION, "get", lambda *_a, **_kw: _TablesResp())
    monkeypatch.setattr(
        lom,
        "load_ml_models",
        lambda _h, _o, models: called.append(",".join(sorted(models))) or "ml-id",
    )
    monkeypatch.setattr(lom, "reindex_search", lambda _h: called.append("reindex"))
    monkeypatch.setattr(lom, "harden_openmetadata_standup_admin", lambda _h: False)

    lom.main(["--mlmodels-only"])
    assert called == ["mart_ipeds_retention", "reindex"]


