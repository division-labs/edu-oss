"""Single canonical governance contract loader across dbt, OpenMetadata, Superset, EduAI, Cookbook, and ML (#290).

Centralizes parsing of:
  - dbt `models/**/schema.yml` contracts and compiled `target/manifest.json`
  - `03-data-governance/glossary/higher_ed_business_glossary.yaml`
  - `03-data-governance/glossary/column_governance_catalog.yaml`

Respects `EDUOSS_BLUEPRINT_DIR` overrides via `scripts.runtime_env.resolve_blueprint_path`
and stays lightweight (stdlib + PyYAML only; zero DB or HTTP runtime dependencies).
"""

from __future__ import annotations

import json
import os
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

from eduoss.core.env import resolve_blueprint_path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DBT_ANALYTICS_DIR = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
DEFAULT_GLOSSARY_REL = "03-data-governance/glossary/higher_ed_business_glossary.yaml"
DEFAULT_COLUMN_CATALOG_REL = "03-data-governance/glossary/column_governance_catalog.yaml"
DEFAULT_TAXONOMY_REL = "03-data-governance/glossary/ferpa_classification_tags.yaml"


@dataclass(frozen=True)
class ClassificationTier:
    """Single ordinal tier along a campus-configurable classification axis (Sensitivity or Privacy/FERPA)."""

    tag: str
    level: int
    short_label: str
    description: str = ""
    legal_basis: str = ""
    ai_allowed: str | bool = False
    bi_self_service_allowed: str | bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag,
            "level": self.level,
            "short_label": self.short_label,
            "description": self.description,
            "legal_basis": self.legal_basis,
            "ai_allowed": self.ai_allowed,
            "bi_self_service_allowed": self.bi_self_service_allowed,
        }


@dataclass(frozen=True)
class ClassificationTaxonomy:
    """Independent Sensitivity (`L1`–`L4`) and FERPA (`T1`–`T4`) tag taxonomy loaded from `ferpa_classification_tags.yaml`."""

    name: str
    sensitivity_axis_label: str
    privacy_axis_label: str
    sensitivity_levels: tuple[ClassificationTier, ...]
    privacy_tiers: tuple[ClassificationTier, ...]

    @property
    def sensitivity_rank(self) -> dict[str, int]:
        return {t.tag: t.level for t in self.sensitivity_levels}

    @property
    def privacy_rank(self) -> dict[str, int]:
        return {t.tag: t.level for t in self.privacy_tiers}

    @property
    def lowest_sensitivity_tag(self) -> str:
        return self.sensitivity_levels[0].tag if self.sensitivity_levels else "L1_Public"

    @property
    def highest_sensitivity_tag(self) -> str:
        return self.sensitivity_levels[-1].tag if self.sensitivity_levels else "L4_Restricted"

    @property
    def lowest_privacy_tag(self) -> str:
        return self.privacy_tiers[0].tag if self.privacy_tiers else "T1_Non_FERPA"

    @property
    def highest_privacy_tag(self) -> str:
        return self.privacy_tiers[-1].tag if self.privacy_tiers else "T4_FERPA_Record"

    def rank_sensitivity(self, tag: str) -> int:
        return self.sensitivity_rank.get(tag, 0)

    def rank_privacy(self, tag: str) -> int:
        return self.privacy_rank.get(tag, 0)

    def tag_for_level(self, axis: Literal["sensitivity", "privacy"], target_level: int = 2) -> str:
        """Return the configured tag at `target_level` (or nearest valid tier when custom N/M scales differ)."""
        tiers = self.sensitivity_levels if axis == "sensitivity" else self.privacy_tiers
        if not tiers:
            return "L1_Public" if axis == "sensitivity" else "T1_Non_FERPA"
        for tier in tiers:
            if tier.level == target_level:
                return tier.tag
        idx = max(0, min(len(tiers) - 1, target_level - 1))
        return tiers[idx].tag

    def bi_allowed_sensitivity_tags(self) -> frozenset[str]:
        """Return all sensitivity tags marked `bi_self_service_allowed` in the active taxonomy."""
        allowed = frozenset(t.tag for t in self.sensitivity_levels if bool(t.bi_self_service_allowed))
        return allowed or frozenset({self.lowest_sensitivity_tag})

    def ai_allowed_sensitivity_tags(self) -> frozenset[str]:
        """Return all sensitivity tags marked `ai_allowed` in the active taxonomy."""
        allowed = frozenset(t.tag for t in self.sensitivity_levels if bool(t.ai_allowed))
        return allowed or frozenset({self.lowest_sensitivity_tag})

    def analyst_allowed_sensitivity_tags(self, *, include_highest: bool = False) -> frozenset[str]:
        """Return all sensitivity tags accessible to analysts (excluding `highest_sensitivity_tag` unless `include_highest=True`)."""
        if include_highest or len(self.sensitivity_levels) <= 1:
            return frozenset(t.tag for t in self.sensitivity_levels)
        top = self.highest_sensitivity_tag
        return frozenset(t.tag for t in self.sensitivity_levels if t.tag != top)

    def openmetadata_tag_fqn(self, axis: Literal["sensitivity", "privacy"], tag: str) -> str:
        """Format an OpenMetadata classification tag FQN using the active axis label."""
        prefix = self.sensitivity_axis_label if axis == "sensitivity" else self.privacy_axis_label
        clean = tag.strip()
        if "." in clean:
            return clean
        return f"{prefix}.{clean}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "sensitivity_axis_label": self.sensitivity_axis_label,
            "privacy_axis_label": self.privacy_axis_label,
            "sensitivity_levels": [t.to_dict() for t in self.sensitivity_levels],
            "privacy_tiers": [t.to_dict() for t in self.privacy_tiers],
        }


def _short_tier_label(tag: str) -> str:
    return tag.split("_", 1)[0] if "_" in tag else tag[:8]


def _default_classification_taxonomy() -> ClassificationTaxonomy:
    return ClassificationTaxonomy(
        name="ferpa_classification_tags",
        sensitivity_axis_label="Sensitivity",
        privacy_axis_label="FERPA",
        sensitivity_levels=(
            ClassificationTier("L1_Public", 1, "L1", "Public institutional aggregates and reference tables.", ai_allowed="metadata_only_rls", bi_self_service_allowed=True),
            ClassificationTier("L2_Internal", 2, "L2", "Campus-internal operational and suppressed Gold marts.", ai_allowed="metadata_only_rls", bi_self_service_allowed="rls_scoped"),
            ClassificationTier("L3_Confidential", 3, "L3", "Individual-level non-public operational and student records."),
            ClassificationTier("L4_Restricted", 4, "L4", "High-risk statutory PII/GLBA/Title IV/HR/IRB restricted records."),
        ),
        privacy_tiers=(
            ClassificationTier("T1_Non_FERPA", 1, "T1", "Non-student institutional reference, finance, and HR records.", legal_basis="Outside 34 CFR Part 99"),
            ClassificationTier("T2_Deidentified_Suppressed", 2, "T2", "De-identified aggregates with n < 10 small-cell suppression.", legal_basis="34 CFR § 99.31(b)(1)"),
            ClassificationTier("T3_Directory_Info", 3, "T3", "Directory-eligible student attributes (opt-out excluded).", legal_basis="34 CFR § 99.37"),
            ClassificationTier("T4_FERPA_Record", 4, "T4", "Protected non-directory student education records.", legal_basis="34 CFR § 99.3, § 99.30 & § 99.31"),
        ),
    )


def load_classification_taxonomy(
    *,
    repo_root: Path = REPO_ROOT,
    taxonomy_path: Path | None = None,
) -> ClassificationTaxonomy:
    """Load the active independent Sensitivity and FERPA tag taxonomy from YAML (honoring `$EDUOSS_BLUEPRINT_DIR` overrides)."""
    resolved = taxonomy_path or resolve_blueprint_path(DEFAULT_TAXONOMY_REL, repo_root)
    if not resolved.is_file():
        return _default_classification_taxonomy()
    try:
        raw = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return _default_classification_taxonomy()
    tax = raw.get("taxonomy") if isinstance(raw, dict) else None
    if not isinstance(tax, dict):
        return _default_classification_taxonomy()

    def _parse_axis(entries: object) -> tuple[ClassificationTier, ...]:
        if not isinstance(entries, list):
            return ()
        parsed: list[ClassificationTier] = []
        for idx, item in enumerate(entries, start=1):
            if not isinstance(item, dict):
                continue
            tag = str(item.get("tag") or "").strip()
            if not tag:
                continue
            lvl_raw = item.get("level", idx)
            lvl = int(lvl_raw) if isinstance(lvl_raw, int) else idx
            short_lbl = str(item.get("short_label") or "").strip() or _short_tier_label(tag)
            parsed.append(
                ClassificationTier(
                    tag=tag,
                    level=lvl,
                    short_label=short_lbl,
                    description=str(item.get("description") or "").strip(),
                    legal_basis=str(item.get("legal_basis") or "").strip(),
                    ai_allowed=item.get("ai_allowed", False),
                    bi_self_service_allowed=item.get("bi_self_service_allowed", False),
                )
            )
        parsed.sort(key=lambda t: (t.level, t.tag))
        return tuple(parsed)

    sens = _parse_axis(tax.get("sensitivity_levels"))
    priv = _parse_axis(tax.get("privacy_tiers") or tax.get("tiers"))
    defaults = _default_classification_taxonomy()
    return ClassificationTaxonomy(
        name=str(tax.get("name") or defaults.name).strip() or defaults.name,
        sensitivity_axis_label=str(tax.get("sensitivity_axis_label") or "Sensitivity").strip() or "Sensitivity",
        privacy_axis_label=str(tax.get("privacy_axis_label") or "FERPA").strip() or "FERPA",
        sensitivity_levels=sens or defaults.sensitivity_levels,
        privacy_tiers=priv or defaults.privacy_tiers,
    )


SENSITIVITY_RANK: dict[str, int] = {
    "L1_Public": 1,
    "L2_Internal": 2,
    "L3_Confidential": 3,
    "L4_Restricted": 4,
}
FERPA_RANK: dict[str, int] = {
    "T1_Non_FERPA": 1,
    "T2_Deidentified_Suppressed": 2,
    "T3_Directory_Info": 3,
    "T4_FERPA_Record": 4,
}
RANK_TO_SENSITIVITY: dict[int, str] = {v: k for k, v in SENSITIVITY_RANK.items()}
RANK_TO_FERPA: dict[int, str] = {v: k for k, v in FERPA_RANK.items()}

BI_ALLOWED_SENSITIVITY: frozenset[str] = frozenset({"L1_Public", "L2_Internal"})
BI_SCHEMAS: frozenset[str] = frozenset({"main_gold", "main_semantic"})
ANALYST_ALLOWED_SENSITIVITY: frozenset[str] = frozenset({"L1_Public", "L2_Internal", "L3_Confidential"})

# Direct person identifiers blocked from ML feature vectors and unguarded exports.
# Pseudonymous surrogate keys (`student_key`, `person_key`) remain permitted for individual-level modeling.
BASELINE_DIRECT_PII_COLUMNS: frozenset[str] = frozenset(
    {
        "person_id",
        "canonical_person_id",
        "university_id",
        "constituent_id",
        "ssn",
        "plaintext_ssn",
        "social_security_number",
        "raw_ssn",
        "ssn_hash",
        "email",
        "email_address",
        "first_name",
        "last_name",
        "legal_first_name",
        "legal_last_name",
        "preferred_name",
        "dob",
        "birth_date",
    }
)

# Quasi-identifiers governed under `regimes: [pii]` in the catalog but permitted for server-side
# analytical or geospatial joins (for example, county-level ACS/RUCA/SVI enrichment).
QUASI_IDENTIFIER_COLUMNS: frozenset[str] = frozenset(
    {
        "home_county_fips",
        "home_postal_prefix",
        "salary_9mo_equated",
        "salary_base_annual",
    }
)

# Ordered (default_schema, default_sensitivity, cookbook_layer_title, relative_schema_yml) tuples.
DEFAULT_SCHEMA_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("main_silver_staging", "L3_Confidential", "Bronze Staging (Raw Sources)", "models/staging/schema.yml"),
    ("main_silver", "L3_Confidential", "Silver Conformed", "models/silver/schema.yml"),
    ("main_silver", "L3_Confidential", "Silver Intermediate & Conformed", "models/intermediate/schema.yml"),
    ("main_quarantine", "L3_Confidential", "Quarantine Exception Views", "models/quarantine/schema.yml"),
    ("main_gold", "L2_Internal", "Gold Marts — Institutional Research", "models/marts/ir/schema.yml"),
    ("main_gold", "L2_Internal", "Gold Marts — Federal & State Statutory", "models/marts/federal/schema.yml"),
    ("main_gold", "L2_Internal", "Gold Marts — Common Data Set (CDS)", "models/marts/cds/schema.yml"),
    ("main_semantic", "L1_Public", "Semantic Layer (Certified BI & EduAI)", "models/semantic/schema.yml"),
)


@dataclass(frozen=True)
class ColumnSpec:
    """Governed metadata for a single model column."""

    name: str
    description: str
    data_type: str
    sensitivity_level: str
    ferpa_tier: str
    privacy_regimes: tuple[str, ...]
    tags: tuple[str, ...]
    glossary_terms: tuple[str, ...]
    domain_owner: str


@dataclass(frozen=True)
class ModelGovernanceSpec:
    """Governed metadata for a dbt model, snapshot, or documented source table."""

    schema: str
    name: str
    fq_name: str
    resource_type: str
    layer_title: str
    description: str
    sensitivity_level: str
    ferpa_tier: str
    domain_owner: str
    glossary_terms: tuple[str, ...]
    columns: dict[str, ColumnSpec]
    primary_key: tuple[str, ...] = ()
    data_domain: str = ""


@dataclass(frozen=True)
class GlossaryTermSpec:
    """Canonical business glossary term definition."""

    id: str
    name: str
    domain_owner: str
    ferpa_tier: str
    sensitivity_level: str
    snapshot_rule: str
    definition: str
    formula: str
    dbt_models: tuple[str, ...]
    related_terms: tuple[str, ...]
    variants: tuple[dict[str, str], ...]
    references: tuple[dict[str, str], ...]
    raw: dict[str, Any]


@dataclass(frozen=True)
class GovernanceManifest:
    """Immutable unified governance contract loaded from dbt, glossary, and column catalog."""

    models: dict[str, ModelGovernanceSpec]
    sources: dict[str, ModelGovernanceSpec]
    glossary_name: str
    glossary_domain_committee: str
    glossary_stewardship_standard: str
    glossary_terms: tuple[GlossaryTermSpec, ...]
    glossary_tag_map: dict[str, tuple[str, str]]
    column_catalog: dict[str, dict[str, Any]]
    column_descriptions: dict[str, str]
    direct_pii_columns: frozenset[str]
    quasi_identifier_columns: frozenset[str]
    manifest_loaded: bool

    def filter_models(
        self,
        *,
        schemas: Collection[str] | None = None,
        sensitivities: Collection[str] | None = None,
        resource_types: Collection[str] = frozenset({"model"}),
    ) -> dict[str, ModelGovernanceSpec]:
        """Filter models by schema, sensitivity level, and dbt resource type."""
        out: dict[str, ModelGovernanceSpec] = {}
        for fq, spec in self.models.items():
            if spec.resource_type not in resource_types:
                continue
            if schemas is not None and spec.schema not in schemas:
                continue
            if sensitivities is not None and spec.sensitivity_level not in sensitivities:
                continue
            out[fq] = spec
        return out

    def get_bi_eligible_models(self) -> set[str]:
        """Return `schema.table` names eligible for the Certified BI DuckDB snapshot per active ClassificationTaxonomy."""
        allowed = load_classification_taxonomy().bi_allowed_sensitivity_tags()
        return set(
            self.filter_models(
                schemas=BI_SCHEMAS,
                sensitivities=allowed,
                resource_types=frozenset({"model"}),
            ).keys()
        )

    def _is_finance_restricted(self, spec: ModelGovernanceSpec) -> bool:
        """Identify finance-domain marts via declarative `meta.data_domain: finance` or optional `EDUOSS_FINANCE_DOMAIN_OWNERS`."""
        if spec.data_domain.strip().lower() == "finance":
            return True
        raw = os.getenv("EDUOSS_FINANCE_DOMAIN_OWNERS", "").strip()
        if raw:
            fin_owners = frozenset(v.strip() for v in raw.split(",") if v.strip())
            if spec.domain_owner in fin_owners:
                return True
        return False

    def get_college_scoped_models(self) -> dict[str, str]:
        """Dynamically discover BI/AI-eligible models accessible to College Deans and their RLS column.

        Returns ``{fq_name: rls_col}`` where ``rls_col`` is ``"college_code"``, ``"entry_college_code"``,
        or ``""`` for institution-wide KPI views (``sem_enrollment_kpis``). Excludes finance-domain marts.
        """
        scoped: dict[str, str] = {}
        allowed = load_classification_taxonomy().bi_allowed_sensitivity_tags()
        if "main_semantic.sem_enrollment_kpis" in self.models:
            scoped["main_semantic.sem_enrollment_kpis"] = ""
        for fq, spec in sorted(
            self.filter_models(schemas=BI_SCHEMAS, sensitivities=allowed).items()
        ):
            if self._is_finance_restricted(spec):
                continue
            col_names = set(spec.columns)
            if "college_code" in col_names:
                scoped[fq] = "college_code"
            elif "entry_college_code" in col_names:
                scoped[fq] = "entry_college_code"
        return scoped

    def get_finance_restricted_models(self) -> frozenset[str]:
        """Dynamically return Gold model names in the finance data domain (restricted from College Dean roles)."""
        return frozenset(
            spec.name
            for spec in self.filter_models(schemas=("main_gold",)).values()
            if self._is_finance_restricted(spec)
        )

    def get_openmetadata_model_meta(self, model_name: str) -> tuple[str, str, str, str, str] | None:
        """Resolve ``(om_domain, owner, ferpa_tier, sensitivity_level, description)`` dynamically from schema.yml."""
        owner_to_domain = {
            "Financial_Aid_Director": "Financial_Aid",
            "University_Registrar": "Student_Records",
        }
        for spec in self.models.values():
            if spec.name == model_name:
                om_domain = (
                    "Institutional_Reporting"
                    if spec.schema in ("main_gold", "main_semantic")
                    else owner_to_domain.get(spec.domain_owner, "Institutional_Reporting")
                )
                return (om_domain, spec.domain_owner, spec.ferpa_tier, spec.sensitivity_level, spec.description)
        return None

    def get_ai_sensitivity_catalog(
        self,
        *,
        allowed_schemas: Collection[str] = BI_SCHEMAS,
        allowed_sensitivities: Collection[str] = BI_ALLOWED_SENSITIVITY,
    ) -> tuple[dict[str, str], set[str]]:
        """Return `(allowed_models, restricted_model_names)` for EduAI role-scoped SQL validation."""
        allowed: dict[str, str] = {}
        restricted: set[str] = set()
        for fq, spec in self.models.items():
            if spec.resource_type != "model" or spec.schema not in allowed_schemas:
                continue
            if spec.sensitivity_level in allowed_sensitivities:
                allowed[fq] = spec.sensitivity_level
            else:
                restricted.add(spec.name.lower())
        return allowed, restricted

    def get_analyst_eligible_models(
        self,
        *,
        include_silver: bool = True,
        include_snapshots: bool = True,
        include_l4_restricted: bool = False,
    ) -> dict[str, tuple[str, str]]:
        """Return `{schema.table: (schema, sensitivity_level)}` eligible for `eduoss_duckdb_analyst`."""
        allowed_sens = set(
            load_classification_taxonomy().analyst_allowed_sensitivity_tags(
                include_highest=include_l4_restricted
            )
        )
        allowed_schemas = set(BI_SCHEMAS)
        if include_silver:
            allowed_schemas.add("main_silver")
        if include_snapshots:
            allowed_schemas.add("main_snapshots")

        eligible: dict[str, tuple[str, str]] = {}
        for fq, spec in self.models.items():
            if spec.resource_type not in {"model", "snapshot"}:
                continue
            if spec.schema not in allowed_schemas:
                continue
            if spec.sensitivity_level in allowed_sens:
                eligible[fq] = (spec.schema, spec.sensitivity_level)
        return eligible

    def models_by_layer(self) -> list[tuple[str, list[ModelGovernanceSpec]]]:
        """Return governed models and documented sources grouped in canonical Medallion layer order."""
        grouped: dict[str, list[ModelGovernanceSpec]] = {}
        for spec in (*self.models.values(), *self.sources.values()):
            if not spec.layer_title:
                continue
            grouped.setdefault(spec.layer_title, []).append(spec)
        ordered: list[tuple[str, list[ModelGovernanceSpec]]] = []
        seen: set[str] = set()
        for _, _, title, _ in DEFAULT_SCHEMA_SPECS:
            if title in seen:
                continue
            seen.add(title)
            items = grouped.get(title, [])
            if items:
                ordered.append((title, items))
        return ordered


def _default_ferpa_for_sensitivity(sensitivity: str, *, manifest_default: bool = False) -> str:
    tax = load_classification_taxonomy()
    rank = tax.rank_sensitivity(sensitivity)
    if rank <= 1:
        return tax.tag_for_level("privacy", 2) if manifest_default else tax.lowest_privacy_tag
    if manifest_default and sensitivity in tax.bi_allowed_sensitivity_tags():
        return tax.tag_for_level("privacy", 2)
    return tax.highest_privacy_tag


def _default_sensitivity_for_schema(schema: str) -> str:
    tax = load_classification_taxonomy()
    if schema == "main_semantic":
        return tax.lowest_sensitivity_tag
    if "silver" in schema or "quarantine" in schema:
        return tax.tag_for_level("sensitivity", max(1, len(tax.sensitivity_levels) - 1))
    return tax.tag_for_level("sensitivity", min(2, len(tax.sensitivity_levels)))


def discover_quarantine_tables(con: Any) -> list[tuple[str, str]]:
    """Dynamically discover all quarantine tables across `main_quarantine`, `main_silver`, and `main_gold`."""
    rows = con.execute(
        """
        SELECT table_schema, table_name
        FROM information_schema.tables
        WHERE table_schema = 'main_quarantine'
           OR (table_schema IN ('main_silver', 'main_gold') AND LOWER(table_name) LIKE 'quarantine_%')
        ORDER BY table_schema, table_name
        """
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def _load_column_catalog(catalog_path: Path) -> dict[str, dict[str, Any]]:
    if not catalog_path.is_file():
        return {}
    raw = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
    cols = raw.get("columns") or {}
    if not isinstance(cols, dict):
        return {}
    return {str(k).lower(): dict(v) for k, v in cols.items() if isinstance(v, dict)}


def _load_glossary(glossary_path: Path) -> tuple[str, str, str, tuple[GlossaryTermSpec, ...], dict[str, tuple[str, str]]]:
    if not glossary_path.is_file():
        return "higher_ed_business_glossary", "", "", (), {}
    doc = yaml.safe_load(glossary_path.read_text(encoding="utf-8")) or {}
    glossary = doc.get("glossary") or {}
    g_name = str(glossary.get("name") or "higher_ed_business_glossary")
    committee = str(glossary.get("domain_committee") or "")
    standard = str(glossary.get("stewardship_standard") or "")
    terms: list[GlossaryTermSpec] = []
    tag_map: dict[str, tuple[str, str]] = {}
    for raw_t in glossary.get("terms") or []:
        if not isinstance(raw_t, dict) or not raw_t.get("id"):
            continue
        tid = str(raw_t["id"])
        ferpa = str(raw_t.get("ferpa_tier") or "")
        sens = str(raw_t.get("sensitivity_level") or "")
        tag_map[f"{g_name}.{tid}"] = (ferpa, sens)
        terms.append(
            GlossaryTermSpec(
                id=tid,
                name=str(raw_t.get("name") or tid),
                domain_owner=str(raw_t.get("domain_owner") or "admin"),
                ferpa_tier=ferpa,
                sensitivity_level=sens,
                snapshot_rule=str(raw_t.get("snapshot_rule") or ""),
                definition=str(raw_t.get("definition") or ""),
                formula=str(raw_t.get("formula") or ""),
                dbt_models=tuple(str(m) for m in (raw_t.get("dbt_models") or [])),
                related_terms=tuple(str(r) for r in (raw_t.get("related_terms") or [])),
                variants=tuple(
                    {"name": str(v.get("name") or ""), "rule": str(v.get("rule") or "")}
                    for v in (raw_t.get("variants") or [])
                    if isinstance(v, dict)
                ),
                references=tuple(
                    {"name": str(r.get("name") or ""), "endpoint": str(r.get("endpoint") or "")}
                    for r in (raw_t.get("references") or [])
                    if isinstance(r, dict)
                ),
                raw=dict(raw_t),
            )
        )
    return g_name, committee, standard, tuple(terms), tag_map


def _build_column_spec(
    col_name: str,
    *,
    explicit_desc: str,
    data_type: str,
    table_sens: str,
    table_ferpa: str,
    owner: str,
    col_catalog: dict[str, dict[str, Any]],
) -> ColumnSpec:
    cname = col_name.lower()
    cat_entry = col_catalog.get(cname) or {}
    raw_tags = cat_entry.get("tags")
    tags = tuple(str(t) for t in raw_tags) if isinstance(raw_tags, list) else ()
    raw_regimes = cat_entry.get("regimes")
    regimes = tuple(str(r).strip().lower() for r in raw_regimes) if isinstance(raw_regimes, list) else ()
    raw_g_terms = cat_entry.get("glossary_terms")
    g_terms = tuple(str(g) for g in raw_g_terms) if isinstance(raw_g_terms, list) else ()

    eff_sens = table_sens
    if table_sens in {"L3_Confidential", "L4_Restricted"}:
        for tag in tags:
            if tag.startswith("Sensitivity.") and SENSITIVITY_RANK.get(tag.split(".", 1)[1], 0) > SENSITIVITY_RANK.get(eff_sens, 0):
                eff_sens = tag.split(".", 1)[1]

    eff_ferpa = table_ferpa
    if table_ferpa in {"T3_Directory_Info", "T4_FERPA_Record"}:
        for tag in tags:
            if tag.startswith("FERPA.") and FERPA_RANK.get(tag.split(".", 1)[1], 0) > FERPA_RANK.get(eff_ferpa, 0):
                eff_ferpa = tag.split(".", 1)[1]

    desc = explicit_desc.strip() or str(cat_entry.get("description") or "").strip()
    return ColumnSpec(
        name=cname,
        description=desc,
        data_type=data_type or "VARCHAR",
        sensitivity_level=eff_sens,
        ferpa_tier=eff_ferpa,
        privacy_regimes=regimes,
        tags=tags,
        glossary_terms=g_terms,
        domain_owner=owner,
    )


def _extract_yaml_primary_key(mod: dict[str, Any]) -> tuple[str, ...]:
    """Infer primary key columns from dbt model YAML meta, model tests, or column unique tests."""
    meta_pk = (mod.get("meta") or {}).get("primary_key")
    if isinstance(meta_pk, list) and meta_pk:
        return tuple(str(c) for c in meta_pk)
    for test_entry in mod.get("data_tests") or mod.get("tests") or []:
        if isinstance(test_entry, dict):
            spec = test_entry.get("dbt_utils.unique_combination_of_columns") or test_entry.get(
                "unique_combination_of_columns"
            )
            if isinstance(spec, dict):
                cols = spec.get("combination_of_columns") or (spec.get("arguments") or {}).get("combination_of_columns")
                if isinstance(cols, list) and cols:
                    return tuple(str(c) for c in cols)
    for col in mod.get("columns") or []:
        if not isinstance(col, dict) or not col.get("name"):
            continue
        for t in col.get("data_tests") or col.get("tests") or []:
            if t == "unique" or (isinstance(t, dict) and "unique" in t):
                return (str(col["name"]),)
    return ()


def load_governance_manifest(
    repo_root: Path = REPO_ROOT,
    *,
    manifest_path: Path | None = None,
    analytics_dir: Path | None = None,
    catalog_path: Path | None = None,
    glossary_path: Path | None = None,
    prefer_manifest: bool = True,
) -> GovernanceManifest:
    """Load the single canonical governance manifest across dbt contracts, glossary, and column catalog."""
    eff_analytics = analytics_dir if analytics_dir is not None else repo_root / "02-elt-and-orchestration" / "university_analytics"
    eff_manifest = manifest_path if manifest_path is not None else eff_analytics / "target" / "manifest.json"
    eff_catalog = (
        catalog_path
        if catalog_path is not None
        else resolve_blueprint_path(DEFAULT_COLUMN_CATALOG_REL, repo_root)
    )
    eff_glossary = (
        glossary_path
        if glossary_path is not None
        else resolve_blueprint_path(DEFAULT_GLOSSARY_REL, repo_root)
    )

    col_catalog = _load_column_catalog(eff_catalog)
    g_name, committee, standard, g_terms, g_tag_map = _load_glossary(eff_glossary)

    models: dict[str, ModelGovernanceSpec] = {}
    sources: dict[str, ModelGovernanceSpec] = {}
    layer_by_model: dict[str, str] = {}

    # 1. Read dbt schema.yml contracts first so all models/sources exist even before dbt compile
    for default_schema, default_sens, layer_title, rel_yml in DEFAULT_SCHEMA_SPECS:
        yml_path = eff_analytics / rel_yml
        if not yml_path.is_file():
            continue
        doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
        for mod in doc.get("models") or []:
            if not isinstance(mod, dict) or not mod.get("name"):
                continue
            mname = str(mod["name"])
            meta = mod.get("meta") or {}
            sens = str(meta.get("sensitivity_level") or default_sens)
            ferpa = str(meta.get("ferpa_tier") or _default_ferpa_for_sensitivity(sens))
            owner = str(meta.get("domain_owner") or "admin")
            m_terms = tuple(str(t) for t in (meta.get("glossary_terms") or []))
            fq = f"{default_schema}.{mname}".lower()
            layer_by_model[mname.lower()] = layer_title
            cols: dict[str, ColumnSpec] = {}
            for col in mod.get("columns") or []:
                if not isinstance(col, dict) or not col.get("name"):
                    continue
                cspec = _build_column_spec(
                    str(col["name"]),
                    explicit_desc=str(col.get("description") or ""),
                    data_type=str(col.get("data_type") or "VARCHAR"),
                    table_sens=sens,
                    table_ferpa=ferpa,
                    owner=owner,
                    col_catalog=col_catalog,
                )
                cols[cspec.name] = cspec
            models[fq] = ModelGovernanceSpec(
                schema=default_schema,
                name=mname,
                fq_name=fq,
                resource_type="model",
                layer_title=layer_title,
                description=str(mod.get("description") or ""),
                sensitivity_level=sens,
                ferpa_tier=ferpa,
                domain_owner=owner,
                glossary_terms=m_terms,
                columns=cols,
                primary_key=_extract_yaml_primary_key(mod),
                data_domain=str(meta.get("data_domain") or ""),
            )

        for src in doc.get("sources") or []:
            if not isinstance(src, dict):
                continue
            src_name = str(src.get("name") or "source")
            for tbl in src.get("tables") or []:
                if not isinstance(tbl, dict) or not tbl.get("name"):
                    continue
                tname = f"{src_name}.{tbl['name']}"
                meta = tbl.get("meta") or {}
                sens = str(meta.get("sensitivity_level") or default_sens)
                ferpa = str(meta.get("ferpa_tier") or _default_ferpa_for_sensitivity(sens))
                owner = str(meta.get("domain_owner") or "admin")
                fq = tname.lower()
                cols = {}
                for col in tbl.get("columns") or []:
                    if not isinstance(col, dict) or not col.get("name"):
                        continue
                    cspec = _build_column_spec(
                        str(col["name"]),
                        explicit_desc=str(col.get("description") or ""),
                        data_type=str(col.get("data_type") or "VARCHAR"),
                        table_sens=sens,
                        table_ferpa=ferpa,
                        owner=owner,
                        col_catalog=col_catalog,
                    )
                    cols[cspec.name] = cspec
                sources[fq] = ModelGovernanceSpec(
                    schema=src_name,
                    name=tname,
                    fq_name=fq,
                    resource_type="source",
                    layer_title=layer_title,
                    description=str(tbl.get("description") or ""),
                    sensitivity_level=sens,
                    ferpa_tier=ferpa,
                    domain_owner=owner,
                    glossary_terms=(),
                    columns=cols,
                )

    # 2. Overlay compiled dbt manifest.json when available (authoritative schema/alias/meta/columns)
    manifest_loaded = False
    manifest: dict[str, Any] | None = None
    if prefer_manifest and eff_manifest.is_file():
        try:
            parsed = json.loads(eff_manifest.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                manifest = parsed
                manifest_loaded = True
        except (OSError, json.JSONDecodeError):
            # Fall back to YAML schema contracts if dbt is mid-write on manifest.json.
            manifest = None
    if manifest is not None:
        manifest_nodes = manifest.get("nodes") or {}
        inferred_manifest_pks: dict[str, tuple[str, ...]] = {}
        uid_to_fq: dict[str, str] = {}
        for uid, node in manifest_nodes.items():
            if not isinstance(node, dict) or node.get("resource_type") not in {"model", "snapshot"}:
                continue
            schema = str(node.get("schema") or "main")
            tname = str(node.get("alias") or node["name"])
            uid_to_fq[str(uid)] = f"{schema}.{tname}".lower()
        for node in manifest_nodes.values():
            if not isinstance(node, dict) or node.get("resource_type") != "test":
                continue
            attached = str(node.get("attached_node") or "")
            target_fq = uid_to_fq.get(attached, "")
            if not target_fq or target_fq in inferred_manifest_pks:
                continue
            tmeta = node.get("test_metadata") or {}
            tname = str(tmeta.get("name") or "")
            kwargs = tmeta.get("kwargs") or {}
            if tname == "unique" and kwargs.get("column_name"):
                inferred_manifest_pks[target_fq] = (str(kwargs["column_name"]),)
            elif tname == "unique_combination_of_columns" and isinstance(kwargs.get("combination_of_columns"), list):
                inferred_manifest_pks[target_fq] = tuple(str(c) for c in kwargs["combination_of_columns"])

        for node in manifest_nodes.values():
            res_type = str(node.get("resource_type") or "")
            if res_type not in {"model", "snapshot"}:
                continue
            schema = str(node.get("schema") or "main")
            tname = str(node.get("alias") or node["name"])
            fq = f"{schema}.{tname}".lower()
            existing = models.get(fq)
            meta = node.get("meta") or (node.get("config") or {}).get("meta") or {}
            sens = str(
                meta.get("sensitivity_level")
                or (existing.sensitivity_level if existing else _default_sensitivity_for_schema(schema))
            )
            ferpa = str(
                meta.get("ferpa_tier")
                or (existing.ferpa_tier if existing else _default_ferpa_for_sensitivity(sens, manifest_default=True))
            )
            owner = str(meta.get("domain_owner") or (existing.domain_owner if existing else "admin"))
            m_terms = tuple(str(t) for t in (meta.get("glossary_terms") or (existing.glossary_terms if existing else ())))
            meta_pk = meta.get("primary_key")
            eff_pk = (
                tuple(str(c) for c in meta_pk)
                if isinstance(meta_pk, list) and meta_pk
                else (
                    inferred_manifest_pks.get(fq)
                    or (existing.primary_key if existing else ())
                )
            )
            merged_cols = dict(existing.columns) if existing else {}
            for cname, cmeta in (node.get("columns") or {}).items():
                if not isinstance(cmeta, dict):
                    continue
                cspec = _build_column_spec(
                    str(cname),
                    explicit_desc=str(cmeta.get("description") or ""),
                    data_type=str(cmeta.get("data_type") or "VARCHAR"),
                    table_sens=sens,
                    table_ferpa=ferpa,
                    owner=owner,
                    col_catalog=col_catalog,
                )
                merged_cols[cspec.name] = cspec
            models[fq] = ModelGovernanceSpec(
                schema=schema,
                name=tname,
                fq_name=fq,
                resource_type=res_type,
                layer_title=layer_by_model.get(tname.lower(), existing.layer_title if existing else ""),
                description=str(node.get("description") or (existing.description if existing else "")),
                sensitivity_level=sens,
                ferpa_tier=ferpa,
                domain_owner=owner,
                glossary_terms=m_terms,
                columns=merged_cols,
                primary_key=eff_pk,
                data_domain=str(meta.get("data_domain") or (existing.data_domain if existing else "")),
            )

    # 3. Build flat column descriptions & direct PII blocklist (excluding analytical quasi-identifiers)
    col_descriptions: dict[str, str] = {}
    catalog_direct_pii: set[str] = set()
    for cname, entry in col_catalog.items():
        desc = str(entry.get("description") or "").strip()
        if desc:
            col_descriptions[cname] = desc
        raw_regimes = entry.get("regimes")
        regimes = {str(r).strip().lower() for r in raw_regimes} if isinstance(raw_regimes, list) else set()
        if "pii" in regimes and cname not in QUASI_IDENTIFIER_COLUMNS:
            catalog_direct_pii.add(cname)

    return GovernanceManifest(
        models=models,
        sources=sources,
        glossary_name=g_name,
        glossary_domain_committee=committee,
        glossary_stewardship_standard=standard,
        glossary_terms=g_terms,
        glossary_tag_map=g_tag_map,
        column_catalog=col_catalog,
        column_descriptions=col_descriptions,
        direct_pii_columns=BASELINE_DIRECT_PII_COLUMNS | frozenset(catalog_direct_pii),
        quasi_identifier_columns=QUASI_IDENTIFIER_COLUMNS,
        manifest_loaded=manifest_loaded,
    )


def resolve_domain_owner(
    table_name: str = "",
    *,
    explicit_owner: str = "",
    env_var: str = "EDUOSS_DEFAULT_DOMAIN_OWNER",
    repo_root: Path = REPO_ROOT,
) -> str:
    """Resolve a configurable domain owner from explicit input, env override, or dbt/glossary GovernanceManifest.

    Never hardcodes institutional steward team names in runtime code; returns `""` when unconfigured.
    """
    if explicit_owner.strip():
        return explicit_owner.strip()
    for key in (env_var, "EDUOSS_DEFAULT_DOMAIN_OWNER"):
        if key:
            env_val = os.getenv(key, "").strip()
            if env_val:
                return env_val
    clean_tbl = table_name.strip().split(".")[-1]
    if clean_tbl:
        gov = load_governance_manifest(repo_root=repo_root, prefer_manifest=False)
        for spec in gov.models.values():
            if spec.name == clean_tbl and spec.domain_owner:
                return spec.domain_owner
    return ""


def resolve_owner_for_sql(sql: str, *, repo_root: Path = REPO_ROOT) -> str:
    """Resolve the owning Domain Steward for tables referenced in `sql` via `sqlglot` + `GovernanceManifest`."""
    import sqlglot
    from sqlglot import errors as sqlglot_errors
    from sqlglot import exp

    gov = load_governance_manifest(repo_root=repo_root)
    by_short_name = {spec.name.lower(): spec for spec in gov.models.values()}
    try:
        parsed = sqlglot.parse_one(sql, read="duckdb")
        for tbl in parsed.find_all(exp.Table):
            tname = (tbl.name or "").strip().lower()
            spec = by_short_name.get(tname)
            if spec and spec.domain_owner:
                return spec.domain_owner
    except sqlglot_errors.SqlglotError:
        s_low = sql.lower()
        for tname, spec in by_short_name.items():
            if tname in s_low and spec.domain_owner:
                return spec.domain_owner
    return "admin"


def resolve_classification_tags(
    table_name: str = "",
    *,
    explicit_sensitivity: str = "",
    explicit_ferpa: str = "",
    default_sensitivity_rank: int = 2,
    default_privacy_rank: int = 2,
    repo_root: Path = REPO_ROOT,
) -> tuple[str, str]:
    """Resolve `(sensitivity_tag, privacy_tag)` dynamically from explicit values, GovernanceManifest, or ClassificationTaxonomy."""
    sens = explicit_sensitivity.strip()
    priv = explicit_ferpa.strip()
    clean_tbl = table_name.strip().split(".")[-1]
    if clean_tbl and (not sens or not priv):
        gov = load_governance_manifest(repo_root=repo_root, prefer_manifest=False)
        for spec in gov.models.values():
            if spec.name == clean_tbl:
                if not sens and spec.sensitivity_level:
                    sens = spec.sensitivity_level
                if not priv and spec.ferpa_tier:
                    priv = spec.ferpa_tier
                break
    if not sens or not priv:
        tax = load_classification_taxonomy(repo_root=repo_root)
        if not sens:
            sens = tax.tag_for_level("sensitivity", default_sensitivity_rank)
        if not priv:
            priv = tax.tag_for_level("privacy", default_privacy_rank)
    return sens, priv


