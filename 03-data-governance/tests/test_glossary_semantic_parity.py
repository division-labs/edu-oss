"""Glossary-to-Semantic-Layer, Dual-Axis Classification & Ownership CI Parity Gate."""

from __future__ import annotations

from pathlib import Path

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
    glossary = yaml.safe_load(GLOSSARY_PATH.read_text())
    ferpa = yaml.safe_load(FERPA_PATH.read_text())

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
    glossary = yaml.safe_load(GLOSSARY_PATH.read_text())
    ferpa = yaml.safe_load(FERPA_PATH.read_text())

    valid_tiers = {t["tag"] for t in ferpa["taxonomy"]["tiers"]}
    valid_sens = {s["tag"] for s in ferpa["taxonomy"]["sensitivity_levels"]}
    glossary_models = {
        m for term in glossary["glossary"]["terms"] for m in term.get("dbt_models", [])
    }

    for schema_path in GOLD_AND_SEMANTIC_SCHEMAS:
        schema_doc = yaml.safe_load(schema_path.read_text())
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
