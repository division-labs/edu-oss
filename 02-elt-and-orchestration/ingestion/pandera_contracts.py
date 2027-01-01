"""Dynamic Pandera DataFrame schema compiler backed by canonical YAML and GovernanceManifest.

Compiles `pandera.pandas.DataFrameSchema` contracts on demand from:
  - `contracts/canonical_entities.yaml` via `contract_registry.py`
  - `modules/public-collector/public_collector/contracts.py` (`PUBLIC_SOURCE_SCHEMAS`)
  - `eduoss/contracts/governance.py` (dynamic `direct_pii_columns` zero-PII enforcement)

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
from eduoss.contracts.governance import load_governance_manifest


def _sql_type_to_pandera_dtype(sql_type: str) -> object | None:
    """Map canonical SQL types from ``canonical_entities.yaml`` to Pandera dtypes.

    Args:
        sql_type: SQL column type declaration string.

    Returns:
        Corresponding Python primitive type for Pandera validation, or ``None``
        when no strict primitive mapping applies.
    """
    # Normalize type declaration and match boolean/integer families.
    norm = sql_type.strip().lower()
    if norm in {"boolean", "bool"}:
        return bool
    # Map integer SQL types to Python int.
    if norm.startswith(("smallint", "integer", "int", "bigint")):
        return int
    # Match floating-point SQL types to Python float.
    if norm.startswith(("double", "float", "real", "numeric", "decimal")):
        return float
    # Map string/text SQL types to Python str and fall back to None.
    if norm.startswith(("varchar", "character varying", "text", "char")):
        return str
    return None


def compile_canonical_entity_schema(
    entity_name: str,
    *,
    strict_columns: bool = False,
) -> pa_df.DataFrameSchema:
    """Compile a ``pandera.DataFrameSchema`` from ``canonical_entities.yaml``.

    Args:
        entity_name: Canonical entity name registered in ``canonical_entities.yaml``.
        strict_columns: Whether to reject DataFrames containing undeclared columns.

    Returns:
        Compiled ``pandera.DataFrameSchema`` for the requested Bronze entity.
    """
    registry = load_canonical_entities()
    spec: CanonicalEntitySpec | None = registry.get_entity(entity_name)
    if spec is None:
        raise KeyError(f"Unknown canonical Bronze entity {entity_name!r} in canonical_entities.yaml.")

    # Enforce non-null constraints on primary key columns and preserve YAML nullability.
    pk_cols = {c.lower() for c in spec.primary_key}
    columns: dict[str, pa_df.Column] = {}
    for col in spec.columns:
        is_pk = col.name.lower() in pk_cols
        # Primary keys are always required and non-nullable.
        nullable = False if is_pk else bool(col.nullable)
        # Coerce primitive numeric/boolean columns to tolerate stringified CSV inputs.
        dtype = _sql_type_to_pandera_dtype(col.sql_type)
        columns[col.name] = pa_df.Column(
            dtype=dtype,
            # Require PK or non-nullable fields and coerce primitives.
            nullable=nullable,
            required=is_pk or not nullable,
            coerce=dtype in {int, float, bool},
        )
    return pa_df.DataFrameSchema(columns=columns, strict=strict_columns, coerce=False)


def compile_public_source_schema(table_name: str) -> pa_df.DataFrameSchema:
    """Compile a ``pandera.DataFrameSchema`` from public collector sources.

    Args:
        table_name: Public collector table name or ``source_id`` to inspect.

    Returns:
        Compiled ``pandera.DataFrameSchema`` enforcing L1_Public column types and
        zero direct PII.
    """
    # Inspect cached fixture tables across all registered public collector sources.
    cfg = PublicCollectorConfig(mode="cached")
    target = table_name.strip().lower()
    arrow_schema = None
    # Search each public enrichment source for a matching table or source_id.
    for src in ALL_PUBLIC_SOURCES:
        for tname, rows_or_tbl in src.cached_tables(cfg).items():
            # Match either the concrete table name or the parent source identifier.
            if tname.lower() == target or src.spec(cfg).source_id.lower() == target:
                # Infer Arrow schema from cached fixture rows.
                arrow_tbl = pa.Table.from_pylist(list(rows_or_tbl))
                arrow_schema = arrow_tbl.schema
                break
        # Stop scanning once the target schema has been resolved.
        if arrow_schema is not None:
            break
    if arrow_schema is None:
        raise KeyError(f"Unknown public collector source or table {table_name!r}.")

    # Load direct PII identifiers so public schemas enforce zero-PII guarantees.
    direct_pii = load_governance_manifest(prefer_manifest=False).direct_pii_columns
    columns: dict[str, pa_df.Column] = {}
    for field in arrow_schema:
        # Map inferred PyArrow integer and floating-point field types to Python primitives.
        t_str = str(field.type).lower()
        dtype: object | None = None
        if "int" in t_str:
            dtype = int
        # Map float/decimal types next.
        elif "double" in t_str or "float" in t_str or "decimal" in t_str:
            dtype = float
        elif "bool" in t_str:
            dtype = bool
        # Map string/UTF-8 types to Python str.
        elif "string" in t_str or "utf8" in t_str:
            dtype = str
        # Require all declared public fields with coercion on numeric/boolean dtypes.
        columns[field.name] = pa_df.Column(
            dtype=dtype,
            # Preserve nullability from Arrow field and require field presence.
            nullable=bool(field.nullable),
            required=True,
            coerce=dtype in {int, float, bool},
        )
    # Attach DataFrame-level check banning any direct PII column names in L1_Public outputs.
    return pa_df.DataFrameSchema(
        columns=columns,
        checks=[
            pa_df.Check(
                # Verify intersection of DataFrame columns and direct PII set is empty.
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
    """Build a Pandera contract enforcing ML columns, bounds, and zero PII.

    Args:
        required_columns: Column names required on the ML feature DataFrame.
        bounds: Optional mapping of column name to ``(min_val, max_val)`` bounds.
        forbid_direct_pii: Whether to reject DataFrames containing direct PII columns.

    Returns:
        Configured ``pandera.DataFrameSchema`` for ML feature validation.
    """
    direct_pii = load_governance_manifest(prefer_manifest=False).direct_pii_columns if forbid_direct_pii else frozenset()
    bounds_map = bounds or {}
    columns: dict[str, pa_df.Column] = {}
    for col in required_columns:
        # Attach optional inclusive lower and upper numeric range checks per column.
        checks: list[pa_df.Check] = []
        if col in bounds_map:
            lo, hi = bounds_map[col]
            # Attach inclusive lower bound check when configured.
            if lo is not None:
                checks.append(pa_df.Check.greater_than_or_equal_to(lo))
            # Attach inclusive upper bound when configured.
            if hi is not None:
                checks.append(pa_df.Check.less_than_or_equal_to(hi))
        # Mark column required in schema with assembled bound checks.
        columns[col] = pa_df.Column(nullable=True, required=True, checks=checks)

    # Enforce zero direct PII columns at the DataFrame level when enabled.
    df_checks: list[pa_df.Check] = []
    # Attach DataFrame-wide zero-PII check whenever direct PII guardrails apply.
    if forbid_direct_pii and direct_pii:
        # Check lowercase column names against direct_pii_columns.
        df_checks.append(
            pa_df.Check(
                # Reject frames whose column set intersects direct PII names.
                lambda frame: not bool(direct_pii.intersection({str(c).strip().lower() for c in frame.columns})),
                # Identify check name and forbidden PII error message.
                name="zero_direct_pii_columns",
                error="Direct PII columns are forbidden in ML feature handoffs.",
            )
        )
    # Compile and return DataFrameSchema with column and PII checks.
    return pa_df.DataFrameSchema(columns=columns, checks=df_checks, strict=False)


def validate_ml_feature_dataframe(
    df: pd.DataFrame,
    *,
    required_columns: Sequence[str],
    bounds: Mapping[str, tuple[float | None, float | None]] | None = None,
    forbid_direct_pii: bool = True,
) -> pd.DataFrame:
    """Validate an ML feature DataFrame against Pandera column and PII checks.

    Args:
        df: Candidate feature DataFrame to validate.
        required_columns: Column names required on ``df``.
        bounds: Optional mapping of column name to ``(min_val, max_val)`` bounds.
        forbid_direct_pii: Whether to reject DataFrames containing direct PII columns.

    Returns:
        Validated DataFrame returned by Pandera.
    """
    # Compile dynamic ML feature schema and validate the DataFrame in one pass.
    schema = build_ml_feature_schema(
        required_columns,
        # Forward bounds and zero-PII enforcement toggle.
        bounds=bounds,
        forbid_direct_pii=forbid_direct_pii,
    )
    return schema.validate(df)


def build_daily_retention_scores_schema() -> pa_df.DataFrameSchema:
    """Build Pandera contract for ``fct_student_retention_daily_scores`` partitions.

    Returns:
        Compiled ``pandera.DataFrameSchema`` for append-only daily retention scores.
    """
    # Load direct PII list so daily score partitions never leak student identifiers.
    direct_pii = load_governance_manifest(prefer_manifest=False).direct_pii_columns
    # Define strict column contracts for daily retention risk score partitions.
    return pa_df.DataFrameSchema(
        columns={
            "score_date": pa_df.Column(str, nullable=False),
            "term_code": pa_df.Column(str, nullable=False),
            # Coerce integer offsets and restrict stage keys to canonical checkpoint codes.
            "days_into_term": pa_df.Column(int, nullable=False, coerce=True),
            "stage_key": pa_df.Column(str, nullable=False, checks=pa_df.Check.isin(["adm", "cen", "mid", "eot"])),
            "student_key": pa_df.Column(str, nullable=False),
            # Constrain predicted attrition probability to the closed unit interval [0, 1].
            "predicted_attrition_prob": pa_df.Column(
                float,
                nullable=False,
                # Coerce numeric strings and verify probabilities stay within [0.0, 1.0].
                coerce=True,
                checks=[pa_df.Check.greater_than_or_equal_to(0.0), pa_df.Check.less_than_or_equal_to(1.0)],
            ),
            # Allow null 7-day probability deltas on initial scoring dates.
            "prob_delta_7d": pa_df.Column(float, nullable=True, coerce=True),
            "risk_tier": pa_df.Column(str, nullable=False, checks=pa_df.Check.isin(["LOW", "MODERATE", "HIGH"])),
            "top_shap_drivers": pa_df.Column(str, nullable=False),
            "model_version": pa_df.Column(str, nullable=False),
        },
        # Attach zero-direct-PII invariant check across all output columns.
        checks=[
            pa_df.Check(
                # Reject any DataFrame exposing direct PII column names.
                lambda frame: not bool(direct_pii.intersection({str(c).strip().lower() for c in frame.columns})),
                name="zero_direct_pii_columns",
                error="Direct PII columns are forbidden in daily retention risk partitions.",
            )
        ],
        # Allow non-breaking additive columns while enforcing required fields.
        strict=False,
    )
