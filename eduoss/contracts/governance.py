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
        """Serialize classification tier attributes into a plain dictionary.

        Returns:
            Dictionary representation of this `ClassificationTier`.
        """
        return {
            # Core ordinal identifier and display labels.
            "tag": self.tag,
            "level": self.level,
            "short_label": self.short_label,
            "description": self.description,
            # Statutory legal citation and AI/BI self-service policy allowances.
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
        """Return the configured tag at `target_level` (or nearest valid tier).

        Args:
            axis: Classification axis (`sensitivity` or `privacy`).
            target_level: Desired 1-based ordinal level on the selected axis.

        Returns:
            Canonical tag string at `target_level` or nearest bounded tier.
        """
        # Select configured tier sequence for the requested axis and handle empty fallback.
        tiers = self.sensitivity_levels if axis == "sensitivity" else self.privacy_tiers
        if not tiers:
            return "L1_Public" if axis == "sensitivity" else "T1_Non_FERPA"
        # Return exact matching ordinal tier when present; otherwise clamp index to valid range.
        for tier in tiers:
            if tier.level == target_level:
                return tier.tag
        # Clamp out-of-range ordinal requests to nearest valid taxonomy tier.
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
        """Return all sensitivity tags accessible to analysts.

        Args:
            include_highest: Whether to include `highest_sensitivity_tag` (e.g. `L4_Restricted`).

        Returns:
            Frozen set of permitted sensitivity tag names.
        """
        if include_highest or len(self.sensitivity_levels) <= 1:
            return frozenset(t.tag for t in self.sensitivity_levels)
        top = self.highest_sensitivity_tag
        return frozenset(t.tag for t in self.sensitivity_levels if t.tag != top)

    def openmetadata_tag_fqn(self, axis: Literal["sensitivity", "privacy"], tag: str) -> str:
        """Format an OpenMetadata classification tag FQN using the active axis label.

        Args:
            axis: Classification axis (`sensitivity` or `privacy`).
            tag: Raw tier tag or already-qualified FQN string.

        Returns:
            Fully-qualified `<AxisLabel>.<Tag>` OpenMetadata tag string.
        """
        # Resolve axis prefix and preserve already-qualified `Axis.Tag` strings.
        prefix = self.sensitivity_axis_label if axis == "sensitivity" else self.privacy_axis_label
        clean = tag.strip()
        if "." in clean:
            return clean
        # Prefix unqualified tier tags with the resolved OpenMetadata axis name.
        return f"{prefix}.{clean}"

    def to_dict(self) -> dict[str, Any]:
        """Serialize the classification taxonomy and both axes into a dictionary.

        Returns:
            Dictionary representation of the taxonomy axes and ordinal tiers.
        """
        return {
            # Taxonomy identifier and display labels for both orthogonal axes.
            "name": self.name,
            "sensitivity_axis_label": self.sensitivity_axis_label,
            "privacy_axis_label": self.privacy_axis_label,
            # Ordered ordinal tier definitions along each axis.
            "sensitivity_levels": [t.to_dict() for t in self.sensitivity_levels],
            "privacy_tiers": [t.to_dict() for t in self.privacy_tiers],
        }


def _short_tier_label(tag: str) -> str:
    return tag.split("_", 1)[0] if "_" in tag else tag[:8]


def _default_classification_taxonomy() -> ClassificationTaxonomy:
    """Return built-in 4-tier Sensitivity (`L1`–`L4`) and FERPA (`T1`–`T4`) fallback taxonomy.

    Returns:
        Default `ClassificationTaxonomy` matching standard institutional tiers.
    """
    return ClassificationTaxonomy(
        # Default taxonomy identifier and axis display labels.
        name="ferpa_classification_tags",
        sensitivity_axis_label="Sensitivity",
        privacy_axis_label="FERPA",
        # Ordinal institutional sensitivity tiers (L1 public through L4 restricted).
        sensitivity_levels=(
            ClassificationTier("L1_Public", 1, "L1", "Public institutional aggregates and reference tables.", ai_allowed="metadata_only_rls", bi_self_service_allowed=True),
            ClassificationTier("L2_Internal", 2, "L2", "Campus-internal operational and suppressed Gold marts.", ai_allowed="metadata_only_rls", bi_self_service_allowed="rls_scoped"),
            # Individual-level confidential and statutory restricted tiers (excluded from open BI).
            ClassificationTier("L3_Confidential", 3, "L3", "Individual-level non-public operational and student records."),
            ClassificationTier("L4_Restricted", 4, "L4", "High-risk statutory PII/GLBA/Title IV/HR/IRB restricted records."),
        ),
        # Orthogonal FERPA privacy tiers (T1 non-FERPA through T4 protected student records).
        privacy_tiers=(
            ClassificationTier("T1_Non_FERPA", 1, "T1", "Non-student institutional reference, finance, and HR records.", legal_basis="Outside 34 CFR Part 99"),
            ClassificationTier("T2_Deidentified_Suppressed", 2, "T2", "De-identified aggregates with n < 10 small-cell suppression.", legal_basis="34 CFR § 99.31(b)(1)"),
            # Student-level directory info and protected education record tiers.
            ClassificationTier("T3_Directory_Info", 3, "T3", "Directory-eligible student attributes (opt-out excluded).", legal_basis="34 CFR § 99.37"),
            ClassificationTier("T4_FERPA_Record", 4, "T4", "Protected non-directory student education records.", legal_basis="34 CFR § 99.3, § 99.30 & § 99.31"),
        ),
    )


def load_classification_taxonomy(
    *,
    repo_root: Path = REPO_ROOT,
    taxonomy_path: Path | None = None,
) -> ClassificationTaxonomy:
    """Load the active independent Sensitivity and FERPA tag taxonomy from YAML.

    Args:
        repo_root: Repository root directory used to resolve `ferpa_classification_tags.yaml`.
        taxonomy_path: Optional explicit taxonomy YAML path override.

    Returns:
        Loaded `ClassificationTaxonomy` (falling back to built-in defaults on error).
    """
    resolved = taxonomy_path or resolve_blueprint_path(DEFAULT_TAXONOMY_REL, repo_root)
    if not resolved.is_file():
        return _default_classification_taxonomy()
    # Parse YAML safely, degrading gracefully to defaults on I/O or syntax errors.
    try:
        raw = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return _default_classification_taxonomy()
    # Extract the top-level `taxonomy` mapping before parsing individual axes.
    tax = raw.get("taxonomy") if isinstance(raw, dict) else None
    if not isinstance(tax, dict):
        return _default_classification_taxonomy()

    def _parse_axis(entries: object) -> tuple[ClassificationTier, ...]:
        """Parse and sort a list of YAML classification tier entries for one taxonomy axis.

        Args:
            entries: Raw YAML list of tier mapping entries.

        Returns:
            Tuple of `ClassificationTier` instances ordered by `(level, tag)`.
        """
        if not isinstance(entries, list):
            return ()
        parsed: list[ClassificationTier] = []
        # Iterate with 1-based ordinal fallback index for entries without explicit `level`.
        for idx, item in enumerate(entries, start=1):
            if not isinstance(item, dict):
                continue
            # Require a non-empty canonical tag string for every tier entry.
            tag = str(item.get("tag") or "").strip()
            if not tag:
                continue
            # Normalize ordinal level and derive a compact pill label if omitted.
            lvl_raw = item.get("level", idx)
            lvl = int(lvl_raw) if isinstance(lvl_raw, int) else idx
            short_lbl = str(item.get("short_label") or "").strip() or _short_tier_label(tag)
            # Materialize the immutable tier record with identity and descriptive fields.
            parsed.append(
                ClassificationTier(
                    tag=tag,
                    level=lvl,
                    # Short pill label and human-readable tier description.
                    short_label=short_lbl,
                    description=str(item.get("description") or "").strip(),
                    # Regulatory basis and AI/BI eligibility flags.
                    legal_basis=str(item.get("legal_basis") or "").strip(),
                    ai_allowed=item.get("ai_allowed", False),
                    bi_self_service_allowed=item.get("bi_self_service_allowed", False),
                )
            )
        # Enforce deterministic ordinal ordering regardless of YAML list order.
        parsed.sort(key=lambda t: (t.level, t.tag))
        return tuple(parsed)

    # Parse both axes (supporting legacy `tiers` alias for `privacy_tiers`) and merge defaults.
    sens = _parse_axis(tax.get("sensitivity_levels"))
    priv = _parse_axis(tax.get("privacy_tiers") or tax.get("tiers"))
    defaults = _default_classification_taxonomy()
    return ClassificationTaxonomy(
        # Prefer YAML metadata labels while falling back cleanly to default labels.
        name=str(tax.get("name") or defaults.name).strip() or defaults.name,
        sensitivity_axis_label=str(tax.get("sensitivity_axis_label") or "Sensitivity").strip() or "Sensitivity",
        privacy_axis_label=str(tax.get("privacy_axis_label") or "FERPA").strip() or "FERPA",
        # Fall back per-axis if either tier list was omitted or empty in YAML.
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
        """Filter models by schema, sensitivity level, and dbt resource type.

        Args:
            schemas: Optional collection of schema names to include.
            sensitivities: Optional collection of sensitivity tier tags to include.
            resource_types: Allowed dbt resource types (default `{"model"}`).

        Returns:
            Filtered dictionary of `{fq_name: ModelGovernanceSpec}`.
        """
        out: dict[str, ModelGovernanceSpec] = {}
        for fq, spec in self.models.items():
            # Restrict to requested dbt resource types (for example model vs. snapshot).
            if spec.resource_type not in resource_types:
                continue
            # Apply optional schema allowlist before inspecting sensitivity tiers.
            if schemas is not None and spec.schema not in schemas:
                continue
            # Apply optional sensitivity allowlist before retaining the model spec.
            if sensitivities is not None and spec.sensitivity_level not in sensitivities:
                continue
            out[fq] = spec
        return out

    def get_bi_eligible_models(self) -> set[str]:
        """Return `schema.table` names eligible for the Certified BI DuckDB snapshot.

        Returns:
            Set of lowercase `schema.table` names permitted in BI self-service.
        """
        # Resolve active BI-allowed sensitivity tags and filter BI schemas.
        allowed = load_classification_taxonomy().bi_allowed_sensitivity_tags()
        return set(
            # Restrict to certified BI schemas and L1/L2 sensitivity tiers for Superset/EduAI.
            self.filter_models(
                schemas=BI_SCHEMAS,
                # Apply taxonomy BI sensitivity allowlist and restrict to models.
                sensitivities=allowed,
                resource_types=frozenset({"model"}),
            ).keys()
        )

    def _is_finance_restricted(self, spec: ModelGovernanceSpec) -> bool:
        """Identify finance-domain marts via declarative `meta.data_domain: finance` or optional `EDUOSS_FINANCE_DOMAIN_OWNERS`.

        Args:
            spec: Parsed `ModelGovernanceSpec` for a dbt model.

        Returns:
            `True` when the model belongs to the finance-restricted domain.
        """
        # Honor declarative `meta.data_domain: finance` tags from dbt schema contracts first.
        if spec.data_domain.strip().lower() == "finance":
            return True
        # Also honor optional campus-supplied finance steward overrides via environment variable.
        raw = os.getenv("EDUOSS_FINANCE_DOMAIN_OWNERS", "").strip()
        if raw:
            # Split comma-separated owner codes and check for membership.
            fin_owners = frozenset(v.strip() for v in raw.split(",") if v.strip())
            if spec.domain_owner in fin_owners:
                return True
        return False

    def get_college_scoped_models(self) -> dict[str, str]:
        """Dynamically discover BI/AI-eligible models accessible to College Deans and their RLS column.

        Returns:
            Mapping `{fq_name: rls_col}` where `rls_col` is `"college_code"`,
            `"entry_college_code"`, or `""` for institution-wide KPI views. Excludes finance-domain marts.
        """
        # Start with campus-wide executive enrollment KPIs when materialized.
        scoped: dict[str, str] = {}
        allowed = load_classification_taxonomy().bi_allowed_sensitivity_tags()
        if "main_semantic.sem_enrollment_kpis" in self.models:
            scoped["main_semantic.sem_enrollment_kpis"] = ""
        # Scan BI-eligible models sorted deterministically and exclude finance-restricted marts.
        for fq, spec in sorted(
            # Filter BI schemas to active taxonomy BI-eligible sensitivity tiers.
            self.filter_models(schemas=BI_SCHEMAS, sensitivities=allowed).items()
        ):
            # Exclude CFO_Budget finance marts from College Dean RLS access.
            if self._is_finance_restricted(spec):
                continue
            # Detect college-scoping column (`college_code` preferred over `entry_college_code`).
            col_names = set(spec.columns)
            if "college_code" in col_names:
                scoped[fq] = "college_code"
            # Fall back to `entry_college_code` for longitudinal retention/graduation marts.
            elif "entry_college_code" in col_names:
                scoped[fq] = "entry_college_code"
        # Return `{fq_name: rls_column}` mapping for College Dean row-level security.
        return scoped

    def get_finance_restricted_models(self) -> frozenset[str]:
        """Dynamically return Gold model names owned by `CFO_Budget` (restricted from Deans).

        Returns:
            Frozen set of `main_gold` model names stewarded by `CFO_Budget`.
        """
        return frozenset(
            spec.name
            for spec in self.filter_models(schemas=("main_gold",)).values()
            if self._is_finance_restricted(spec)
        )

    def get_openmetadata_model_meta(self, model_name: str) -> tuple[str, str, str, str, str] | None:
        """Resolve `(om_domain, owner, ferpa_tier, sensitivity_level, description)` from schema.yml.

        Args:
            model_name: Unqualified dbt model name to inspect.

        Returns:
            5-tuple `(om_domain, domain_owner, ferpa_tier, sensitivity_level, description)` or `None`.
        """
        # Map non-reporting steward owners to OpenMetadata domain names.
        owner_to_domain = {
            "Financial_Aid_Director": "Financial_Aid",
            "University_Registrar": "Student_Records",
        }
        # Match model by short name and infer OpenMetadata domain from schema/owner.
        for spec in self.models.values():
            if spec.name == model_name:
                # Classify Gold/Semantic models under Institutional_Reporting domain.
                om_domain = (
                    "Institutional_Reporting"
                    if spec.schema in ("main_gold", "main_semantic")
                    # Fall back to owner-mapped domain for Silver/Snapshots tables.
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
        """Return `(allowed_models, restricted_model_names)` for EduAI role-scoped SQL validation.

        Args:
            allowed_schemas: Schemas permitted inside the AI serving perimeter.
            allowed_sensitivities: Sensitivity tiers permitted for EduAI queries.

        Returns:
            Tuple `(allowed_models_map, restricted_short_names)`.
        """
        allowed: dict[str, str] = {}
        restricted: set[str] = set()
        for fq, spec in self.models.items():
            # Ignore snapshots and non-BI schemas outside EduAI's serving perimeter.
            if spec.resource_type != "model" or spec.schema not in allowed_schemas:
                continue
            # Admit L1/L2 models and record higher-sensitivity short names for fail-closed checks.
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
        """Return `{schema.table: (schema, sensitivity_level)}` eligible for `eduoss_duckdb_analyst`.

        Args:
            include_silver: Whether to include `main_silver` conformed tables.
            include_snapshots: Whether to include `main_snapshots` SCD2 history tables.
            include_l4_restricted: Whether to admit `L4_Restricted` tables.

        Returns:
            Mapping from `schema.table` to `(schema, sensitivity_level)`.
        """
        allowed_sens = set(
            load_classification_taxonomy().analyst_allowed_sensitivity_tags(
                include_highest=include_l4_restricted
            )
        )
        # Build effective schema set starting from certified BI schemas plus analyst layers.
        allowed_schemas = set(BI_SCHEMAS)
        if include_silver:
            allowed_schemas.add("main_silver")
        # Include frozen SCD2 snapshot schema when enabled by analyst policy.
        if include_snapshots:
            allowed_schemas.add("main_snapshots")

        # Collect models and snapshots whose schema and sensitivity pass the analyst policy.
        eligible: dict[str, tuple[str, str]] = {}
        for fq, spec in self.models.items():
            # Include both dbt models and SCD2 snapshots while skipping sources/tests.
            if spec.resource_type not in {"model", "snapshot"}:
                continue
            # Enforce schema boundary and sensitivity tier allowlist per table.
            if spec.schema not in allowed_schemas:
                continue
            # Record eligible schema and sensitivity pair for Analyst DuckDB export.
            if spec.sensitivity_level in allowed_sens:
                eligible[fq] = (spec.schema, spec.sensitivity_level)
        return eligible

    def models_by_layer(self) -> list[tuple[str, list[ModelGovernanceSpec]]]:
        """Return governed models and documented sources grouped in canonical Medallion layer order.

        Returns:
            Ordered list of `(layer_title, [ModelGovernanceSpec, ...])` tuples.
        """
        grouped: dict[str, list[ModelGovernanceSpec]] = {}
        for spec in (*self.models.values(), *self.sources.values()):
            # Skip unlayered nodes lacking a Cookbook Medallion section heading.
            if not spec.layer_title:
                continue
            grouped.setdefault(spec.layer_title, []).append(spec)
        # Emit non-empty layer groups in canonical architectural order without duplicates.
        ordered: list[tuple[str, list[ModelGovernanceSpec]]] = []
        seen: set[str] = set()
        for _, _, title, _ in DEFAULT_SCHEMA_SPECS:
            # Skip duplicate titles when multiple schema files share one catalog heading.
            if title in seen:
                continue
            seen.add(title)
            # Append populated layer sections while omitting layers without contracts.
            items = grouped.get(title, [])
            if items:
                ordered.append((title, items))
        return ordered


def _default_ferpa_for_sensitivity(sensitivity: str, *, manifest_default: bool = False) -> str:
    """Infer default FERPA tier tag from sensitivity level when omitted in contract metadata.

    Args:
        sensitivity: Sensitivity tier tag (e.g. `L1_Public`, `L2_Internal`).
        manifest_default: Whether inference applies to a compiled dbt `manifest.json` model.

    Returns:
        Default FERPA classification tier tag string.
    """
    tax = load_classification_taxonomy()
    rank = tax.rank_sensitivity(sensitivity)
    # Treat L2 internal aggregates in compiled manifests as de-identified suppressed.
    if rank <= 1:
        return tax.tag_for_level("privacy", 2) if manifest_default else tax.lowest_privacy_tag
    # Default BI-eligible internal models to suppressed aggregate privacy tier.
    if manifest_default and sensitivity in tax.bi_allowed_sensitivity_tags():
        return tax.tag_for_level("privacy", 2)
    return tax.highest_privacy_tag


def _default_sensitivity_for_schema(schema: str) -> str:
    """Infer default sensitivity tier tag from dbt target schema name.

    Args:
        schema: Target dbt warehouse schema name.

    Returns:
        Default sensitivity tier tag string (`L1_Public`, `L2_Internal`, or `L3_Confidential`).
    """
    tax = load_classification_taxonomy()
    if schema == "main_semantic":
        return tax.lowest_sensitivity_tag
    # Treat Silver conformed and Quarantine schemas as L3_Confidential by default.
    if "silver" in schema or "quarantine" in schema:
        return tax.tag_for_level("sensitivity", max(1, len(tax.sensitivity_levels) - 1))
    return tax.tag_for_level("sensitivity", min(2, len(tax.sensitivity_levels)))


def discover_quarantine_tables(con: Any) -> list[tuple[str, str]]:
    """Dynamically discover all quarantine tables across `main_quarantine`, `main_silver`, and `main_gold`.

    Args:
        con: Open DuckDB connection supporting `information_schema.tables` queries.

    Returns:
        Sorted list of `(table_schema, table_name)` tuples for every discovered quarantine table.
    """
    # Query DuckDB information_schema so newly added quarantine models are picked up automatically.
    rows = con.execute(
        """
        SELECT table_schema, table_name
        FROM information_schema.tables
        WHERE table_schema = 'main_quarantine'
           OR (table_schema IN ('main_silver', 'main_gold') AND LOWER(table_name) LIKE 'quarantine_%')
        ORDER BY table_schema, table_name
        """
    ).fetchall()
    # Normalize each catalog row to a plain `(schema, table)` string tuple.
    return [(str(r[0]), str(r[1])) for r in rows]


def _load_column_catalog(catalog_path: Path) -> dict[str, dict[str, Any]]:
    """Load lowercase-keyed column governance catalog entries from YAML.

    Args:
        catalog_path: Path to `column_governance_catalog.yaml`.

    Returns:
        Dictionary mapping lowercase column names to catalog metadata dicts.
    """
    if not catalog_path.is_file():
        return {}
    # Parse YAML and validate the top-level columns mapping before normalizing keys.
    raw = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
    cols = raw.get("columns") or {}
    if not isinstance(cols, dict):
        return {}
    # Normalize valid column catalog entries to lowercase keys.
    return {str(k).lower(): dict(v) for k, v in cols.items() if isinstance(v, dict)}


def _load_glossary(glossary_path: Path) -> tuple[str, str, str, tuple[GlossaryTermSpec, ...], dict[str, tuple[str, str]]]:
    """Load the higher-ed business glossary YAML and FQN tag parity index.

    Args:
        glossary_path: Path to `higher_ed_business_glossary.yaml`.

    Returns:
        Tuple `(glossary_name, committee, standard, terms_tuple, tag_fqn_map)`.
    """
    if not glossary_path.is_file():
        return "higher_ed_business_glossary", "", "", (), {}
    # Extract glossary header metadata and initialize term and FQN tag accumulators.
    doc = yaml.safe_load(glossary_path.read_text(encoding="utf-8")) or {}
    glossary = doc.get("glossary") or {}
    g_name = str(glossary.get("name") or "higher_ed_business_glossary")
    committee = str(glossary.get("domain_committee") or "")
    # Read stewardship standard text and prepare normalized term list and lookup map.
    standard = str(glossary.get("stewardship_standard") or "")
    terms: list[GlossaryTermSpec] = []
    tag_map: dict[str, tuple[str, str]] = {}
    for raw_t in glossary.get("terms") or []:
        # Skip malformed YAML entries lacking a required canonical term identifier.
        if not isinstance(raw_t, dict) or not raw_t.get("id"):
            continue
        tid = str(raw_t["id"])
        ferpa = str(raw_t.get("ferpa_tier") or "")
        # Record glossary-FQN classification tuple for downstream tag parity verification.
        sens = str(raw_t.get("sensitivity_level") or "")
        tag_map[f"{g_name}.{tid}"] = (ferpa, sens)
        terms.append(
            GlossaryTermSpec(
                # Populate core term identity, owner, and compliance classification fields.
                id=tid,
                name=str(raw_t.get("name") or tid),
                domain_owner=str(raw_t.get("domain_owner") or "admin"),
                ferpa_tier=ferpa,
                # Store sensitivity tier, snapshot rule, prose definition, and formula.
                sensitivity_level=sens,
                snapshot_rule=str(raw_t.get("snapshot_rule") or ""),
                definition=str(raw_t.get("definition") or ""),
                formula=str(raw_t.get("formula") or ""),
                # Capture linked dbt models and related glossary term references.
                dbt_models=tuple(str(m) for m in (raw_t.get("dbt_models") or [])),
                related_terms=tuple(str(r) for r in (raw_t.get("related_terms") or [])),
                # Normalize named metric variants with disambiguating grain rules.
                variants=tuple(
                    {"name": str(v.get("name") or ""), "rule": str(v.get("rule") or "")}
                    for v in (raw_t.get("variants") or [])
                    if isinstance(v, dict)
                ),
                # Capture external standards citations with name and endpoint URL.
                references=tuple(
                    {"name": str(r.get("name") or ""), "endpoint": str(r.get("endpoint") or "")}
                    for r in (raw_t.get("references") or [])
                    if isinstance(r, dict)
                ),
                # Preserve the original raw YAML mapping for downstream inspection.
                raw=dict(raw_t),
            )
        )
    # Return immutable tuple of glossary terms alongside the FQN tag lookup table.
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
    """Build an immutable `ColumnSpec` with monotonic catalog tag escalation.

    Args:
        col_name: Column name in the dbt contract or compiled manifest.
        explicit_desc: Explicit column prose description from dbt YAML/manifest.
        data_type: SQL column data type string.
        table_sens: Owning table baseline sensitivity tier.
        table_ferpa: Owning table baseline FERPA tier.
        owner: Owning table domain steward identifier.
        col_catalog: Lowercase column governance catalog lookup map.

    Returns:
        Populated `ColumnSpec` instance.
    """
    cname = col_name.lower()
    cat_entry = col_catalog.get(cname) or {}
    raw_tags = cat_entry.get("tags")
    tags = tuple(str(t) for t in raw_tags) if isinstance(raw_tags, list) else ()
    # Extract normalized privacy regime names and linked business glossary terms.
    raw_regimes = cat_entry.get("regimes")
    regimes = tuple(str(r).strip().lower() for r in raw_regimes) if isinstance(raw_regimes, list) else ()
    raw_g_terms = cat_entry.get("glossary_terms")
    g_terms = tuple(str(g) for g in raw_g_terms) if isinstance(raw_g_terms, list) else ()

    # Allow catalog tags to escalate sensitivity monotonically on L3/L4 tables.
    eff_sens = table_sens
    if table_sens in {"L3_Confidential", "L4_Restricted"}:
        for tag in tags:
            # Promote sensitivity only when a Sensitivity.<tier> tag exceeds current rank.
            if tag.startswith("Sensitivity.") and SENSITIVITY_RANK.get(tag.split(".", 1)[1], 0) > SENSITIVITY_RANK.get(eff_sens, 0):
                eff_sens = tag.split(".", 1)[1]

    # Allow catalog tags to escalate FERPA tier monotonically on T3/T4 tables.
    eff_ferpa = table_ferpa
    if table_ferpa in {"T3_Directory_Info", "T4_FERPA_Record"}:
        for tag in tags:
            # Promote FERPA tier only when a FERPA.<tier> tag exceeds current rank.
            if tag.startswith("FERPA.") and FERPA_RANK.get(tag.split(".", 1)[1], 0) > FERPA_RANK.get(eff_ferpa, 0):
                eff_ferpa = tag.split(".", 1)[1]

    # Prefer explicit dbt column descriptions over fallback catalog descriptions.
    desc = explicit_desc.strip() or str(cat_entry.get("description") or "").strip()
    return ColumnSpec(
        # Assemble immutable column governance record with resolved classification tiers.
        name=cname,
        description=desc,
        data_type=data_type or "VARCHAR",
        sensitivity_level=eff_sens,
        # Attach effective FERPA tier, privacy regimes, and classification tags.
        ferpa_tier=eff_ferpa,
        privacy_regimes=regimes,
        tags=tags,
        # Bind linked glossary term slugs and responsible Domain Owner.
        glossary_terms=g_terms,
        domain_owner=owner,
    )


def _extract_yaml_primary_key(mod: dict[str, Any]) -> tuple[str, ...]:
    """Infer primary key columns from dbt model YAML meta, model tests, or column unique tests.

    Args:
        mod: Parsed dbt YAML model dictionary entry.

    Returns:
        Tuple of primary key column names, or empty tuple if none declared.
    """
    meta_pk = (mod.get("meta") or {}).get("primary_key")
    if isinstance(meta_pk, list) and meta_pk:
        return tuple(str(c) for c in meta_pk)
    # Fall back to model-level `unique_combination_of_columns` data_tests declarations.
    for test_entry in mod.get("data_tests") or mod.get("tests") or []:
        if isinstance(test_entry, dict):
            spec = test_entry.get("dbt_utils.unique_combination_of_columns") or test_entry.get(
                "unique_combination_of_columns"
            )
            # Extract composite key column list across both dbt v1.x and v1.10+ `arguments` syntax.
            if isinstance(spec, dict):
                cols = spec.get("combination_of_columns") or (spec.get("arguments") or {}).get("combination_of_columns")
                if isinstance(cols, list) and cols:
                    return tuple(str(c) for c in cols)
    # Finally, infer a single-column primary key from the first column carrying a `unique` test.
    for col in mod.get("columns") or []:
        if not isinstance(col, dict) or not col.get("name"):
            continue
        # Scan column data_tests for either bare `'unique'` or mapping `{'unique': ...}`.
        for t in col.get("data_tests") or col.get("tests") or []:
            if t == "unique" or (isinstance(t, dict) and "unique" in t):
                return (str(col["name"]),)
    # Return empty tuple when the model YAML declares no unique key constraint.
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
    """Load canonical governance manifest across dbt contracts, glossary, and column catalog.

    Args:
        repo_root: Repository root directory.
        manifest_path: Optional override path to compiled dbt `manifest.json`.
        analytics_dir: Optional override path to the `university_analytics` dbt project.
        catalog_path: Optional override path to `column_governance_catalog.yaml`.
        glossary_path: Optional override path to `higher_ed_business_glossary.yaml`.
        prefer_manifest: Whether to overlay compiled `target/manifest.json` when present.

    Returns:
        Unified `GovernanceManifest` snapshot across models, sources, glossary, and PII sets.
    """
    eff_analytics = analytics_dir if analytics_dir is not None else repo_root / "02-elt-and-orchestration" / "university_analytics"
    eff_manifest = manifest_path if manifest_path is not None else eff_analytics / "target" / "manifest.json"
    # Resolve blueprint-overridable column governance catalog YAML path.
    eff_catalog = (
        catalog_path
        if catalog_path is not None
        else resolve_blueprint_path(DEFAULT_COLUMN_CATALOG_REL, repo_root)
    )
    # Resolve blueprint-overridable Business Glossary YAML path.
    eff_glossary = (
        glossary_path
        if glossary_path is not None
        else resolve_blueprint_path(DEFAULT_GLOSSARY_REL, repo_root)
    )

    # Load column catalog and glossary YAML definitions before scanning dbt contracts.
    col_catalog = _load_column_catalog(eff_catalog)
    g_name, committee, standard, g_terms, g_tag_map = _load_glossary(eff_glossary)

    # Initialize accumulators for governed models, documented sources, and layer titles.
    models: dict[str, ModelGovernanceSpec] = {}
    sources: dict[str, ModelGovernanceSpec] = {}
    layer_by_model: dict[str, str] = {}

    # 1. Read dbt schema.yml contracts first so all models/sources exist even before dbt compile
    for default_schema, default_sens, layer_title, rel_yml in DEFAULT_SCHEMA_SPECS:
        yml_path = eff_analytics / rel_yml
        if not yml_path.is_file():
            continue
        # Parse each schema.yml document and extract declared dbt models.
        doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
        for mod in doc.get("models") or []:
            if not isinstance(mod, dict) or not mod.get("name"):
                continue
            # Resolve model-level sensitivity, FERPA tier, owner, and glossary bindings.
            mname = str(mod["name"])
            meta = mod.get("meta") or {}
            sens = str(meta.get("sensitivity_level") or default_sens)
            ferpa = str(meta.get("ferpa_tier") or _default_ferpa_for_sensitivity(sens))
            # Index the model's Medallion layer title and normalize its column specs.
            owner = str(meta.get("domain_owner") or "admin")
            m_terms = tuple(str(t) for t in (meta.get("glossary_terms") or []))
            fq = f"{default_schema}.{mname}".lower()
            layer_by_model[mname.lower()] = layer_title
            # Build column governance specs for every column documented on this model.
            cols: dict[str, ColumnSpec] = {}
            for col in mod.get("columns") or []:
                if not isinstance(col, dict) or not col.get("name"):
                    continue
                # Merge dbt column metadata with centralized column catalog privacy regimes.
                cspec = _build_column_spec(
                    str(col["name"]),
                    explicit_desc=str(col.get("description") or ""),
                    data_type=str(col.get("data_type") or "VARCHAR"),
                    # Pass parent table classifications and catalog for monotonic escalation.
                    table_sens=sens,
                    table_ferpa=ferpa,
                    owner=owner,
                    col_catalog=col_catalog,
                )
                # Store normalized column spec keyed by lowercase column name.
                cols[cspec.name] = cspec
            # Register normalized model governance spec keyed by lowercase schema.table.
            models[fq] = ModelGovernanceSpec(
                schema=default_schema,
                name=mname,
                fq_name=fq,
                # Record dbt resource type, catalog layer heading, and prose description.
                resource_type="model",
                layer_title=layer_title,
                description=str(mod.get("description") or ""),
                sensitivity_level=sens,
                # Attach FERPA tier, domain steward, glossary terms, and column map.
                ferpa_tier=ferpa,
                domain_owner=owner,
                glossary_terms=m_terms,
                # Store parsed column specs alongside inferred YAML primary key grain.
                columns=cols,
                primary_key=_extract_yaml_primary_key(mod),
                data_domain=str(meta.get("data_domain") or ""),
            )

        # Parse documented dbt source tables from the same schema.yml contract.
        for src in doc.get("sources") or []:
            # Ignore malformed source blocks before iterating over declared tables.
            if not isinstance(src, dict):
                continue
            src_name = str(src.get("name") or "source")
            for tbl in src.get("tables") or []:
                # Skip malformed source table entries lacking a table name.
                if not isinstance(tbl, dict) or not tbl.get("name"):
                    continue
                tname = f"{src_name}.{tbl['name']}"
                meta = tbl.get("meta") or {}
                # Resolve source table sensitivity, FERPA tier, and steward defaults.
                sens = str(meta.get("sensitivity_level") or default_sens)
                ferpa = str(meta.get("ferpa_tier") or _default_ferpa_for_sensitivity(sens))
                owner = str(meta.get("domain_owner") or "admin")
                fq = tname.lower()
                # Build governed column specs for documented raw source table columns.
                cols = {}
                for col in tbl.get("columns") or []:
                    if not isinstance(col, dict) or not col.get("name"):
                        continue
                    # Combine source column description with centralized catalog privacy tags.
                    cspec = _build_column_spec(
                        str(col["name"]),
                        explicit_desc=str(col.get("description") or ""),
                        data_type=str(col.get("data_type") or "VARCHAR"),
                        # Propagate source table sensitivity and FERPA tier into column spec.
                        table_sens=sens,
                        table_ferpa=ferpa,
                        owner=owner,
                        col_catalog=col_catalog,
                    )
                    # Store normalized source column spec keyed by lowercase column name.
                    cols[cspec.name] = cspec
                # Store normalized source table spec for Medallion catalog rendering.
                sources[fq] = ModelGovernanceSpec(
                    schema=src_name,
                    name=tname,
                    fq_name=fq,
                    # Record source resource type, catalog layer heading, and description.
                    resource_type="source",
                    layer_title=layer_title,
                    description=str(tbl.get("description") or ""),
                    sensitivity_level=sens,
                    # Attach FERPA tier, steward owner, empty glossary list, and column map.
                    ferpa_tier=ferpa,
                    domain_owner=owner,
                    glossary_terms=(),
                    columns=cols,
                )

    # 2. Overlay compiled dbt manifest.json when available (authoritative schema/alias/meta/columns)
    manifest_loaded = False
    manifest: dict[str, Any] | None = None
    if prefer_manifest and eff_manifest.is_file():
        # Parse compiled manifest.json safely; fall back to YAML contracts on corruption.
        try:
            parsed = json.loads(eff_manifest.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                manifest = parsed
                # Record that compiled dbt manifest metadata was successfully loaded.
                manifest_loaded = True
        except (OSError, json.JSONDecodeError):
            # Fall back to YAML schema contracts if dbt is mid-write on manifest.json.
            manifest = None
    if manifest is not None:
        # Index compiled dbt nodes and test metadata to infer primary keys accurately.
        manifest_nodes = manifest.get("nodes") or {}
        inferred_manifest_pks: dict[str, tuple[str, ...]] = {}
        uid_to_fq: dict[str, str] = {}
        # Index compiled model/snapshot unique IDs to normalized `schema.alias` keys.
        for uid, node in manifest_nodes.items():
            # Include only dbt models and snapshots in the catalog index.
            if not isinstance(node, dict) or node.get("resource_type") not in {"model", "snapshot"}:
                continue
            # Normalize physical schema and alias to lowercase `schema.table` lookup key.
            schema = str(node.get("schema") or "main")
            tname = str(node.get("alias") or node["name"])
            uid_to_fq[str(uid)] = f"{schema}.{tname}".lower()
        # Walk compiled dbt test nodes to infer unique / composite primary keys per model.
        for node in manifest_nodes.values():
            if not isinstance(node, dict) or node.get("resource_type") != "test":
                continue
            # Resolve the target model attached to this test node and skip if already inferred.
            attached = str(node.get("attached_node") or "")
            target_fq = uid_to_fq.get(attached, "")
            if not target_fq or target_fq in inferred_manifest_pks:
                continue
            # Extract compiled test name and keyword arguments from test_metadata.
            tmeta = node.get("test_metadata") or {}
            tname = str(tmeta.get("name") or "")
            kwargs = tmeta.get("kwargs") or {}
            # Record single-column `unique` or composite `unique_combination_of_columns` PKs.
            if tname == "unique" and kwargs.get("column_name"):
                inferred_manifest_pks[target_fq] = (str(kwargs["column_name"]),)
            elif tname == "unique_combination_of_columns" and isinstance(kwargs.get("combination_of_columns"), list):
                inferred_manifest_pks[target_fq] = tuple(str(c) for c in kwargs["combination_of_columns"])

        # Overlay compiled dbt models and snapshots onto YAML governance metadata.
        for node in manifest_nodes.values():
            res_type = str(node.get("resource_type") or "")
            if res_type not in {"model", "snapshot"}:
                continue
            # Resolve physical schema and alias, then look up any prior YAML contract entry.
            schema = str(node.get("schema") or "main")
            tname = str(node.get("alias") or node["name"])
            fq = f"{schema}.{tname}".lower()
            existing = models.get(fq)
            # Extract node-level meta tags with fallback to YAML contract and schema defaults.
            meta = node.get("meta") or (node.get("config") or {}).get("meta") or {}
            sens = str(
                meta.get("sensitivity_level")
                or (existing.sensitivity_level if existing else _default_sensitivity_for_schema(schema))
            )
            # Derive effective FERPA tier using compiled manifest defaults when unspecified.
            ferpa = str(
                meta.get("ferpa_tier")
                or (existing.ferpa_tier if existing else _default_ferpa_for_sensitivity(sens, manifest_default=True))
            )
            # Inherit domain owner, glossary terms, and column specs from YAML before overlay.
            owner = str(meta.get("domain_owner") or (existing.domain_owner if existing else "admin"))
            m_terms = tuple(str(t) for t in (meta.get("glossary_terms") or (existing.glossary_terms if existing else ())))
            # Prefer explicit meta.primary_key, then manifest-inferred PK tests, then YAML PK.
            meta_pk = meta.get("primary_key")
            eff_pk = (
                # Use explicit YAML/model `meta.primary_key` list when present and non-empty.
                tuple(str(c) for c in meta_pk)
                if isinstance(meta_pk, list) and meta_pk
                else (
                    # Fall back to compiled manifest unique tests or YAML-inferred key.
                    inferred_manifest_pks.get(fq)
                    or (existing.primary_key if existing else ())
                )
            )
            # Start from YAML columns so compiled metadata overlays without dropping descriptions.
            merged_cols = dict(existing.columns) if existing else {}
            for cname, cmeta in (node.get("columns") or {}).items():
                # Skip non-mapping column metadata entries from custom dbt plugins.
                if not isinstance(cmeta, dict):
                    continue
                cspec = _build_column_spec(
                    str(cname),
                    # Pass compiled column description, SQL type, and effective table tiers.
                    explicit_desc=str(cmeta.get("description") or ""),
                    data_type=str(cmeta.get("data_type") or "VARCHAR"),
                    table_sens=sens,
                    table_ferpa=ferpa,
                    # Bind steward owner and column catalog for unified privacy flag lookup.
                    owner=owner,
                    col_catalog=col_catalog,
                )
                merged_cols[cspec.name] = cspec
            # Upsert authoritative compiled model/snapshot spec into the manifest index.
            models[fq] = ModelGovernanceSpec(
                schema=schema,
                name=tname,
                fq_name=fq,
                # Preserve resource type, Medallion layer title, description, and sensitivity.
                resource_type=res_type,
                layer_title=layer_by_model.get(tname.lower(), existing.layer_title if existing else ""),
                description=str(node.get("description") or (existing.description if existing else "")),
                sensitivity_level=sens,
                # Store final FERPA tier, domain steward, glossary links, and merged columns.
                ferpa_tier=ferpa,
                domain_owner=owner,
                glossary_terms=m_terms,
                # Attach merged column catalog and authoritative primary key tuple.
                columns=merged_cols,
                primary_key=eff_pk,
                data_domain=str(meta.get("data_domain") or (existing.data_domain if existing else "")),
            )

    # 3. Build flat column descriptions & direct PII blocklist (excluding analytical quasi-identifiers)
    col_descriptions: dict[str, str] = {}
    catalog_direct_pii: set[str] = set()
    for cname, entry in col_catalog.items():
        # Collect non-empty column descriptions for Superset dataset tooltip hydration.
        desc = str(entry.get("description") or "").strip()
        if desc:
            col_descriptions[cname] = desc
        # Add catalog PII columns to the direct-PII denylist unless explicitly quasi-identifiers.
        raw_regimes = entry.get("regimes")
        regimes = {str(r).strip().lower() for r in raw_regimes} if isinstance(raw_regimes, list) else set()
        if "pii" in regimes and cname not in QUASI_IDENTIFIER_COLUMNS:
            catalog_direct_pii.add(cname)

    # Assemble immutable GovernanceManifest snapshot returned to all downstream consumers.
    return GovernanceManifest(
        models=models,
        sources=sources,
        glossary_name=g_name,
        # Attach glossary committee metadata, parsed terms, and FQN classification map.
        glossary_domain_committee=committee,
        glossary_stewardship_standard=standard,
        glossary_terms=g_terms,
        glossary_tag_map=g_tag_map,
        # Attach column catalog, Superset descriptions, and PII denylist sets.
        column_catalog=col_catalog,
        column_descriptions=col_descriptions,
        direct_pii_columns=BASELINE_DIRECT_PII_COLUMNS | frozenset(catalog_direct_pii),
        # Preserve quasi-identifiers list and compiled manifest load status flag.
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
    """Resolve a configurable domain owner from explicit input, env override, or GovernanceManifest.

    Never hardcodes institutional steward team names in runtime code; returns `""` when unconfigured.

    Args:
        table_name: Optional table or `schema.table` name to look up in `GovernanceManifest`.
        explicit_owner: Explicit steward override string taking highest priority.
        env_var: Environment variable name checked before `EDUOSS_DEFAULT_DOMAIN_OWNER`.
        repo_root: Repository root directory for loading `GovernanceManifest`.

    Returns:
        Resolved domain owner string, or `""` when unconfigured.
    """
    # Return explicit caller-supplied owner immediately when non-empty.
    if explicit_owner.strip():
        return explicit_owner.strip()
    # Fall back to configured domain-owner environment variable overrides.
    for key in (env_var, "EDUOSS_DEFAULT_DOMAIN_OWNER"):
        if key:
            # Return the first non-empty domain owner environment variable.
            env_val = os.getenv(key, "").strip()
            if env_val:
                return env_val
    # Look up steward metadata from dbt schema contracts when a table name is given.
    clean_tbl = table_name.strip().split(".")[-1]
    if clean_tbl:
        gov = load_governance_manifest(repo_root=repo_root, prefer_manifest=False)
        for spec in gov.models.values():
            # Return configured domain owner when the model name matches.
            if spec.name == clean_tbl and spec.domain_owner:
                return spec.domain_owner
    # Return empty string when no owner is configured anywhere in env or contracts.
    return ""


def resolve_owner_for_sql(sql: str, *, repo_root: Path = REPO_ROOT) -> str:
    """Resolve the owning Domain Steward for tables referenced in `sql` via `sqlglot` + `GovernanceManifest`.

    Args:
        sql: Candidate SQL query text to inspect for governed table references.
        repo_root: Repository root directory containing dbt model governance contracts.

    Returns:
        Owning domain steward identifier, or `"admin"` when no governed table owner matches.
    """
    import sqlglot
    from sqlglot import errors as sqlglot_errors
    from sqlglot import exp

    # Load model governance metadata keyed by lowercase short table name.
    gov = load_governance_manifest(repo_root=repo_root)
    by_short_name = {spec.name.lower(): spec for spec in gov.models.values()}
    try:
        # Parse the query AST with sqlglot to extract referenced tables accurately.
        parsed = sqlglot.parse_one(sql, read="duckdb")
        for tbl in parsed.find_all(exp.Table):
            # Look up each referenced short table name in the governance manifest.
            tname = (tbl.name or "").strip().lower()
            spec = by_short_name.get(tname)
            # Return immediately on the first governed table declaring a domain steward.
            if spec and spec.domain_owner:
                return spec.domain_owner
    except sqlglot_errors.SqlglotError:
        # Fall back to case-insensitive substring matching when SQL is partial or non-DuckDB.
        s_low = sql.lower()
        # Return the first governed table owner whose model name appears in the SQL text.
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
    """Resolve `(sensitivity_tag, privacy_tag)` from explicit values, GovernanceManifest, or taxonomy.

    Args:
        table_name: Optional table or `schema.table` name to look up in `GovernanceManifest`.
        explicit_sensitivity: Explicit sensitivity tier override if already known.
        explicit_ferpa: Explicit FERPA privacy tier override if already known.
        default_sensitivity_rank: Ordinal fallback level on the sensitivity axis.
        default_privacy_rank: Ordinal fallback level on the FERPA privacy axis.
        repo_root: Repository root directory for loading manifest and taxonomy YAML.

    Returns:
        Tuple `(sensitivity_tag, privacy_tag)`.
    """
    # Normalize explicit caller overrides and look up table-level tags if either is blank.
    sens = explicit_sensitivity.strip()
    priv = explicit_ferpa.strip()
    clean_tbl = table_name.strip().split(".")[-1]
    # Query governance manifest only when a table name is given and a tag is still missing.
    if clean_tbl and (not sens or not priv):
        # Load YAML governance contracts (skipping compiled manifest) to resolve table tags.
        gov = load_governance_manifest(repo_root=repo_root, prefer_manifest=False)
        for spec in gov.models.values():
            if spec.name == clean_tbl:
                # Fill missing sensitivity tag from the matching model governance contract.
                if not sens and spec.sensitivity_level:
                    sens = spec.sensitivity_level
                # Fill missing FERPA tag from the matching model governance contract.
                if not priv and spec.ferpa_tier:
                    priv = spec.ferpa_tier
                break
    # Fall back to configured taxonomy ordinal defaults for any still-unresolved axis.
    if not sens or not priv:
        tax = load_classification_taxonomy(repo_root=repo_root)
        # Resolve default sensitivity tag when still unset.
        if not sens:
            sens = tax.tag_for_level("sensitivity", default_sensitivity_rank)
        # Resolve default privacy tag from taxonomy when still unset.
        if not priv:
            priv = tax.tag_for_level("privacy", default_privacy_rank)
    return sens, priv


