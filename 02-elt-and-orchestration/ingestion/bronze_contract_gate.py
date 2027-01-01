r"""Pre-dbt Bronze schema contract gate, upstream probe & adapter scaffolder.

Loads abstract Bronze entity contracts from ``contracts/canonical_entities.yaml`` via
``ingestion.contract_registry``, verifies that every raw Bronze table and column
referenced by active dbt adapter or staging models exists in DuckDB before
``dbt build`` runs, and provides read-only upstream probing (``PROBE=1``) and
starter adapter scaffolding (``SCAFFOLD=<erp>``).
"""

from __future__ import annotations

import csv
import logging
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from eduoss.core.clients import connect_duckdb
import sqlglot
import yaml
from sqlglot import errors as sqlglot_errors
from sqlglot import exp

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
DBT_MODELS_DIR = ELT_ROOT / "university_analytics" / "models"
DBT_COMPILED_MODELS_DIR = (
    ELT_ROOT / "university_analytics" / "target" / "compiled" / "university_analytics" / "models"
)
if str(ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(ELT_ROOT))

from ingestion.connectors.ethos import get_ethos_resource_specs
from ingestion.connectors.router import ConnectorConfig, load_connector_config
from ingestion.connectors.sql_sis import get_table_specs_for_erp
from ingestion.contract_registry import CanonicalEntitiesRegistry, load_canonical_entities

LOGGER = logging.getLogger("eduoss.bronze_contract_gate")

_SOURCE_CALL_RE = re.compile(
    r"\{\{\s*source\(\s*['\"](?P<src>[a-zA-Z0-9_]+)['\"]\s*,\s*['\"](?P<tbl>[a-zA-Z0-9_]+)['\"]\s*\)\s*\}\}"
)
_SIS_SOURCE_CALL_RE = re.compile(
    r"\{\{\s*sis_source\(\s*['\"](?P<tbl>[a-zA-Z0-9_]+)['\"]\s*\)\s*\}\}"
)
_EXTERNAL_SOURCE_CALL_RE = re.compile(
    r"\{\{\s*external_source\(\s*['\"](?P<tbl>[a-zA-Z0-9_]+)['\"]\s*\)\s*\}\}"
)
_REF_CALL_RE = re.compile(r"\{\{\s*ref\([^}]+\)\s*\}\}")
_JINJA_BLOCK_RE = re.compile(r"\{%-?.*?-%\}|\{\{.*?\}\}", re.DOTALL)
_ERP_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")

_EXTERNAL_CONFIG_ENV_BY_TABLE: dict[str, str] = {
    "crm_prospects_apps": "SLATE_QUERY_URL",
    "canvas_enrollments": "CANVAS_BASE_URL",
    "canvas_submissions": "CANVAS_BASE_URL",
    "nsc_student_tracker": "NSC_BUCKET_URL",
    "powerfaids_cod_awards": "POWERFAIDS_BUCKET_URL",
}


@dataclass(frozen=True)
class BronzeContractViolation:
    r"""Single missing table, missing column, or incompatible type detected before dbt."""

    schema_name: str
    table_name: str
    column_name: str | None
    dbt_model: str
    reason: str
    remediation: str


@dataclass(frozen=True)
class BronzeContractReport:
    r"""Aggregate outcome from ``validate_bronze_schema_contract``."""

    passed: bool
    source_mode: str
    source_erp: str
    ingestion_tier: int
    checked_tables: int
    checked_columns: int
    violations: tuple[BronzeContractViolation, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    skipped_optional_tables: tuple[str, ...] = field(default_factory=tuple)

    def format_error(self) -> str:
        lines = [
            (
                f"[BRONZE CONTRACT GATE FAILED] mode={self.source_mode}, erp={self.source_erp}, "
                f"tier={self.ingestion_tier} ({len(self.violations)} violation(s)):"
            )
        ]
        for v in self.violations:
            target = f"{v.schema_name}.{v.table_name}" + (f".{v.column_name}" if v.column_name else "")
            lines.append(
                f"  - {target} (required by {v.dbt_model}): {v.reason} | Fix: {v.remediation}"
            )
        return "\n".join(lines)


class BronzeSchemaContractError(RuntimeError):
    """Raised when DuckDB Bronze tables fail pre-dbt schema contract validation."""

    def __init__(self, report: BronzeContractReport) -> None:
        self.report = report
        super().__init__(report.format_error())


@dataclass(frozen=True)
class UpstreamTableProbe:
    """Column coverage status for a single upstream table or CSV drop file."""

    source_name: str
    status: str
    expected_columns: tuple[str, ...]
    present_columns: tuple[str, ...]
    missing_columns: tuple[str, ...]
    extra_columns: tuple[str, ...]


@dataclass(frozen=True)
class UpstreamProbeReport:
    """Aggregate read-only upstream connector coverage report (``PROBE=1``)."""

    passed: bool
    source_mode: str
    source_erp: str
    ingestion_tier: int
    probe_backend: str
    checked_tables: int
    coverage_pct: float
    tables: tuple[UpstreamTableProbe, ...] = field(default_factory=tuple)

    def format_summary(self) -> str:
        """Render a human-readable upstream probe summary table."""
        status_word = "PASSED" if self.passed else "GAPS DETECTED"
        lines = [
            (
                f"Upstream contract probe {status_word} "
                f"(backend={self.probe_backend}, mode={self.source_mode}, erp={self.source_erp}, "
                f"tier={self.ingestion_tier}, tables={self.checked_tables}, coverage={self.coverage_pct:.1f}%)"
            )
        ]
        for tbl in self.tables:
            missing_note = f" missing={list(tbl.missing_columns)}" if tbl.missing_columns else ""
            lines.append(
                f"  - [{tbl.status}] {tbl.source_name}: "
                f"{len(tbl.present_columns)}/{len(tbl.expected_columns)} cols{missing_note}"
            )
        return "\n".join(lines)


def _iter_select_direct_columns(select_node: exp.Select) -> list[tuple[exp.Column, bool]]:
    """Yield ``(exp.Column, is_post_projection)`` belonging directly to ``select_node``.

    ``is_post_projection`` is ``True`` inside ``GROUP BY``, ``HAVING``, and ``ORDER BY``
    where unqualified names may reference ``SELECT`` output aliases rather than
    upstream table columns, and ``False`` inside ``SELECT``, ``WHERE``, and ``JOIN``.
    """
    post_nodes = {
        id(select_node.args[k])
        for k in ("group", "having", "order")
        if select_node.args.get(k) is not None
    }
    cols: list[tuple[exp.Column, bool]] = []

    def _walk(node: exp.Expr, post_proj: bool) -> None:
        if node is not select_node and isinstance(node, (exp.Select, exp.With, exp.Subquery)):
            return
        cur_post = post_proj or (id(node) in post_nodes)
        if isinstance(node, exp.Column):
            cols.append((node, cur_post))
        for child in node.iter_expressions():
            _walk(child, cur_post)

    _walk(select_node, False)
    return cols


def _extract_source_columns_from_sql(
    sql_text: str,
    *,
    model_label: str = "<sql>",
    warnings: list[str] | None = None,
    compiled_sql_path: Path | None = None,
) -> dict[tuple[str, str], set[str]]:
    """Parse Jinja+DuckDB SQL using sqlglot to map `(source_name, table_name)` -> referenced columns."""
    alias_to_source: dict[str, tuple[str, str]] = {}
    counter = 0

    def _replace_source(m: re.Match[str]) -> str:
        nonlocal counter
        counter += 1
        key = (m.group("src").lower(), m.group("tbl").lower())
        placeholder = f"__src_{counter}_{key[0]}_{key[1]}"
        alias_to_source[placeholder] = key
        return placeholder

    def _replace_sis_source(m: re.Match[str]) -> str:
        nonlocal counter
        counter += 1
        key = ("raw_sis", m.group("tbl").lower())
        placeholder = f"__sis_{counter}_{key[1]}"
        alias_to_source[placeholder] = key
        return placeholder

    def _replace_external_source(m: re.Match[str]) -> str:
        nonlocal counter
        counter += 1
        key = ("raw_external", m.group("tbl").lower())
        placeholder = f"__ext_{counter}_{key[1]}"
        alias_to_source[placeholder] = key
        return placeholder

    sanitized = _SOURCE_CALL_RE.sub(_replace_source, sql_text)
    sanitized = _SIS_SOURCE_CALL_RE.sub(_replace_sis_source, sanitized)
    sanitized = _EXTERNAL_SOURCE_CALL_RE.sub(_replace_external_source, sanitized)
    sanitized = _REF_CALL_RE.sub("__ref_placeholder", sanitized)
    sanitized = _JINJA_BLOCK_RE.sub(" ", sanitized)

    refs: dict[tuple[str, str], set[str]] = {v: set() for v in alias_to_source.values()}
    try:
        parsed = sqlglot.parse_one(sanitized, read="duckdb")
    except sqlglot_errors.ParseError as exc:
        if compiled_sql_path is not None and compiled_sql_path.is_file():
            try:
                parsed = sqlglot.parse_one(compiled_sql_path.read_text(encoding="utf-8"), read="duckdb")
            except sqlglot_errors.ParseError as comp_exc:
                msg = f"AST parse fallback failed for {model_label}: {comp_exc}"
                LOGGER.warning(msg)
                if warnings is not None:
                    warnings.append(msg)
                return refs
        else:
            msg = f"AST parse incomplete for {model_label} after Jinja stripping: {exc}"
            LOGGER.warning(msg)
            if warnings is not None:
                warnings.append(msg)
            return refs

    for select_node in parsed.find_all(exp.Select):
        local_aliases: dict[str, tuple[str, str]] = {}
        total_tables_in_select = 0
        from_clause = select_node.args.get("from_")
        if from_clause is not None:
            for tbl in from_clause.find_all(exp.Table):
                total_tables_in_select += 1
                tname = tbl.name.lower()
                if tname in alias_to_source:
                    alias = (tbl.alias or tname).lower()
                    local_aliases[alias] = alias_to_source[tname]
        for join_node in select_node.args.get("joins") or []:
            for tbl in join_node.find_all(exp.Table):
                total_tables_in_select += 1
                tname = tbl.name.lower()
                if tname in alias_to_source:
                    alias = (tbl.alias or tname).lower()
                    local_aliases[alias] = alias_to_source[tname]

        if not local_aliases:
            continue

        proj_aliases = {
            expr.alias.lower()
            for expr in select_node.expressions
            if isinstance(expr, exp.Alias) and expr.alias
        }
        for col, is_post_proj in _iter_select_direct_columns(select_node):
            tbl_ref = (col.table or "").lower()
            col_name = col.name.lower()
            if not col_name or col_name == "*":
                continue
            if tbl_ref and tbl_ref in local_aliases:
                refs[local_aliases[tbl_ref]].add(col_name)
            elif not tbl_ref and len(local_aliases) == 1 and total_tables_in_select == 1:
                only_target = next(iter(local_aliases.values()))
                if not is_post_proj or col_name not in proj_aliases:
                    refs[only_target].add(col_name)

    return refs


def _active_csv_tables_for_tier(
    tier: int,
    registry: CanonicalEntitiesRegistry | None = None,
) -> set[str]:
    reg = load_canonical_entities() if registry is None else registry
    if tier in (1, 2):
        return reg.csv_tables_for_tier(tier)
    yml_path = DBT_MODELS_DIR / "adapters" / "csv" / "sources.yml"
    doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
    return {str(t["name"]).lower() for t in doc["sources"][0]["tables"]}


def _collect_expected_contracts(
    config: ConnectorConfig,
    models_dir: Path = DBT_MODELS_DIR,
    registry: CanonicalEntitiesRegistry | None = None,
    warnings: list[str] | None = None,
    present_tables: set[tuple[str, str]] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[tuple[str, str], tuple[str, set[str]]], list[str]]:
    """Return `(expected_map, skipped_optional)` for active mode, ERP, and tier."""
    reg = load_canonical_entities() if registry is None else registry
    expected: dict[tuple[str, str], tuple[str, set[str]]] = {}
    skipped_optional: list[str] = []
    env_map = os.environ if env is None else env

    if config.source_mode == "synthetic":
        stg_dir = models_dir / "staging"
        sources_doc = yaml.safe_load((stg_dir / "sources.yml").read_text(encoding="utf-8")) or {}
        raw_sis_tables = {
            str(t["name"]).lower()
            for src in sources_doc.get("sources", [])
            if src["name"] == "raw_sis"
            for t in src.get("tables", [])
        }
        raw_ext_tables = {
            str(t["name"]).lower()
            for src in sources_doc.get("sources", [])
            if src["name"] == "raw_external"
            for t in src.get("tables", [])
        }
        for sql_path in sorted(stg_dir.glob("stg_*.sql")):
            rel = str(sql_path.relative_to(models_dir))
            parsed_refs = _extract_source_columns_from_sql(
                sql_path.read_text(encoding="utf-8"),
                model_label=rel,
                warnings=warnings,
                compiled_sql_path=DBT_COMPILED_MODELS_DIR / rel,
            )
            for (src_name, tbl_name), cols in parsed_refs.items():
                entity = reg.get_entity(tbl_name)
                if entity is not None and entity.tier > config.ingestion_tier:
                    continue
                if src_name == "raw_sis" and tbl_name in raw_sis_tables:
                    prev_model, prev_cols = expected.get(("raw_sis", tbl_name), (rel, set()))
                    expected[("raw_sis", tbl_name)] = (prev_model, prev_cols | cols)
                elif src_name == "raw_external" and tbl_name in raw_ext_tables:
                    env_key = _EXTERNAL_CONFIG_ENV_BY_TABLE.get(tbl_name, "")
                    is_configured = bool(env_key and env_map.get(env_key, "").strip())
                    is_present = present_tables is not None and ("raw_external", tbl_name) in present_tables
                    is_opt = entity.optional if entity is not None else True
                    if not is_opt or is_configured or is_present:
                        prev_model, prev_cols = expected.get(("raw_external", tbl_name), (rel, set()))
                        expected[("raw_external", tbl_name)] = (prev_model, prev_cols | cols)
                    else:
                        skipped_optional.append(f"raw_external.{tbl_name}")
        return expected, sorted(set(skipped_optional))

    erp = config.source_erp
    raw_schema = config.raw_schema
    adapter_dir = models_dir / "adapters" / erp
    if erp == "banner":
        active_tables = {
            spec.table_name.lower()
            for spec in get_table_specs_for_erp("banner", config.ingestion_tier)
        }
    elif erp == "peoplesoft":
        active_tables = {
            spec.table_name.lower()
            for spec in get_table_specs_for_erp("peoplesoft", config.ingestion_tier)
        }
    elif erp == "jenzabar":
        active_tables = {
            spec.table_name.lower()
            for spec in get_table_specs_for_erp("jenzabar", config.ingestion_tier)
        }
    elif erp == "ethos":
        active_tables = {
            spec.table_name.lower() for spec in get_ethos_resource_specs(config.ingestion_tier)
        }
    else:
        active_tables = _active_csv_tables_for_tier(config.ingestion_tier, registry=reg)

    for sql_path in sorted(adapter_dir.glob(f"{erp}__*.sql")):
        rel = str(sql_path.relative_to(models_dir))
        parsed_refs = _extract_source_columns_from_sql(
            sql_path.read_text(encoding="utf-8"),
            model_label=rel,
            warnings=warnings,
            compiled_sql_path=DBT_COMPILED_MODELS_DIR / rel,
        )
        for (_, tbl_name), cols in parsed_refs.items():
            if tbl_name not in active_tables:
                continue
            prev_model, prev_cols = expected.get((raw_schema, tbl_name), (rel, set()))
            expected[(raw_schema, tbl_name)] = (prev_model, prev_cols | cols)

    if config.ingestion_tier >= 3:
        stg_dir = models_dir / "staging"
        ext_map = reg.external_staging_map()
        for model_name in sorted(ext_map):
            sql_path = stg_dir / f"{model_name}.sql"
            if not sql_path.is_file():
                continue
            rel = str(sql_path.relative_to(models_dir))
            parsed_refs = _extract_source_columns_from_sql(
                sql_path.read_text(encoding="utf-8"),
                model_label=rel,
                warnings=warnings,
                compiled_sql_path=DBT_COMPILED_MODELS_DIR / rel,
            )
            for (src_name, tbl_name), cols in parsed_refs.items():
                if src_name != "raw_external":
                    continue
                env_key = _EXTERNAL_CONFIG_ENV_BY_TABLE.get(tbl_name, "")
                is_configured = bool(env_key and env_map.get(env_key, "").strip())
                is_present = present_tables is not None and ("raw_external", tbl_name) in present_tables
                if is_configured or is_present:
                    prev_model, prev_cols = expected.get(("raw_external", tbl_name), (rel, set()))
                    expected[("raw_external", tbl_name)] = (prev_model, prev_cols | cols)
                else:
                    skipped_optional.append(f"raw_external.{tbl_name}")

    return expected, sorted(set(skipped_optional))


def validate_bronze_schema_contract(
    config: ConnectorConfig | None = None,
    duckdb_path: Path | None = None,
    models_dir: Path = DBT_MODELS_DIR,
    fail_on_error: bool = True,
    registry: CanonicalEntitiesRegistry | None = None,
) -> BronzeContractReport:
    """Validate that DuckDB Bronze tables & columns satisfy dbt adapter/staging SQL contracts."""
    cfg = load_connector_config() if config is None else config
    db_path = duckdb_path or cfg.duckdb_path
    reg = load_canonical_entities() if registry is None else registry

    if not db_path.exists():
        report = BronzeContractReport(
            passed=False,
            source_mode=cfg.source_mode,
            source_erp=cfg.source_erp,
            ingestion_tier=cfg.ingestion_tier,
            checked_tables=0,
            checked_columns=0,
            violations=(
                BronzeContractViolation(
                    schema_name=cfg.raw_schema,
                    table_name="*",
                    column_name=None,
                    dbt_model="all",
                    reason=f"DuckDB file does not exist at {db_path}.",
                    remediation="Run Bronze ingestion (`dlt_sis_bronze.py` or campus connector) before `dbt build`.",
                ),
            ),
        )
        if fail_on_error:
            raise BronzeSchemaContractError(report)
        return report

    con = connect_duckdb(db_path, read_only=True)
    try:
        rows = con.execute(
            """
            SELECT LOWER(table_schema) AS s, LOWER(table_name) AS t, LOWER(column_name) AS c
            FROM information_schema.columns
            """
        ).fetchall()
    finally:
        con.close()

    actual_cols: dict[tuple[str, str], set[str]] = {}
    for s_name, t_name, c_name in rows:
        actual_cols.setdefault((str(s_name), str(t_name)), set()).add(str(c_name))

    parse_warnings: list[str] = []
    expected, skipped_optional = _collect_expected_contracts(
        cfg,
        models_dir=models_dir,
        registry=reg,
        warnings=parse_warnings,
        present_tables=set(actual_cols),
    )
    violations: list[BronzeContractViolation] = []
    checked_columns = 0

    for (schema_name, table_name), (dbt_model, req_cols) in sorted(expected.items()):
        present_cols = actual_cols.get((schema_name, table_name))
        if present_cols is None:
            violations.append(
                BronzeContractViolation(
                    schema_name=schema_name,
                    table_name=table_name,
                    column_name=None,
                    dbt_model=dbt_model,
                    reason=f"Required Bronze table '{schema_name}.{table_name}' is missing.",
                    remediation=(
                        f"Verify SOURCE_ERP={cfg.source_erp}, INGESTION_TIER={cfg.ingestion_tier}, "
                        "and upstream connector extraction for this table."
                    ),
                )
            )
            continue

        for col_name in sorted(req_cols):
            checked_columns += 1
            if col_name not in present_cols:
                violations.append(
                    BronzeContractViolation(
                        schema_name=schema_name,
                        table_name=table_name,
                        column_name=col_name,
                        dbt_model=dbt_model,
                        reason=f"Required column '{col_name}' is missing from '{schema_name}.{table_name}'.",
                        remediation=(
                            f"Add '{col_name}' to upstream extraction (`included_columns` / adapter view) "
                            "or check ERP permissions for this field."
                        ),
                    )
                )

    report = BronzeContractReport(
        passed=len(violations) == 0,
        source_mode=cfg.source_mode,
        source_erp=cfg.source_erp,
        ingestion_tier=cfg.ingestion_tier,
        checked_tables=len(expected),
        checked_columns=checked_columns,
        violations=tuple(violations),
        warnings=tuple(parse_warnings),
        skipped_optional_tables=tuple(skipped_optional),
    )
    if fail_on_error and not report.passed:
        raise BronzeSchemaContractError(report)
    return report


def probe_upstream_sources(
    config: ConnectorConfig | None = None,
    *,
    csv_dir: Path | None = None,
    sql_uri: str | None = None,
    duckdb_path: Path | None = None,
    models_dir: Path = DBT_MODELS_DIR,
    registry: CanonicalEntitiesRegistry | None = None,
) -> UpstreamProbeReport:
    """Perform read-only upstream schema introspection against configured connectors (``PROBE=1``)."""
    cfg = load_connector_config() if config is None else config
    reg = load_canonical_entities() if registry is None else registry
    resolved_csv = csv_dir or (
        Path(os.getenv("CAMPUS_CSV_DIR", "")).expanduser()
        if os.getenv("CAMPUS_CSV_DIR", "").strip()
        else None
    )
    resolved_sql_uri = (sql_uri or os.getenv("CAMPUS_SQL_URI", "")).strip()

    probe_backend = "duckdb"
    actual_cols: dict[str, set[str]] = {}
    expected_map: dict[str, set[str]] = {}

    if cfg.source_mode == "campus" and cfg.source_erp == "csv" and resolved_csv is not None:
        probe_backend = "csv"
        csv_expected, _ = _collect_expected_contracts(cfg, models_dir=models_dir, registry=reg)
        for (schema_name, tbl_name), (_, cols) in csv_expected.items():
            if schema_name == "raw_csv":
                expected_map[tbl_name] = cols
        if resolved_csv.is_dir():
            for csv_file in sorted(resolved_csv.glob("*.csv")):
                clean_name = re.sub(r"[^a-zA-Z0-9]+", "_", csv_file.stem.strip()).strip("_").lower()
                with csv_file.open("r", encoding="utf-8", newline="") as fh:
                    header = next(csv.reader(fh), [])
                actual_cols[clean_name] = {
                    re.sub(r"[^a-zA-Z0-9]+", "_", str(c).strip()).strip("_").lower()
                    for c in header
                    if str(c).strip()
                }
    elif cfg.source_mode == "campus" and cfg.source_erp in {"banner", "peoplesoft", "jenzabar"} and resolved_sql_uri:
        probe_backend = "sql"
        import sqlalchemy as sa

        if cfg.source_erp == "banner":
            sql_erp: Literal["banner", "peoplesoft", "jenzabar"] = "banner"
        elif cfg.source_erp == "peoplesoft":
            sql_erp = "peoplesoft"
        else:
            sql_erp = "jenzabar"
        for spec in get_table_specs_for_erp(sql_erp, cfg.ingestion_tier):
            expected_map[spec.table_name.lower()] = {c.lower() for c in spec.included_columns}
        engine = sa.create_engine(resolved_sql_uri)
        try:
            insp = sa.inspect(engine)
            schema_arg = os.getenv("CAMPUS_SQL_SCHEMA", "").strip() or None
            for raw_tbl in insp.get_table_names(schema=schema_arg):
                col_defs = insp.get_columns(raw_tbl, schema=schema_arg)
                actual_cols[raw_tbl.lower()] = {str(c["name"]).lower() for c in col_defs}
        finally:
            engine.dispose()
    else:
        db_target = duckdb_path or cfg.duckdb_path
        if db_target.exists():
            con = connect_duckdb(db_target, read_only=True)
            try:
                rows = con.execute(
                    "SELECT LOWER(table_schema), LOWER(table_name), LOWER(column_name) FROM information_schema.columns"
                ).fetchall()
            finally:
                con.close()
            for s_name, t_name, c_name in rows:
                actual_cols.setdefault(f"{s_name}.{t_name}", set()).add(str(c_name))
        contracts, _ = _collect_expected_contracts(cfg, models_dir=models_dir, registry=reg)
        for (s_name, t_name), (_, cols) in contracts.items():
            expected_map[f"{s_name}.{t_name}"] = cols

    table_results: list[UpstreamTableProbe] = []
    total_expected = 0
    total_present = 0
    all_ok = bool(expected_map)

    for src_name, exp_cols in sorted(expected_map.items()):
        present = actual_cols.get(src_name)
        total_expected += len(exp_cols)
        if present is None:
            all_ok = False
            table_results.append(
                UpstreamTableProbe(
                    source_name=src_name,
                    status="MISSING_TABLE",
                    expected_columns=tuple(sorted(exp_cols)),
                    present_columns=(),
                    missing_columns=tuple(sorted(exp_cols)),
                    extra_columns=(),
                )
            )
            continue

        matched = exp_cols & present
        missing = sorted(exp_cols - present)
        extra = sorted(present - exp_cols)
        total_present += len(matched)
        status = "OK" if not missing else "MISSING_COLUMNS"
        if missing:
            all_ok = False
        table_results.append(
            UpstreamTableProbe(
                source_name=src_name,
                status=status,
                expected_columns=tuple(sorted(exp_cols)),
                present_columns=tuple(sorted(matched)),
                missing_columns=tuple(missing),
                extra_columns=tuple(extra),
            )
        )

    coverage = 100.0 if total_expected == 0 else (100.0 * total_present / total_expected)
    return UpstreamProbeReport(
        passed=all_ok,
        source_mode=cfg.source_mode,
        source_erp=cfg.source_erp,
        ingestion_tier=cfg.ingestion_tier,
        probe_backend=probe_backend,
        checked_tables=len(table_results),
        coverage_pct=coverage,
        tables=tuple(table_results),
    )


def scaffold_adapter_files(
    erp: str,
    out_dir: Path | None = None,
    *,
    ingestion_tier: int = 3,
    registry: CanonicalEntitiesRegistry | None = None,
) -> tuple[Path, list[Path]]:
    """Generate starter dbt adapter SQL views, ``sources.yml``, and crosswalk CSV skeletons."""
    slug = erp.strip().lower()
    if not _ERP_SLUG_RE.fullmatch(slug):
        raise ValueError(f"Invalid ERP slug {erp!r}; expected lowercase identifier matching ^[a-z][a-z0-9_]{{1,31}}$.")

    reg = load_canonical_entities() if registry is None else registry
    target_dir = out_dir or (REPO_ROOT / "data" / "exports" / "scaffold" / slug)
    adapter_dir = target_dir / "models" / f"raw_{slug}_adapter"
    seeds_dir = target_dir / "seeds"
    adapter_dir.mkdir(parents=True, exist_ok=True)
    seeds_dir.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []
    entities = reg.entities_for_tier(ingestion_tier, schema_name="raw_sis")

    sources_doc = {
        "version": 2,
        "sources": [
            {
                "name": f"raw_{slug}",
                "schema": f"{{{{ env_var('DBT_RAW_{slug.upper()}_SCHEMA', 'raw_{slug}') }}}}",
                "tables": [{"name": spec.csv_alias or ename} for ename, spec in entities.items()],
            }
        ],
    }
    sources_path = adapter_dir / "sources.yml"
    sources_path.write_text(yaml.safe_dump(sources_doc, sort_keys=False), encoding="utf-8")
    written.append(sources_path)

    for ename, spec in entities.items():
        raw_tbl = spec.csv_alias or ename
        proj_lines = [
            f"    cast(null as {col.sql_type.lower()}) as {col.name.lower()}"
            for col in spec.columns
        ]
        sql_body = (
            "select\n"
            + ",\n".join(proj_lines)
            + f"\nfrom {{{{ source('raw_{slug}', '{raw_tbl}') }}}}\nwhere 1 = 0\n"
        )
        view_path = adapter_dir / f"{slug}__{ename}.sql"
        view_path.write_text(sql_body, encoding="utf-8")
        written.append(view_path)

    skeleton_seeds: dict[str, list[str]] = {
        "seed_campuses.csv": [
            "campus_code",
            "campus_name",
            "institution_code",
            "ipeds_unitid",
            "opeid",
            "state_campus_code",
            "is_main_campus",
            "is_online_campus",
            "is_active",
        ],
        "seed_reg_status_crosswalk.csv": [
            "reg_status_code",
            "reg_status_desc",
            "counts_in_census",
            "is_withdrawn",
            "is_dropped",
        ],
        "seed_enrollment_status_crosswalk.csv": [
            "enrollment_status_code",
            "enrollment_status_desc",
            "counts_as_enrolled",
            "counts_in_census",
            "is_term_withdrawal",
        ],
        "seed_residency_crosswalk.csv": [
            "residency_code",
            "residency_desc",
            "slds_residency_code",
            "tuition_tier_code",
        ],
    }
    for fname, headers in skeleton_seeds.items():
        fpath = seeds_dir / fname
        with fpath.open("w", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow(headers)
        written.append(fpath)

    return target_dir, written
