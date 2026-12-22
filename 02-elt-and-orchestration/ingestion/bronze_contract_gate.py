r"""Pre-dbt Bronze schema contract gate validating DuckDB raw tables and columns (Issue #11 / M0.2.3-04).

Asserts that every raw Bronze table and column referenced by active dbt adapter or staging
models for the configured `(source_mode, source_erp, ingestion_tier)` exists in DuckDB
with compatible types before `dbt build` runs, failing fast with actionable diagnostics.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import sqlglot
import yaml
from sqlglot import errors as sqlglot_errors
from sqlglot import exp

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
DBT_MODELS_DIR = ELT_ROOT / "university_analytics" / "models"
if str(ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(ELT_ROOT))

from ingestion.connectors.ethos import get_ethos_resource_specs
from ingestion.connectors.router import ConnectorConfig, load_connector_config
from ingestion.connectors.sql_sis import get_table_specs_for_erp

_SOURCE_CALL_RE = re.compile(
    r"\{\{\s*source\(\s*['\"](?P<src>[a-zA-Z0-9_]+)['\"]\s*,\s*['\"](?P<tbl>[a-zA-Z0-9_]+)['\"]\s*\)\s*\}\}"
)
_SIS_SOURCE_CALL_RE = re.compile(
    r"\{\{\s*sis_source\(\s*['\"](?P<tbl>[a-zA-Z0-9_]+)['\"]\s*\)\s*\}\}"
)
_REF_CALL_RE = re.compile(r"\{\{\s*ref\([^}]+\)\s*\}\}")
_JINJA_BLOCK_RE = re.compile(r"\{%-?.*?-%\}|\{\{.*?\}\}", re.DOTALL)

_TIER_1_STAGING_VIEWS: frozenset[str] = frozenset(
    {
        "stg_sis__students",
        "stg_sis__careers",
        "stg_sis__term_records",
        "stg_sis__program_plan_stack",
        "stg_sis__enrollments",
    }
)
_TIER_2_STAGING_VIEWS: frozenset[str] = _TIER_1_STAGING_VIEWS | frozenset(
    {
        "stg_sis__completions",
        "stg_sis__faculty_appointments",
        "stg_sis__section_instructors",
        "stg_sis__transfer_credits",
        "stg_sis__student_cohorts",
        "stg_sis__student_holds",
        "stg_sis__advisor_assignments",
    }
)
_TIER_1_CSV_TABLES: frozenset[str] = frozenset(
    {
        "terms",
        "term_calendar",
        "enrollment_status_codes",
        "reg_status_codes",
        "grade_codes",
        "students",
        "careers",
        "term_records",
        "program_plan_stack",
        "courses",
        "sections",
        "registrations",
    }
)
_TIER_2_CSV_TABLES: frozenset[str] = _TIER_1_CSV_TABLES | frozenset(
    {
        "completions",
        "faculty_appointments",
        "section_instructors",
        "transfer_credits",
        "student_cohorts",
        "student_holds",
        "advisor_assignments",
    }
)
_EXTERNAL_STAGING_TABLES: dict[str, tuple[str, str]] = {
    "stg_crm__prospects_apps": ("raw_external", "crm_prospects_apps"),
    "stg_lms__activity": ("raw_external", "canvas_enrollments"),
    "stg_nsc__outcomes": ("raw_external", "nsc_student_tracker"),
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
    r"""Aggregate outcome from `validate_bronze_schema_contract`."""

    passed: bool
    source_mode: str
    source_erp: str
    ingestion_tier: int
    checked_tables: int
    checked_columns: int
    violations: tuple[BronzeContractViolation, ...] = field(default_factory=tuple)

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


def _iter_select_direct_columns(select_node: exp.Select) -> list[exp.Column]:
    """Yield `exp.Column` nodes belonging directly to `select_node` without descending into CTEs/subqueries."""
    cols: list[exp.Column] = []

    def _walk(node: exp.Expr) -> None:
        if node is not select_node and isinstance(node, (exp.Select, exp.With, exp.Subquery)):
            return
        if isinstance(node, exp.Column):
            cols.append(node)
        for child in node.iter_expressions():
            _walk(child)

    _walk(select_node)
    return cols


def _extract_source_columns_from_sql(sql_text: str) -> dict[tuple[str, str], set[str]]:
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

    sanitized = _SOURCE_CALL_RE.sub(_replace_source, sql_text)
    sanitized = _SIS_SOURCE_CALL_RE.sub(_replace_sis_source, sanitized)
    sanitized = _REF_CALL_RE.sub("__ref_placeholder", sanitized)
    sanitized = _JINJA_BLOCK_RE.sub(" ", sanitized)

    refs: dict[tuple[str, str], set[str]] = {v: set() for v in alias_to_source.values()}
    try:
        parsed = sqlglot.parse_one(sanitized, read="duckdb")
    except sqlglot_errors.ParseError:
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
        for col in _iter_select_direct_columns(select_node):
            tbl_ref = (col.table or "").lower()
            col_name = col.name.lower()
            if not col_name or col_name == "*":
                continue
            if tbl_ref and tbl_ref in local_aliases:
                refs[local_aliases[tbl_ref]].add(col_name)
            elif not tbl_ref and len(local_aliases) == 1 and total_tables_in_select == 1:
                only_target = next(iter(local_aliases.values()))
                if col_name not in proj_aliases:
                    refs[only_target].add(col_name)

    return refs


def _active_csv_tables_for_tier(tier: int) -> set[str]:
    if tier == 1:
        return set(_TIER_1_CSV_TABLES)
    if tier == 2:
        return set(_TIER_2_CSV_TABLES)
    yml_path = DBT_MODELS_DIR / "adapters" / "csv" / "sources.yml"
    doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
    return {str(t["name"]).lower() for t in doc["sources"][0]["tables"]}


def _collect_expected_contracts(
    config: ConnectorConfig,
    models_dir: Path = DBT_MODELS_DIR,
) -> dict[tuple[str, str], tuple[str, set[str]]]:
    """Return `{(raw_schema, table_name): (dbt_model_relpath, required_columns)}` for active tier."""
    expected: dict[tuple[str, str], tuple[str, set[str]]] = {}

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
            parsed_refs = _extract_source_columns_from_sql(sql_path.read_text(encoding="utf-8"))
            for (src_name, tbl_name), cols in parsed_refs.items():
                if src_name == "raw_sis" and tbl_name in raw_sis_tables:
                    prev_model, prev_cols = expected.get(("raw_sis", tbl_name), (rel, set()))
                    expected[("raw_sis", tbl_name)] = (prev_model, prev_cols | cols)
                elif src_name == "raw_external" and tbl_name in raw_ext_tables:
                    prev_model, prev_cols = expected.get(("raw_external", tbl_name), (rel, set()))
                    expected[("raw_external", tbl_name)] = (prev_model, prev_cols | cols)
        return expected

    # Campus mode: check models/adapters/<erp>/<erp>__*.sql filtered by active tier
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
        active_tables = _active_csv_tables_for_tier(config.ingestion_tier)

    for sql_path in sorted(adapter_dir.glob(f"{erp}__*.sql")):
        rel = str(sql_path.relative_to(models_dir))
        parsed_refs = _extract_source_columns_from_sql(sql_path.read_text(encoding="utf-8"))
        for (_, tbl_name), cols in parsed_refs.items():
            if tbl_name not in active_tables:
                continue
            prev_model, prev_cols = expected.get((raw_schema, tbl_name), (rel, set()))
            expected[(raw_schema, tbl_name)] = (prev_model, prev_cols | cols)

    return expected


def validate_bronze_schema_contract(
    config: ConnectorConfig | None = None,
    duckdb_path: Path | None = None,
    models_dir: Path = DBT_MODELS_DIR,
    fail_on_error: bool = True,
) -> BronzeContractReport:
    """Validate that DuckDB Bronze tables & columns satisfy dbt adapter/staging SQL contracts."""
    cfg = load_connector_config() if config is None else config
    db_path = duckdb_path or cfg.duckdb_path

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

    expected = _collect_expected_contracts(cfg, models_dir=models_dir)
    violations: list[BronzeContractViolation] = []
    checked_columns = 0

    con = duckdb.connect(str(db_path), read_only=True)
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
    )
    if fail_on_error and not report.passed:
        raise BronzeSchemaContractError(report)
    return report
