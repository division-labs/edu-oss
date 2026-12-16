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
