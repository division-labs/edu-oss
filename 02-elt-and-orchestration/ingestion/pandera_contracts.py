"""Dynamic Pandera DataFrame schema compiler backed by canonical YAML and GovernanceManifest.

Compiles `pandera.pandas.DataFrameSchema` contracts on demand from:
  - `contracts/canonical_entities.yaml` via `contract_registry.py`
  - `modules/public-collector/public_collector/contracts.py` (`PUBLIC_SOURCE_SCHEMAS`)
  - `scripts/governance_manifest.py` (dynamic `direct_pii_columns` zero-PII enforcement)

Zero column definitions are duplicated in Python.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pandas as pd
import pandera.pandas as pa_df
import pyarrow as pa

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT, REPO_ROOT / "02-elt-and-orchestration" / "ingestion", REPO_ROOT / "modules" / "public-collector"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from contract_registry import CanonicalEntitySpec, load_canonical_entities
from public_collector.contracts import PublicCollectorConfig
from public_collector.sources import ALL_PUBLIC_SOURCES
from scripts.governance_manifest import load_governance_manifest


def _sql_type_to_pandera_dtype(sql_type: str) -> object | None:
    """Map canonical SQL types from `canonical_entities.yaml` to Pandera dtype validators."""
    norm = sql_type.strip().lower()
    if norm in {"boolean", "bool"}:
        return bool
    if norm.startswith(("smallint", "integer", "int", "bigint")):
        return int
    if norm.startswith(("double", "float", "real", "numeric", "decimal")):
        return float
    if norm.startswith(("varchar", "character varying", "text", "char")):
        return str
    return None


def compile_canonical_entity_schema(
    entity_name: str,
    *,
    strict_columns: bool = False,
) -> pa_df.DataFrameSchema:
    """Compile a `pandera.DataFrameSchema` dynamically from `contracts/canonical_entities.yaml`."""
    registry = load_canonical_entities()
    spec: CanonicalEntitySpec | None = registry.get_entity(entity_name)
    if spec is None:
        raise KeyError(f"Unknown canonical Bronze entity {entity_name!r} in canonical_entities.yaml.")

    pk_cols = {c.lower() for c in spec.primary_key}
    columns: dict[str, pa_df.Column] = {}
    for col in spec.columns:
        is_pk = col.name.lower() in pk_cols
        nullable = False if is_pk else bool(col.nullable)
        dtype = _sql_type_to_pandera_dtype(col.sql_type)
        columns[col.name] = pa_df.Column(
            dtype=dtype,
            nullable=nullable,
            required=is_pk or not nullable,
            coerce=dtype in {int, float, bool},
        )
    return pa_df.DataFrameSchema(columns=columns, strict=strict_columns, coerce=False)


def compile_public_source_schema(table_name: str) -> pa_df.DataFrameSchema:
    """Compile a `pandera.DataFrameSchema` dynamically from `public_collector.sources.ALL_PUBLIC_SOURCES`."""
    cfg = PublicCollectorConfig(mode="cached")
    target = table_name.strip().lower()
    arrow_schema = None
    for src in ALL_PUBLIC_SOURCES:
        for tname, rows_or_tbl in src.cached_tables(cfg).items():
            if tname.lower() == target or src.spec(cfg).source_id.lower() == target:
                arrow_tbl = pa.Table.from_pylist(list(rows_or_tbl))
                arrow_schema = arrow_tbl.schema
                break
        if arrow_schema is not None:
            break
    if arrow_schema is None:
        raise KeyError(f"Unknown public collector source or table {table_name!r}.")

    direct_pii = load_governance_manifest(prefer_manifest=False).direct_pii_columns
    columns: dict[str, pa_df.Column] = {}
    for field in arrow_schema:
        t_str = str(field.type).lower()
        dtype: object | None = None
        if "int" in t_str:
            dtype = int
        elif "double" in t_str or "float" in t_str or "decimal" in t_str:
            dtype = float
        elif "bool" in t_str:
            dtype = bool
        elif "string" in t_str or "utf8" in t_str:
            dtype = str
        columns[field.name] = pa_df.Column(
            dtype=dtype,
            nullable=bool(field.nullable),
            required=True,
            coerce=dtype in {int, float, bool},
        )
    return pa_df.DataFrameSchema(
        columns=columns,
        checks=[
            pa_df.Check(
                lambda frame: not bool(direct_pii.intersection({str(c).strip().lower() for c in frame.columns})),
                name="l1_public_zero_direct_pii",
                error="L1_Public datasets must never contain direct PII columns.",
            )
        ],
        strict=False,
    )


def build_ml_feature_schema(
    required_columns: Sequence[str],
    *,
    bounds: Mapping[str, tuple[float | None, float | None]] | None = None,
    forbid_direct_pii: bool = True,
) -> pa_df.DataFrameSchema:
    """Build a Pandera contract enforcing required ML columns, numeric bounds, and zero direct PII."""
    direct_pii = load_governance_manifest(prefer_manifest=False).direct_pii_columns if forbid_direct_pii else frozenset()
    bounds_map = bounds or {}
    columns: dict[str, pa_df.Column] = {}
    for col in required_columns:
        checks: list[pa_df.Check] = []
        if col in bounds_map:
            lo, hi = bounds_map[col]
            if lo is not None:
                checks.append(pa_df.Check.greater_than_or_equal_to(lo))
            if hi is not None:
                checks.append(pa_df.Check.less_than_or_equal_to(hi))
        columns[col] = pa_df.Column(nullable=True, required=True, checks=checks)

    df_checks: list[pa_df.Check] = []
    if forbid_direct_pii and direct_pii:
        df_checks.append(
            pa_df.Check(
                lambda frame: not bool(direct_pii.intersection({str(c).strip().lower() for c in frame.columns})),
                name="zero_direct_pii_columns",
                error="Direct PII columns are forbidden in ML feature handoffs.",
            )
        )
    return pa_df.DataFrameSchema(columns=columns, checks=df_checks, strict=False)


def validate_ml_feature_dataframe(
    df: pd.DataFrame,
    *,
    required_columns: Sequence[str],
    bounds: Mapping[str, tuple[float | None, float | None]] | None = None,
    forbid_direct_pii: bool = True,
) -> pd.DataFrame:
    """Validate an ML feature DataFrame against Pandera column, bound, and zero-PII checks."""
    schema = build_ml_feature_schema(
        required_columns,
        bounds=bounds,
        forbid_direct_pii=forbid_direct_pii,
    )
    return schema.validate(df)


def build_daily_retention_scores_schema() -> pa_df.DataFrameSchema:
    """Pandera contract for append-only `fct_student_retention_daily_scores` Parquet partitions."""
    direct_pii = load_governance_manifest(prefer_manifest=False).direct_pii_columns
    return pa_df.DataFrameSchema(
        columns={
            "score_date": pa_df.Column(str, nullable=False),
            "term_code": pa_df.Column(str, nullable=False),
            "days_into_term": pa_df.Column(int, nullable=False, coerce=True),
            "stage_key": pa_df.Column(str, nullable=False, checks=pa_df.Check.isin(["adm", "cen", "mid", "eot"])),
            "student_key": pa_df.Column(str, nullable=False),
            "predicted_attrition_prob": pa_df.Column(
                float,
                nullable=False,
                coerce=True,
                checks=[pa_df.Check.greater_than_or_equal_to(0.0), pa_df.Check.less_than_or_equal_to(1.0)],
            ),
            "prob_delta_7d": pa_df.Column(float, nullable=True, coerce=True),
            "risk_tier": pa_df.Column(str, nullable=False, checks=pa_df.Check.isin(["LOW", "MODERATE", "HIGH"])),
            "top_shap_drivers": pa_df.Column(str, nullable=False),
            "model_version": pa_df.Column(str, nullable=False),
        },
        checks=[
            pa_df.Check(
                lambda frame: not bool(direct_pii.intersection({str(c).strip().lower() for c in frame.columns})),
                name="zero_direct_pii_columns",
                error="Direct PII columns are forbidden in daily retention risk partitions.",
            )
        ],
        strict=False,
    )
