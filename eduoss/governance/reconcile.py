#!/usr/bin/env python3
"""Contract-driven reconciliation engine for edu-oss Gold marts and ODS transport parity."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import duckdb
from eduoss.core.clients import connect_duckdb
import pyarrow as pa
import yaml
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
for _p in (str(REPO_ROOT), str(ELT_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ingestion.connectors.router import ConnectorConfig, load_connector_config
from eduoss.contracts.governance import load_governance_manifest
from eduoss.core.env import resolve_blueprint_path, resolve_duckdb_path

DEFAULT_SPECS_REL = "contracts/reconciliation_specs.yaml"
DEFAULT_SPECS_PATH = resolve_blueprint_path(DEFAULT_SPECS_REL, REPO_ROOT)
DEFAULT_EXPORT_DIR = REPO_ROOT / "data" / "exports"
DEFAULT_GENERATED_MACRO_PATH = (
    ELT_ROOT / "university_analytics" / "macros" / "_generated_reconciliation_specs.sql"
)

_NUMERIC_TYPES = (
    "TINYINT",
    "SMALLINT",
    "INTEGER",
    "INT",
    "BIGINT",
    "HUGEINT",
    "UTINYINT",
    "USMALLINT",
    "UINTEGER",
    "UBIGINT",
    "FLOAT",
    "DOUBLE",
    "REAL",
    "DECIMAL",
    "NUMERIC",
)


class ToleranceSpec(BaseModel):
    """Per-column numeric tolerance and SQL quantization precision."""

    rtol: float | None = Field(default=None, ge=0.0)
    atol: float | None = Field(default=None, ge=0.0)
    quantize_digits: int | None = Field(default=None, ge=0, le=12)


class ReconciliationDefaults(BaseModel):
    """Default tolerances and excluded columns across reconciliation specs."""

    rtol: float = Field(default=1.0e-6, ge=0.0)
    atol: float = Field(default=0.01, ge=0.0)
    exclude_columns: list[str] = Field(default_factory=lambda: ["invocation_id"])
    sample_limit: int = Field(default=20, ge=1, le=200)


class MartReconciliationSpec(BaseModel):
    """Contract specification for a single Gold or Semantic mart."""

    schema_name: str = "main_gold"
    tier: int = Field(default=1, ge=1, le=3)
    primary_key: list[str] = Field(default_factory=list)
    exclude_columns: list[str] = Field(default_factory=lambda: ["invocation_id"])
    shadow_default: bool = False
    tolerances: dict[str, ToleranceSpec] = Field(default_factory=dict)


class CrossCheckSpec(BaseModel):
    """Statutory cross-mart or internal accounting SQL check."""

    name: str
    description: str
    required_marts: list[str] = Field(default_factory=list)
    sql: str


class ReconciliationSpecsFile(BaseModel):
    """Top-level schema for ``contracts/reconciliation_specs.yaml``."""

    version: str
    description: str
    defaults: ReconciliationDefaults = Field(default_factory=ReconciliationDefaults)
    marts: dict[str, MartReconciliationSpec]
    cross_checks: list[CrossCheckSpec] = Field(default_factory=list)


@dataclass(frozen=True)
class MartReconciliationResult:
    """Reconciliation result for a single contract mart."""

    mart_name: str
    schema_name: str
    tier: int
    status: Literal["PASS", "UNVERIFIED_BASELINE", "FAIL", "SKIPPED_NOT_MATERIALIZED"]
    baseline_attached: bool
    baseline_source: str | None
    legacy_rows: int
    target_rows: int
    row_delta: int
    schema_only_in_legacy: tuple[str, ...] = field(default_factory=tuple)
    schema_only_in_target: tuple[str, ...] = field(default_factory=tuple)
    differing_columns: tuple[str, ...] = field(default_factory=tuple)
    added_rows: int = 0
    removed_rows: int = 0
    modified_rows: int = 0
    sample_diffs: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    detail: str = ""


@dataclass(frozen=True)
class CrossCheckResult:
    """Result of an internal statutory or accounting invariant query."""

    name: str
    status: Literal["PASS", "FAIL", "SKIPPED_MISSING_MART"]
    violation_count: int
    description: str
    sample_violations: tuple[dict[str, Any], ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class TransportParityResult:
    """Result of upstream ODS / reporting-database to DuckDB transport parity verification."""

    status: Literal["PASS", "FAIL", "skipped_lakehouse_mode", "skipped_synthetic_mode"]
    backend: str = "none"
    checked_tables: int = 0
    mismatches: tuple[str, ...] = field(default_factory=tuple)
    detail: str = ""


@dataclass(frozen=True)
class ReconciliationReport:
    """Complete reconciliation report serialized to JSON and Markdown."""

    generated_at_utc: str
    duckdb_path: str
    overall_status: Literal["PASS", "UNVERIFIED_BASELINE", "FAIL"]
    baseline_attached: bool
    baseline_mode: str
    strict: bool
    transport_parity: TransportParityResult
    mart_results: tuple[MartReconciliationResult, ...]
    cross_checks: tuple[CrossCheckResult, ...]
    schema_version: str = "1.0"
    json_path: str = ""
    markdown_path: str = ""

    def format_summary(self) -> str:
        """Render concise CLI summary highlighting baseline verification status."""
        lines = [
            (
                f"Reconciliation status={self.overall_status} "
                f"(baseline_attached={self.baseline_attached}, mode={self.baseline_mode}, "
                f"transport={self.transport_parity.status})"
            )
        ]
        if not self.baseline_attached:
            lines.append(
                "  NOTICE [UNVERIFIED_BASELINE]: No legacy baseline attached (LEGACY_SCHEMA, "
                "LEGACY_DB, or OFFRAMP). Parity is NOT certified."
            )
        for mr in self.mart_results:
            diff_note = f" diff_cols={list(mr.differing_columns)}" if mr.differing_columns else ""
            lines.append(
                f"  - [{mr.status}] {mr.schema_name}.{mr.mart_name}: "
                f"target_rows={mr.target_rows} legacy_rows={mr.legacy_rows}{diff_note}"
            )
        for cc in self.cross_checks:
            lines.append(
                f"  - [CROSS_CHECK:{cc.status}] {cc.name}: violations={cc.violation_count}"
            )
        if self.json_path:
            lines.append(f"  Artifacts: {self.json_path}, {self.markdown_path}")
        return "\n".join(lines)


def load_reconciliation_specs(specs_path: Path | None = None) -> ReconciliationSpecsFile:
    """Load and validate ``contracts/reconciliation_specs.yaml`` (honoring ``EDUOSS_BLUEPRINT_DIR``)."""
    resolved = specs_path if specs_path is not None else resolve_blueprint_path(DEFAULT_SPECS_REL, REPO_ROOT)
    raw = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    return ReconciliationSpecsFile.model_validate(raw)


def render_reconciliation_dbt_macro(specs: ReconciliationSpecsFile) -> str:
    """Render deterministic Jinja macros from ``contracts/reconciliation_specs.yaml``."""
    lines = [
        "{# AUTO-GENERATED by eduoss/governance/reconcile.py --sync-macros. Do not edit manually. #}",
        "",
        "{% macro reconciliation_mart_spec(mart_name) %}",
    ]
    for idx, (mart_name, spec) in enumerate(specs.marts.items()):
        branch = "if" if idx == 0 else "elif"
        pk_expr = " || '|' || ".join(f"cast({pk} as varchar)" for pk in spec.primary_key)
        pk_cols_lit = "[" + ", ".join(_quote_lit(pk) for pk in spec.primary_key) + "]"
        excl_cols = spec.exclude_columns or specs.defaults.exclude_columns
        excl_lit = "[" + ", ".join(_quote_lit(col) for col in excl_cols) + "]"
        q_items = [
            f"{_quote_lit(col.lower())}: {int(tol.quantize_digits)}"
            for col, tol in spec.tolerances.items()
            if tol.quantize_digits is not None
        ]
        q_lit = "{" + ", ".join(q_items) + "}"
        lines.extend(
            [
                f"  {{% {branch} mart_name == {_quote_lit(mart_name)} %}}",
                "    {{ return({",
                f"      'pk': {json.dumps(pk_expr)},",
                f"      'primary_key_columns': {pk_cols_lit},",
                f"      'exclude': {excl_lit},",
                f"      'quantize_digits': {q_lit}",
                "    }) }}",
            ]
        )
    lines.extend(
        [
            "  {% else %}",
            "    {{ exceptions.raise_compiler_error(\"Unsupported reconciliation mart '\" ~ mart_name ~ \"'. Add it to contracts/reconciliation_specs.yaml.\") }}",
            "  {% endif %}",
            "{% endmacro %}",
            "",
            "{% macro reconciliation_has_mart_spec(mart_name) %}",
            f"  {{{{ return(mart_name in [{', '.join(_quote_lit(m) for m in specs.marts)}]) }}}}",
            "{% endmacro %}",
            "",
            "{% macro reconciliation_shadow_mart_names() %}",
            f"  {{{{ return([{', '.join(_quote_lit(m) for m, s in specs.marts.items() if s.shadow_default) or ', '.join(_quote_lit(m) for m in ('mart_census_control_totals', 'mart_ipeds_retention', 'mart_net_tuition_aid'))}]) }}}}",
            "{% endmacro %}",
            "",
        ]
    )
    return "\n".join(lines)


def sync_or_check_reconciliation_macro(
    *,
    specs_path: Path | None = None,
    macro_path: Path = DEFAULT_GENERATED_MACRO_PATH,
    check_only: bool = False,
) -> bool:
    """Write or verify parity of ``macros/_generated_reconciliation_specs.sql``."""
    specs = load_reconciliation_specs(specs_path)
    expected = render_reconciliation_dbt_macro(specs)
    current = macro_path.read_text(encoding="utf-8") if macro_path.is_file() else ""
    if check_only:
        return current == expected
    macro_path.write_text(expected, encoding="utf-8")
    return True


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _quote_lit(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


@contextmanager
def _open_duckdb_readonly_safe(db_path: Path) -> Generator[duckdb.DuckDBPyConnection, None, None]:
    """Open DuckDB read-only, copying to a temp file if another writer holds an exclusive lock."""
    if not db_path.exists():
        raise FileNotFoundError(f"DuckDB database does not exist: {db_path}")
    try:
        con = connect_duckdb(db_path, read_only=True)
        try:
            yield con
        finally:
            con.close()
        return
    except duckdb.IOException:
        pass

    with tempfile.TemporaryDirectory(prefix="eduoss_reconcile_") as tmp_dir:
        snap = Path(tmp_dir) / db_path.name
        shutil.copy2(db_path, snap)
        wal = db_path.with_name(f"{db_path.name}.wal")
        if wal.is_file():
            shutil.copy2(wal, Path(tmp_dir) / wal.name)
        con = connect_duckdb(snap, read_only=True)
        try:
            yield con
        finally:
            con.close()


def _is_numeric_dtype(dtype: str) -> bool:
    upper = dtype.upper()
    return any(tok in upper for tok in _NUMERIC_TYPES)


def _is_timestamp_dtype(dtype: str) -> bool:
    upper = dtype.upper()
    return "TIMESTAMP" in upper


def _get_columns(con: duckdb.DuckDBPyConnection, catalog: str, schema: str, table: str) -> list[tuple[str, str]]:
    rows = con.execute(
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE LOWER(table_catalog) = LOWER(?)
          AND LOWER(table_schema) = LOWER(?)
          AND LOWER(table_name) = LOWER(?)
        ORDER BY ordinal_position
        """,
        [catalog, schema, table],
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def _build_quantized_select(
    rel_sql: str,
    columns: list[tuple[str, str]],
    spec: MartReconciliationSpec,
    target_dtypes: dict[str, str] | None = None,
) -> str:
    """Build a quantized, UTC-normalized SELECT projection matching contract tolerances."""
    tol_lower = {k.lower(): v for k, v in spec.tolerances.items()}
    tgt_types = target_dtypes or {}
    exprs: list[str] = []
    for col_name, dtype in columns:
        q_col = _quote_ident(col_name)
        col_l = col_name.lower()
        tol = tol_lower.get(col_l)
        eff_tgt_type = tgt_types.get(col_l, dtype).upper()
        if tol and tol.quantize_digits is not None:
            exprs.append(f"ROUND(CAST({q_col} AS DOUBLE), {int(tol.quantize_digits)}) AS {q_col}")
        elif _is_timestamp_dtype(dtype) or _is_timestamp_dtype(eff_tgt_type):
            exprs.append(f"TIMEZONE('UTC', CAST({q_col} AS TIMESTAMPTZ)) AS {q_col}")
        elif eff_tgt_type == "BOOLEAN" and dtype.upper() != "BOOLEAN":
            exprs.append(f"CAST({q_col} AS BOOLEAN) AS {q_col}")
        else:
            exprs.append(q_col)
    return f"SELECT {', '.join(exprs)} FROM {rel_sql}"


def _values_within_tolerance(
    a_val: object,
    b_val: object,
    *,
    rtol: float,
    atol: float,
) -> bool:
    if a_val is None and b_val is None:
        return True
    if a_val is None or b_val is None:
        return False
    if isinstance(a_val, (int, float)) and isinstance(b_val, (int, float)):
        diff = abs(float(a_val) - float(b_val))
        return diff <= max(atol, rtol * max(abs(float(a_val)), abs(float(b_val))))
    try:
        fa = float(str(a_val))
        fb = float(str(b_val))
        diff = abs(fa - fb)
        return diff <= max(atol, rtol * max(abs(fa), abs(fb)))
    except ValueError:
        return a_val == b_val


class BaselineSourceAdapter(Protocol):
    """Pluggable baseline source interface for shadow mart reconciliation."""

    mode: str
    description: str

    def resolve_relation(
        self,
        con: duckdb.DuckDBPyConnection,
        mart_name: str,
        spec: MartReconciliationSpec,
    ) -> tuple[str | None, list[tuple[str, str]], str | None]:
        """Return `(relation_sql, [(col_name, dtype), ...], label)` or `(None, [], None)` if absent."""
        ...

    def close(self) -> None: ...


class DuckDbSchemaBaselineAdapter:
    """Resolve legacy baseline relations from an existing schema inside an attached DuckDB catalog."""

    def __init__(self, catalog: str, schema: str | None, *, mode: str = "legacy_schema") -> None:
        self.mode = mode
        self._catalog = catalog
        self._schema = schema
        self.description = f"{catalog}.{schema}" if schema else catalog

    def resolve_relation(
        self,
        con: duckdb.DuckDBPyConnection,
        mart_name: str,
        spec: MartReconciliationSpec,
    ) -> tuple[str | None, list[tuple[str, str]], str | None]:
        candidates = [self._schema] if self._schema else [spec.schema_name, "main"]
        for cand_schema in candidates:
            cols = _get_columns(con, self._catalog, cand_schema, mart_name)
            if cols:
                rel = f"{_quote_ident(self._catalog)}.{_quote_ident(cand_schema)}.{_quote_ident(mart_name)}"
                return rel, cols, f"{self._catalog}.{cand_schema}.{mart_name}"
        return None, [], None

    def close(self) -> None:
        return None


class FileOfframpBaselineAdapter:
    """Resolve legacy baseline relations from an off-ramp directory of Parquet or CSV files."""

    mode = "offramp"

    def __init__(self, offramp_dir: Path) -> None:
        self._dir = offramp_dir
        self.description = str(offramp_dir)

    def resolve_relation(
        self,
        con: duckdb.DuckDBPyConnection,
        mart_name: str,
        spec: MartReconciliationSpec,
    ) -> tuple[str | None, list[tuple[str, str]], str | None]:
        _ = spec
        for cand_path, reader_fn in (
            (self._dir / f"{mart_name}.parquet", lambda p: f"read_parquet({_quote_lit(str(p))})"),
            (self._dir / "marts" / f"{mart_name}.parquet", lambda p: f"read_parquet({_quote_lit(str(p))})"),
            (self._dir / f"{mart_name}.csv", lambda p: f"read_csv_auto({_quote_lit(str(p))})"),
        ):
            if cand_path.is_file():
                rel = reader_fn(cand_path)
                desc_rows = con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
                cols = [(str(r[0]), str(r[1])) for r in desc_rows]
                return rel, cols, str(cand_path)
        return None, [], None

    def close(self) -> None:
        return None


class SqlAlchemyBaselineAdapter:
    """Resolve legacy baseline relations read-only from SQL Server, Oracle, Postgres, or SQLite via SQLAlchemy."""

    mode = "legacy_sql_uri"

    def __init__(self, sql_uri: str, schema: str | None = None) -> None:
        import sqlalchemy as sa
        from sqlalchemy.pool import NullPool

        self._uri = sql_uri
        self._schema = schema or None
        self.description = f"{sql_uri.split('://', 1)[0]}://{self._schema or 'default'}"
        if sql_uri.startswith("sqlite:"):
            self._engine = sa.create_engine(
                sql_uri, poolclass=NullPool, connect_args={"check_same_thread": False}
            )
        else:
            self._engine = sa.create_engine(sql_uri, pool_size=2, max_overflow=2)
        self._inspector = sa.inspect(self._engine)
        self._registered_views: list[str] = []
        self._con_ref: duckdb.DuckDBPyConnection | None = None

    def _find_table_in_schema(self, mart_name: str, schema: str | None) -> str | None:
        names = [
            *self._inspector.get_table_names(schema=schema),
            *self._inspector.get_view_names(schema=schema),
        ]
        by_lower = {n.lower(): n for n in names}
        return by_lower.get(mart_name.lower())

    def resolve_relation(
        self,
        con: duckdb.DuckDBPyConnection,
        mart_name: str,
        spec: MartReconciliationSpec,
    ) -> tuple[str | None, list[tuple[str, str]], str | None]:
        import sqlalchemy as sa
        from sqlalchemy.exc import SQLAlchemyError

        candidates: list[str | None] = [self._schema] if self._schema else [spec.schema_name, None]
        found_schema: str | None = None
        actual_name: str | None = None
        for cand in candidates:
            try:
                hit = self._find_table_in_schema(mart_name, cand)
            except SQLAlchemyError:
                continue
            if hit is not None:
                found_schema = cand
                actual_name = hit
                break
        if actual_name is None:
            return None, [], None

        meta = sa.MetaData()
        tbl = sa.Table(actual_name, meta, schema=found_schema, autoload_with=self._engine)
        with self._engine.connect() as sconn:
            result = sconn.execute(sa.select(tbl))
            col_names = list(result.keys())
            rows = result.fetchall()
        data_by_col = {col_names[idx]: [r[idx] for r in rows] for idx in range(len(col_names))}
        arrow_tbl = pa.table(data_by_col) if col_names else pa.table({})
        view_name = f"__legacy_sql_{len(self._registered_views)}_{mart_name.lower()}"
        con.register(view_name, arrow_tbl)
        self._registered_views.append(view_name)
        self._con_ref = con
        desc_rows = con.execute(f"DESCRIBE SELECT * FROM {_quote_ident(view_name)}").fetchall()
        cols = [(str(r[0]), str(r[1])) for r in desc_rows]
        label = f"{self.mode}:{found_schema + '.' if found_schema else ''}{actual_name}"
        return _quote_ident(view_name), cols, label

    def close(self) -> None:
        if self._con_ref is not None:
            for vname in self._registered_views:
                try:
                    self._con_ref.unregister(vname)
                except duckdb.Error:
                    pass
        self._engine.dispose()


def _compare_single_mart(
    con: duckdb.DuckDBPyConnection,
    target_catalog: str,
    mart_name: str,
    spec: MartReconciliationSpec,
    defaults: ReconciliationDefaults,
    *,
    baseline_adapter: BaselineSourceAdapter | None,
) -> MartReconciliationResult:
    target_cols = _get_columns(con, target_catalog, spec.schema_name, mart_name)
    if not target_cols:
        return MartReconciliationResult(
            mart_name=mart_name,
            schema_name=spec.schema_name,
            tier=spec.tier,
            status="SKIPPED_NOT_MATERIALIZED",
            baseline_attached=False,
            baseline_source=None,
            legacy_rows=0,
            target_rows=0,
            row_delta=0,
            detail="Mart not materialized in active DuckDB warehouse.",
        )

    target_rel = f"{_quote_ident(target_catalog)}.{_quote_ident(spec.schema_name)}.{_quote_ident(mart_name)}"
    target_cnt_rows = con.execute(f"SELECT COUNT(*) FROM {target_rel}").fetchall()
    target_rows = int(target_cnt_rows[0][0]) if target_cnt_rows else 0

    if baseline_adapter is None:
        return MartReconciliationResult(
            mart_name=mart_name,
            schema_name=spec.schema_name,
            tier=spec.tier,
            status="UNVERIFIED_BASELINE",
            baseline_attached=False,
            baseline_source=None,
            legacy_rows=0,
            target_rows=target_rows,
            row_delta=0,
            detail="No legacy baseline attached; self-comparison skipped to prevent false certification.",
        )

    legacy_rel, legacy_cols, baseline_label = baseline_adapter.resolve_relation(con, mart_name, spec)
    if legacy_rel is None:
        return MartReconciliationResult(
            mart_name=mart_name,
            schema_name=spec.schema_name,
            tier=spec.tier,
            status="FAIL",
            baseline_attached=True,
            baseline_source=baseline_adapter.description,
            legacy_rows=0,
            target_rows=target_rows,
            row_delta=target_rows,
            detail=f"Expected legacy baseline for {mart_name} was not found.",
        )

    legacy_row_cnt_row = con.execute(f"SELECT COUNT(*) FROM {legacy_rel}").fetchone()
    legacy_rows = int(legacy_row_cnt_row[0]) if legacy_row_cnt_row else 0
    row_delta = target_rows - legacy_rows

    excl = {c.lower() for c in [*defaults.exclude_columns, *spec.exclude_columns]}
    tgt_map = {c.lower(): (c, dt) for c, dt in target_cols if c.lower() not in excl}
    leg_map = {c.lower(): (c, dt) for c, dt in legacy_cols if c.lower() not in excl}

    only_legacy = tuple(sorted(leg_map[k][0] for k in (set(leg_map) - set(tgt_map))))
    only_target = tuple(sorted(tgt_map[k][0] for k in (set(tgt_map) - set(leg_map))))
    shared_keys = [k for k in tgt_map if k in leg_map]
    shared_cols = [tgt_map[k] for k in shared_keys]

    if only_legacy or only_target or not shared_cols:
        return MartReconciliationResult(
            mart_name=mart_name,
            schema_name=spec.schema_name,
            tier=spec.tier,
            status="FAIL",
            baseline_attached=True,
            baseline_source=baseline_label,
            legacy_rows=legacy_rows,
            target_rows=target_rows,
            row_delta=row_delta,
            schema_only_in_legacy=only_legacy,
            schema_only_in_target=only_target,
            detail="Schema mismatch between legacy baseline and target mart.",
        )

    # Verify primary key columns exist on both sides; if unlisted custom mart has no PK,
    # fall back cleanly to quantized symmetric EXCEPT diff across all shared columns.
    pk_cols = [pk for pk in spec.primary_key if pk.lower() in tgt_map]
    if spec.primary_key and len(pk_cols) != len(spec.primary_key):
        return MartReconciliationResult(
            mart_name=mart_name,
            schema_name=spec.schema_name,
            tier=spec.tier,
            status="FAIL",
            baseline_attached=True,
            baseline_source=baseline_label,
            legacy_rows=legacy_rows,
            target_rows=target_rows,
            row_delta=row_delta,
            detail=f"Missing primary key column(s) {spec.primary_key} in {mart_name}.",
        )

    leg_shared_cols = [(leg_map[k][0], leg_map[k][1]) for k in shared_keys]
    target_dtype_map = {col.lower(): dt for col, dt in shared_cols}
    q_leg = _build_quantized_select(legacy_rel, leg_shared_cols, spec, target_dtypes=target_dtype_map)
    q_tgt = _build_quantized_select(target_rel, shared_cols, spec, target_dtypes=target_dtype_map)

    if not pk_cols:
        extra_tgt_row = con.execute(f"SELECT COUNT(*) FROM (({q_tgt}) EXCEPT ({q_leg}))").fetchone()
        extra_leg_row = con.execute(f"SELECT COUNT(*) FROM (({q_leg}) EXCEPT ({q_tgt}))").fetchone()
        added_rows = int(extra_tgt_row[0]) if extra_tgt_row else 0
        removed_rows = int(extra_leg_row[0]) if extra_leg_row else 0
        passed = row_delta == 0 and added_rows == 0 and removed_rows == 0
        return MartReconciliationResult(
            mart_name=mart_name,
            schema_name=spec.schema_name,
            tier=spec.tier,
            status="PASS" if passed else "FAIL",
            baseline_attached=True,
            baseline_source=baseline_label,
            legacy_rows=legacy_rows,
            target_rows=target_rows,
            row_delta=row_delta,
            added_rows=added_rows,
            removed_rows=removed_rows,
            detail="Zero variance via quantized set comparison." if passed else "Set difference detected.",
        )

    # Verify primary key uniqueness on both sides before joining so duplicates never mask diffs.
    pk_key_expr = " || '|' || ".join(f"COALESCE(CAST({_quote_ident(pk)} AS VARCHAR), '<NULL>')" for pk in pk_cols)
    tgt_dup_row = con.execute(
        f"SELECT COUNT(*) - COUNT(DISTINCT ({pk_key_expr})) FROM {target_rel}"
    ).fetchone()
    leg_dup_row = con.execute(
        f"SELECT COUNT(*) - COUNT(DISTINCT ({pk_key_expr})) FROM {legacy_rel}"
    ).fetchone()
    tgt_dups = int(tgt_dup_row[0]) if tgt_dup_row else 0
    leg_dups = int(leg_dup_row[0]) if leg_dup_row else 0
    if tgt_dups > 0 or leg_dups > 0:
        return MartReconciliationResult(
            mart_name=mart_name,
            schema_name=spec.schema_name,
            tier=spec.tier,
            status="FAIL",
            baseline_attached=True,
            baseline_source=baseline_label,
            legacy_rows=legacy_rows,
            target_rows=target_rows,
            row_delta=row_delta,
            detail=f"Duplicate primary key rows detected (target_dups={tgt_dups}, legacy_dups={leg_dups}).",
        )

    # Single-pass column difference probe across all intersecting columns.
    pk_join_cond = " AND ".join(
        f"COALESCE(CAST(a.{_quote_ident(pk)} AS VARCHAR), '<NULL>') = "
        f"COALESCE(CAST(b.{_quote_ident(pk)} AS VARCHAR), '<NULL>')"
        for pk in pk_cols
    )
    diff_aggs = ", ".join(
        f"BOOL_OR(a.{_quote_ident(col)} IS DISTINCT FROM b.{_quote_ident(col)}) AS {_quote_ident(f'diff_{idx}')}"
        for idx, (col, _) in enumerate(shared_cols)
    )
    diff_flags_row = con.execute(
        f"WITH a AS ({q_leg}), b AS ({q_tgt}) SELECT {diff_aggs} FROM a INNER JOIN b ON {pk_join_cond}"
    ).fetchone()

    candidate_diff_cols: list[tuple[str, str]] = []
    if diff_flags_row is not None:
        for idx, (col, dt) in enumerate(shared_cols):
            if bool(diff_flags_row[idx]):
                candidate_diff_cols.append((col, dt))

    # Count added & removed keys cleanly.
    added_row = con.execute(
        f"""
        WITH a AS ({q_leg}), b AS ({q_tgt})
        SELECT COUNT(*) FROM b LEFT JOIN a ON {pk_join_cond}
        WHERE a.{_quote_ident(pk_cols[0])} IS NULL
        """
    ).fetchone()
    removed_row = con.execute(
        f"""
        WITH a AS ({q_leg}), b AS ({q_tgt})
        SELECT COUNT(*) FROM a LEFT JOIN b ON {pk_join_cond}
        WHERE b.{_quote_ident(pk_cols[0])} IS NULL
        """
    ).fetchone()
    added_rows = int(added_row[0]) if added_row else 0
    removed_rows = int(removed_row[0]) if removed_row else 0

    tol_lower = {k.lower(): v for k, v in spec.tolerances.items()}
    differing_cols: list[str] = []
    sample_diffs: list[dict[str, Any]] = []
    modified_keys: set[tuple[object, ...]] = set()

    if candidate_diff_cols:
        pk_select = ", ".join(f"a.{_quote_ident(pk)}" for pk in pk_cols)
        for col, dt in candidate_diff_cols:
            col_tol = tol_lower.get(col.lower())
            eff_rtol = col_tol.rtol if col_tol and col_tol.rtol is not None else defaults.rtol
            eff_atol = col_tol.atol if col_tol and col_tol.atol is not None else defaults.atol
            q_col = _quote_ident(col)
            # Evaluate raw unquantized difference against continuous rtol/atol to prevent rounding-edge false positives.
            raw_rows = con.execute(
                f"""
                WITH a AS (SELECT * FROM {legacy_rel}), b AS (SELECT * FROM {target_rel})
                SELECT {pk_select}, a.{q_col} AS legacy_val, b.{q_col} AS target_val
                FROM a INNER JOIN b ON {pk_join_cond}
                WHERE a.{q_col} IS DISTINCT FROM b.{q_col}
                """
            ).fetchall()
            col_has_real_diff = False
            for r in raw_rows:
                pk_tuple = tuple(r[: len(pk_cols)])
                leg_v, tgt_v = r[-2], r[-1]
                if _is_numeric_dtype(dt) and _values_within_tolerance(leg_v, tgt_v, rtol=eff_rtol, atol=eff_atol):
                    continue
                col_has_real_diff = True
                modified_keys.add(pk_tuple)
                if len(sample_diffs) < defaults.sample_limit:
                    sample_diffs.append(
                        {
                            "status": "modified",
                            "pk": {pk_cols[i]: pk_tuple[i] for i in range(len(pk_cols))},
                            "column": col,
                            "legacy_value": str(leg_v) if leg_v is not None else None,
                            "target_value": str(tgt_v) if tgt_v is not None else None,
                        }
                    )
            if col_has_real_diff:
                differing_cols.append(col)

    passed = row_delta == 0 and added_rows == 0 and removed_rows == 0 and not differing_cols
    return MartReconciliationResult(
        mart_name=mart_name,
        schema_name=spec.schema_name,
        tier=spec.tier,
        status="PASS" if passed else "FAIL",
        baseline_attached=True,
        baseline_source=baseline_label,
        legacy_rows=legacy_rows,
        target_rows=target_rows,
        row_delta=row_delta,
        differing_columns=tuple(differing_cols),
        added_rows=added_rows,
        removed_rows=removed_rows,
        modified_rows=len(modified_keys),
        sample_diffs=tuple(sample_diffs),
        detail="Zero variance within contract tolerances." if passed else "Row or column variance detected.",
    )


def _run_cross_checks(
    con: duckdb.DuckDBPyConnection,
    specs: ReconciliationSpecsFile,
    available_gold: set[str],
) -> tuple[CrossCheckResult, ...]:
    results: list[CrossCheckResult] = []
    for chk in specs.cross_checks:
        if any(m.lower() not in available_gold for m in chk.required_marts):
            results.append(
                CrossCheckResult(
                    name=chk.name,
                    status="SKIPPED_MISSING_MART",
                    violation_count=0,
                    description=chk.description,
                )
            )
            continue
        cur = con.execute(chk.sql)
        col_names = [desc[0] for desc in cur.description] if cur.description else []
        rows = cur.fetchall()
        samples = tuple(
            {col_names[i]: (str(r[i]) if r[i] is not None else None) for i in range(len(col_names))}
            for r in rows[: specs.defaults.sample_limit]
        )
        results.append(
            CrossCheckResult(
                name=chk.name,
                status="PASS" if not rows else "FAIL",
                violation_count=len(rows),
                description=chk.description,
                sample_violations=samples,
            )
        )
    return tuple(results)


class TransportParityBackend(Protocol):
    """Pluggable Bronze upstream-to-DuckDB transport parity verifier."""

    name: str

    def check(self, con: duckdb.DuckDBPyConnection, cfg: ConnectorConfig) -> TransportParityResult: ...


class SkippedTransportParityBackend:
    """No-op transport parity backend for synthetic demos or non-SQL lakehouse feeds."""

    def __init__(
        self,
        *,
        status: Literal["skipped_lakehouse_mode", "skipped_synthetic_mode"],
        detail: str,
    ) -> None:
        self.name = status
        self._status: Literal["skipped_lakehouse_mode", "skipped_synthetic_mode"] = status
        self._detail = detail

    def check(self, con: duckdb.DuckDBPyConnection, cfg: ConnectorConfig) -> TransportParityResult:
        _ = con, cfg
        return TransportParityResult(status=self._status, backend=self.name, detail=self._detail)


class PostgresOdsParityBackend:
    """Verify PostgreSQL ODS (local or external) row counts and `_dlt_load_id` watermarks against DuckDB."""

    name = "postgres_ods"

    def check(self, con: duckdb.DuckDBPyConnection, cfg: ConnectorConfig) -> TransportParityResult:
        import psycopg2
        from psycopg2 import sql as pg_sql
        from ingestion.connectors.router import _get_ods_pg_connect_kwargs

        explicit_schema = os.getenv("ODS_POSTGRES_SCHEMA", "").strip()
        candidate_schemas = [explicit_schema] if explicit_schema else ["ods", cfg.raw_schema]
        ods_schema = candidate_schemas[0]
        table_names: list[str] = []
        for cand in candidate_schemas:
            rows = con.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE LOWER(table_schema) = LOWER(?)
                  AND table_name NOT LIKE '_dlt_%'
                ORDER BY table_name
                """,
                [cand],
            ).fetchall()
            if rows:
                ods_schema = cand
                table_names = [str(r[0]) for r in rows]
                break

        if not table_names:
            return TransportParityResult(
                status="FAIL",
                backend=self.name,
                checked_tables=0,
                mismatches=("No DuckDB ODS tables found for postgres_ods transport parity.",),
                detail=f"Expected mirrored tables in DuckDB schema(s): {candidate_schemas}.",
            )

        cur_db_row = con.execute("SELECT current_database()").fetchone()
        current_db = str(cur_db_row[0]) if cur_db_row is not None else "memory"
        mismatches: list[str] = []
        pg_kwargs = _get_ods_pg_connect_kwargs()
        pg_con = psycopg2.connect(**pg_kwargs)
        try:
            with pg_con.cursor() as pg_cur:
                for tbl in table_names:
                    duck_cnt_row = con.execute(
                        f"SELECT COUNT(*) FROM {_quote_ident(ods_schema)}.{_quote_ident(tbl)}"
                    ).fetchone()
                    duck_cnt = int(duck_cnt_row[0]) if duck_cnt_row else 0
                    pg_cur.execute(
                        pg_sql.SQL("SELECT COUNT(*) FROM {}.{}").format(
                            pg_sql.Identifier(ods_schema),
                            pg_sql.Identifier(tbl),
                        )
                    )
                    pg_row = pg_cur.fetchone()
                    pg_cnt = int(pg_row[0]) if pg_row else 0
                    if duck_cnt != pg_cnt:
                        mismatches.append(f"{ods_schema}.{tbl}: pg_rows={pg_cnt} != duckdb_rows={duck_cnt}")
                        continue

                    duck_cols = {c.lower() for c, _ in _get_columns(con, current_db, ods_schema, tbl)}
                    if "_ods_source_load_id" in duck_cols:
                        duck_wm_row = con.execute(
                            f'SELECT MAX("_ods_source_load_id") FROM {_quote_ident(ods_schema)}.{_quote_ident(tbl)}'
                        ).fetchone()
                        duck_wm = str(duck_wm_row[0]) if duck_wm_row and duck_wm_row[0] is not None else ""
                        pg_cur.execute(
                            "SELECT 1 FROM information_schema.columns "
                            "WHERE LOWER(table_schema) = LOWER(%s) AND LOWER(table_name) = LOWER(%s) "
                            "AND LOWER(column_name) = '_dlt_load_id'",
                            (ods_schema, tbl),
                        )
                        if pg_cur.fetchone() is not None:
                            pg_cur.execute(
                                pg_sql.SQL('SELECT MAX("_dlt_load_id") FROM {}.{}').format(
                                    pg_sql.Identifier(ods_schema),
                                    pg_sql.Identifier(tbl),
                                )
                            )
                            pg_wm_row = pg_cur.fetchone()
                            pg_wm = str(pg_wm_row[0]) if pg_wm_row and pg_wm_row[0] is not None else ""
                            if pg_wm != duck_wm:
                                mismatches.append(
                                    f"{ods_schema}.{tbl}: pg_watermark={pg_wm!r} != duckdb_watermark={duck_wm!r}"
                                )
        finally:
            pg_con.close()

        return TransportParityResult(
            status="PASS" if not mismatches else "FAIL",
            backend=self.name,
            checked_tables=len(table_names),
            mismatches=tuple(mismatches),
            detail="All PostgreSQL ODS tables match DuckDB mirror counts and watermarks."
            if not mismatches
            else "ODS row-count or watermark mismatch detected.",
        )


class SqlReportingOdsParityBackend:
    """Verify non-Postgres SQL reporting ODS (SQL Server, Oracle, SQLite, etc.) row counts against DuckDB Bronze."""

    name = "sql_reporting_ods"

    def __init__(self, source_uri: str, source_schema: str | None = None) -> None:
        self._uri = source_uri
        self._schema = source_schema or None

    def check(self, con: duckdb.DuckDBPyConnection, cfg: ConnectorConfig) -> TransportParityResult:
        import sqlalchemy as sa
        from sqlalchemy.pool import NullPool

        duck_schema = cfg.raw_schema
        rows = con.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE LOWER(table_schema) = LOWER(?)
              AND table_name NOT LIKE '_dlt_%'
            ORDER BY table_name
            """,
            [duck_schema],
        ).fetchall()
        table_names = [str(r[0]) for r in rows]
        if not table_names:
            return TransportParityResult(
                status="FAIL",
                backend=self.name,
                checked_tables=0,
                mismatches=(f"No DuckDB Bronze tables found in {duck_schema} for SQL reporting ODS parity.",),
                detail=f"Expected extracted tables in DuckDB schema '{duck_schema}'.",
            )

        if self._uri.startswith("sqlite:"):
            engine = sa.create_engine(
                self._uri, poolclass=NullPool, connect_args={"check_same_thread": False}
            )
        else:
            engine = sa.create_engine(self._uri, pool_size=2, max_overflow=2)

        mismatches: list[str] = []
        try:
            insp = sa.inspect(engine)
            upstream_by_lower = {
                n.lower(): n
                for n in [*insp.get_table_names(schema=self._schema), *insp.get_view_names(schema=self._schema)]
            }
            meta = sa.MetaData()
            with engine.connect() as sconn:
                for tbl in table_names:
                    duck_cnt_row = con.execute(
                        f"SELECT COUNT(*) FROM {_quote_ident(duck_schema)}.{_quote_ident(tbl)}"
                    ).fetchone()
                    duck_cnt = int(duck_cnt_row[0]) if duck_cnt_row else 0
                    actual_up = upstream_by_lower.get(tbl.lower())
                    if actual_up is None:
                        mismatches.append(f"{duck_schema}.{tbl}: missing upstream table in reporting ODS")
                        continue
                    sa_tbl = sa.Table(actual_up, meta, schema=self._schema, autoload_with=engine)
                    up_cnt = int(sconn.execute(sa.select(sa.func.count()).select_from(sa_tbl)).scalar_one())
                    if duck_cnt != up_cnt:
                        mismatches.append(
                            f"{duck_schema}.{tbl}: upstream_rows={up_cnt} != duckdb_rows={duck_cnt}"
                        )
        finally:
            engine.dispose()

        return TransportParityResult(
            status="PASS" if not mismatches else "FAIL",
            backend=self.name,
            checked_tables=len(table_names),
            mismatches=tuple(mismatches),
            detail="All SQL reporting ODS tables match DuckDB Bronze row counts."
            if not mismatches
            else "SQL reporting ODS row-count mismatch detected.",
        )


def select_transport_parity_backend(
    cfg: ConnectorConfig,
    *,
    source_sql_uri: str = "",
) -> TransportParityBackend:
    """Select the appropriate transport parity backend from ConnectorConfig and environment."""
    if cfg.source_mode == "synthetic":
        return SkippedTransportParityBackend(
            status="skipped_synthetic_mode",
            detail="SOURCE_MODE=synthetic; campus ODS transport parity check skipped cleanly.",
        )

    sis_target = cfg.target_for_source(cfg.source_erp)
    if sis_target == "postgres_ods":
        return PostgresOdsParityBackend()

    resolved_sql_uri = source_sql_uri.strip() or os.getenv("CAMPUS_SQL_URI", "").strip()
    if not resolved_sql_uri and cfg.source_erp in {"banner", "peoplesoft", "jenzabar"} and os.getenv("CAMPUS_SQL_HOST", "").strip():
        from ingestion.connectors.sql_sis import build_sql_erp_connection_uri

        if cfg.source_erp == "banner":
            erp_key: Literal["banner", "peoplesoft", "jenzabar"] = "banner"
        elif cfg.source_erp == "peoplesoft":
            erp_key = "peoplesoft"
        else:
            erp_key = "jenzabar"
        resolved_sql_uri = build_sql_erp_connection_uri(erp_key)

    if resolved_sql_uri and cfg.source_erp in {"banner", "peoplesoft", "jenzabar"}:
        return SqlReportingOdsParityBackend(
            source_uri=resolved_sql_uri,
            source_schema=os.getenv("CAMPUS_SQL_SCHEMA", "").strip() or None,
        )

    return SkippedTransportParityBackend(
        status="skipped_lakehouse_mode",
        detail=f"INGESTION_TARGET={sis_target}; no SQL reporting ODS URI configured, transport parity skipped cleanly.",
    )


def _check_transport_parity(
    con: duckdb.DuckDBPyConnection,
    cfg: ConnectorConfig,
    *,
    source_sql_uri: str = "",
) -> TransportParityResult:
    backend = select_transport_parity_backend(cfg, source_sql_uri=source_sql_uri)
    return backend.check(con, cfg)


def _render_markdown_report(report: ReconciliationReport) -> str:
    lines = [
        "# edu-oss Reconciliation Report",
        "",
        f"- **Generated (UTC):** {report.generated_at_utc}",
        f"- **Overall Status:** `{report.overall_status}`",
        f"- **Baseline Attached:** `{report.baseline_attached}` (`{report.baseline_mode}`)",
        f"- **Transport Parity:** `{report.transport_parity.status}` ({report.transport_parity.detail})",
        "",
    ]
    if not report.baseline_attached:
        lines.extend(
            [
                "> **UNVERIFIED_BASELINE:** No legacy baseline (`LEGACY_SCHEMA`, `LEGACY_DB`, or `OFFRAMP`) was attached. Self-comparison is disabled so parity cannot be falsely certified.",
                "",
            ]
        )

    lines.extend(
        [
            "## Mart Reconciliation Results",
            "",
            "| Mart | Tier | Status | Target Rows | Legacy Rows | Delta | Differing Columns |",
            "| :--- | :---: | :--- | :---: | :---: | :---: | :--- |",
        ]
    )
    for mr in report.mart_results:
        diff_str = ", ".join(mr.differing_columns) if mr.differing_columns else "none"
        lines.append(
            f"| {mr.mart_name} | {mr.tier} | {mr.status} | {mr.target_rows} | {mr.legacy_rows} | {mr.row_delta} | {diff_str} |"
        )

    lines.extend(
        [
            "",
            "## Statutory & Accounting Cross-Checks",
            "",
            "| Check | Status | Violations | Description |",
            "| :--- | :--- | :---: | :--- |",
        ]
    )
    for cc in report.cross_checks:
        lines.append(f"| {cc.name} | {cc.status} | {cc.violation_count} | {cc.description} |")

    return "\n".join(lines) + "\n"


def run_reconciliation(
    *,
    duckdb_path: Path | None = None,
    legacy_schema: str = "",
    legacy_db: Path | None = None,
    legacy_sql_uri: str = "",
    offramp_dir: Path | None = None,
    source_sql_uri: str = "",
    marts: tuple[str, ...] = (),
    strict: bool = False,
    require_baseline: bool = False,
    specs_path: Path = DEFAULT_SPECS_PATH,
    export_dir: Path = DEFAULT_EXPORT_DIR,
    connector_cfg: ConnectorConfig | None = None,
) -> ReconciliationReport:
    """Execute contract-driven Gold mart reconciliation, cross-checks, and transport parity."""
    cfg = load_connector_config() if connector_cfg is None else connector_cfg
    db_path = duckdb_path or (cfg.duckdb_path if connector_cfg is not None else resolve_duckdb_path(REPO_ROOT))
    resolved_specs = specs_path if specs_path != DEFAULT_SPECS_PATH else resolve_blueprint_path(DEFAULT_SPECS_REL, REPO_ROOT)
    specs = load_reconciliation_specs(resolved_specs)

    leg_schema = legacy_schema.strip()
    leg_db = legacy_db if (legacy_db is not None and str(legacy_db).strip()) else None
    leg_sql = legacy_sql_uri.strip()
    offramp = offramp_dir if (offramp_dir is not None and str(offramp_dir).strip()) else None
    if offramp is not None and offramp.is_file() and offramp.suffix.lower() == ".duckdb":
        leg_db = offramp
        offramp = None

    with _open_duckdb_readonly_safe(db_path) as con:
        target_cat_row = con.execute("SELECT current_database()").fetchone()
        target_catalog = str(target_cat_row[0]) if target_cat_row is not None else "memory"
        baseline_adapter: BaselineSourceAdapter | None = None
        if offramp is not None:
            baseline_adapter = FileOfframpBaselineAdapter(offramp)
        elif leg_sql:
            baseline_adapter = SqlAlchemyBaselineAdapter(leg_sql, schema=leg_schema or None)
        elif leg_db is not None:
            if not leg_db.exists():
                raise FileNotFoundError(f"LEGACY_DB not found: {leg_db}")
            con.execute(f"ATTACH {_quote_lit(str(leg_db))} AS legacy_baseline (READ_ONLY)")
            baseline_adapter = DuckDbSchemaBaselineAdapter(
                "legacy_baseline", leg_schema or None, mode="legacy_db"
            )
        elif leg_schema:
            baseline_adapter = DuckDbSchemaBaselineAdapter(target_catalog, leg_schema, mode="legacy_schema")

        baseline_attached = baseline_adapter is not None
        baseline_mode = baseline_adapter.mode if baseline_adapter is not None else "none"

        try:
            gold_rows = con.execute(
                "SELECT LOWER(table_schema), LOWER(table_name) FROM information_schema.tables "
                "WHERE LOWER(table_catalog) = LOWER(?) AND LOWER(table_schema) IN ('main_gold', 'main_semantic') "
                "ORDER BY 1, 2",
                [target_catalog],
            ).fetchall()
            discovered_schemas: dict[str, str] = {str(r[1]): str(r[0]) for r in gold_rows}
            available_gold = set(discovered_schemas)
            gov = load_governance_manifest(repo_root=REPO_ROOT)

            mart_specs: dict[str, MartReconciliationSpec] = dict(specs.marts)
            for tbl_name, schema_name in discovered_schemas.items():
                if tbl_name not in {k.lower() for k in mart_specs}:
                    gov_spec = gov.models.get(f"{schema_name}.{tbl_name}".lower())
                    mart_specs[tbl_name] = MartReconciliationSpec(
                        schema_name=schema_name,
                        tier=3,
                        primary_key=list(gov_spec.primary_key) if gov_spec else [],
                        exclude_columns=list(specs.defaults.exclude_columns),
                    )

            mart_filter = {m.strip().lower() for m in marts if m.strip()}
            mart_results: list[MartReconciliationResult] = []
            for mart_name, spec in mart_specs.items():
                if mart_filter and mart_name.lower() not in mart_filter:
                    continue
                mart_results.append(
                    _compare_single_mart(
                        con,
                        target_catalog,
                        mart_name,
                        spec,
                        specs.defaults,
                        baseline_adapter=baseline_adapter,
                    )
                )

            cross_checks = _run_cross_checks(con, specs, available_gold)
            transport = _check_transport_parity(con, cfg, source_sql_uri=source_sql_uri)
        finally:
            if baseline_adapter is not None:
                baseline_adapter.close()

    any_mart_fail = any(mr.status == "FAIL" for mr in mart_results)
    any_cc_fail = any(cc.status == "FAIL" for cc in cross_checks)
    any_transport_fail = transport.status == "FAIL"

    if any_mart_fail or any_cc_fail or any_transport_fail or (require_baseline and not baseline_attached):
        overall: Literal["PASS", "UNVERIFIED_BASELINE", "FAIL"] = "FAIL"
    elif not baseline_attached:
        overall = "UNVERIFIED_BASELINE"
    else:
        overall = "PASS"

    export_dir.mkdir(parents=True, exist_ok=True)
    json_out = export_dir / "reconciliation_report.json"
    md_out = export_dir / "reconciliation_report.md"

    report = ReconciliationReport(
        generated_at_utc=datetime.now(UTC).isoformat(),
        duckdb_path=str(db_path),
        overall_status=overall,
        baseline_attached=baseline_attached,
        baseline_mode=baseline_mode,
        strict=strict,
        transport_parity=transport,
        mart_results=tuple(mart_results),
        cross_checks=cross_checks,
        json_path=str(json_out),
        markdown_path=str(md_out),
    )
    json_out.write_text(json.dumps(asdict(report), indent=2, default=str), encoding="utf-8")
    md_out.write_text(_render_markdown_report(report), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run contract-driven edu-oss Gold mart reconciliation.")
    parser.add_argument("--duckdb-path", default="", help="Override DuckDB lakehouse path.")
    parser.add_argument("--legacy-schema", default=os.getenv("LEGACY_SCHEMA", ""), help="Legacy DuckDB or SQL schema name.")
    parser.add_argument("--legacy-db", default=os.getenv("LEGACY_DB", ""), help="External legacy DuckDB file path.")
    parser.add_argument("--legacy-sql-uri", default=os.getenv("LEGACY_SQL_URI", ""), help="Read-only SQLAlchemy URI for SQL Server/Oracle/Postgres reporting baseline.")
    parser.add_argument("--offramp", default=os.getenv("OFFRAMP", ""), help="Directory containing baseline Parquet/CSV files.")
    parser.add_argument("--marts", default=os.getenv("MARTS", ""), help="Optional comma-separated mart filter.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero on variances or failed checks.")
    parser.add_argument("--require-baseline", action="store_true", help="Fail if no legacy baseline is attached.")
    parser.add_argument("--specs", default=str(DEFAULT_SPECS_PATH), help="Path to reconciliation_specs.yaml.")
    parser.add_argument("--out-dir", default=str(DEFAULT_EXPORT_DIR), help="Directory for reconciliation reports.")
    parser.add_argument("--sync-macros", action="store_true", help="Regenerate _generated_reconciliation_specs.sql from YAML.")
    parser.add_argument("--check-macros", action="store_true", help="Verify _generated_reconciliation_specs.sql matches YAML.")
    args = parser.parse_args(argv)

    if args.sync_macros:
        sync_or_check_reconciliation_macro(specs_path=Path(args.specs), check_only=False)
        print(f"Synced {DEFAULT_GENERATED_MACRO_PATH.relative_to(REPO_ROOT)}")
        return 0

    if args.check_macros:
        ok = sync_or_check_reconciliation_macro(specs_path=Path(args.specs), check_only=True)
        if not ok:
            print(
                f"ERROR: {DEFAULT_GENERATED_MACRO_PATH.relative_to(REPO_ROOT)} is out of sync with {args.specs}. "
                "Run `python eduoss/governance/reconcile.py --sync-macros`."
            )
            return 1
        return 0

    strict_flag = bool(args.strict or os.getenv("STRICT", "").strip().lower() in {"1", "true", "yes"})
    mart_tuple = tuple(m.strip() for m in args.marts.split(",") if m.strip())
    try:
        report = run_reconciliation(
            duckdb_path=Path(args.duckdb_path).expanduser() if args.duckdb_path.strip() else None,
            legacy_schema=args.legacy_schema,
            legacy_db=Path(args.legacy_db).expanduser() if args.legacy_db.strip() else None,
            legacy_sql_uri=args.legacy_sql_uri,
            offramp_dir=Path(args.offramp).expanduser() if args.offramp.strip() else None,
            marts=mart_tuple,
            strict=strict_flag,
            require_baseline=bool(args.require_baseline),
            specs_path=Path(args.specs),
            export_dir=Path(args.out_dir),
        )
    except FileNotFoundError as exc:
        print(f"Reconciliation skipped/failed: {exc} (run `make seed && make dbt-build` first).")
        return 1
    print(report.format_summary())
    if strict_flag and report.overall_status == "FAIL":
        return 1
    if args.require_baseline and not report.baseline_attached:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
