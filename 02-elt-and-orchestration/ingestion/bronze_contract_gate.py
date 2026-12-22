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
        """Render a human-readable multi-line diagnostic report for contract violations.

        Returns:
            Formatted summary listing mode, ERP, tier, and per-violation remediation.
        """
        lines = [
            (
                f"[BRONZE CONTRACT GATE FAILED] mode={self.source_mode}, erp={self.source_erp}, "
                f"tier={self.ingestion_tier} ({len(self.violations)} violation(s)):"
            )
        ]
        # Append one actionable line per missing table/column with its referencing dbt model.
        for v in self.violations:
            # Format dotted schema.table[.column] identifier and append remediation text.
            target = f"{v.schema_name}.{v.table_name}" + (f".{v.column_name}" if v.column_name else "")
            lines.append(
                f"  - {target} (required by {v.dbt_model}): {v.reason} | Fix: {v.remediation}"
            )
        return "\n".join(lines)


class BronzeSchemaContractError(RuntimeError):
    """Raised when DuckDB Bronze tables fail pre-dbt schema contract validation."""

    def __init__(self, report: BronzeContractReport) -> None:
        """Store the structured ``BronzeContractReport`` and initialize ``RuntimeError``.

        Args:
            report: Structured Bronze schema contract violation report.
        """
        self.report = report
        super().__init__(report.format_error())


def _iter_select_direct_columns(select_node: exp.Select) -> list[exp.Column]:
    """Collect ``sqlglot.exp.Column`` references directly owned by a ``SELECT``.

    Stops recursion at nested ``Select``, ``With``, and ``Subquery`` boundaries
    so inner CTE/subquery column names are resolved against their own local
    ``FROM``/``JOIN`` table aliases instead of leaking outward.

    Args:
        select_node: A ``sqlglot.exp.Select`` AST node.

    Returns:
        List of ``exp.Column`` AST nodes scoped directly to ``select_node``.
    """
    cols: list[exp.Column] = []

    def _walk(node: exp.Expr) -> None:
        """Recursively collect ``exp.Column`` nodes while stopping at nested query scopes.

        Args:
            node: Current ``sqlglot`` expression node inside ``select_node``.
        """
        # Do not descend into child SELECT/WITH/Subquery nodes (they resolve their own aliases).
        if node is not select_node and isinstance(node, (exp.Select, exp.With, exp.Subquery)):
            return
        if isinstance(node, exp.Column):
            cols.append(node)
        # Walk direct expression children (WHERE, projections, JOIN ON, GROUP BY).
        for child in node.iter_expressions():
            _walk(child)

    _walk(select_node)
    return cols


def _extract_source_columns_from_sql(sql_text: str) -> dict[tuple[str, str], set[str]]:
    """Parse Jinja + DuckDB SQL to extract referenced columns per ``source()``.

    Substitutes ``{{ source('src', 'tbl') }}`` and ``{{ sis_source('tbl') }}``
    macros with deterministic dummy table identifiers so ``sqlglot`` can parse the
    SQL AST without invoking dbt's Jinja compiler, then maps qualified and
    unqualified column references back to ``(source_name, table_name)``.

    Args:
        sql_text: Raw dbt model SQL file contents.

    Returns:
        Mapping ``{(source_name, table_name): {column_name, ...}}`` in lowercase.
    """
    alias_to_source: dict[str, tuple[str, str]] = {}
    counter = 0

    def _replace_source(m: re.Match[str]) -> str:
        """Substitute ``{{ source(src, tbl) }}`` with a unique SQL placeholder table.

        Args:
            m: Regex match containing named ``src`` and ``tbl`` groups.

        Returns:
            Deterministic dummy table identifier registered in ``alias_to_source``.
        """
        nonlocal counter
        counter += 1
        key = (m.group("src").lower(), m.group("tbl").lower())
        # Encode counter + source/table into placeholder so sqlglot parses it cleanly.
        placeholder = f"__src_{counter}_{key[0]}_{key[1]}"
        alias_to_source[placeholder] = key
        return placeholder

    def _replace_sis_source(m: re.Match[str]) -> str:
        """Substitute ``{{ sis_source(tbl) }}`` with a unique ``raw_sis`` SQL placeholder.

        Args:
            m: Regex match containing the named ``tbl`` group.

        Returns:
            Deterministic dummy table identifier registered in ``alias_to_source``.
        """
        nonlocal counter
        counter += 1
        key = ("raw_sis", m.group("tbl").lower())
        # Map `sis_source(...)` macro directly to the `raw_sis` Bronze schema.
        placeholder = f"__sis_{counter}_{key[1]}"
        alias_to_source[placeholder] = key
        return placeholder

    # Replace Jinja macros with valid SQL identifiers before handing SQL to sqlglot;
    # any remaining Jinja blocks (e.g. `{{ config(...) }}`) are blanked out.
    sanitized = _SOURCE_CALL_RE.sub(_replace_source, sql_text)
    sanitized = _SIS_SOURCE_CALL_RE.sub(_replace_sis_source, sanitized)
    sanitized = _REF_CALL_RE.sub("__ref_placeholder", sanitized)
    sanitized = _JINJA_BLOCK_RE.sub(" ", sanitized)

    # Pre-seed output map for every source table found by regex before AST parsing.
    refs: dict[tuple[str, str], set[str]] = {v: set() for v in alias_to_source.values()}
    try:
        # Parse sanitized SQL under DuckDB dialect into a `sqlglot` AST.
        parsed = sqlglot.parse_one(sanitized, read="duckdb")
    except sqlglot_errors.ParseError:
        return refs

    # Walk each SELECT expression in the AST to bind local table aliases to source pairs.
    for select_node in parsed.find_all(exp.Select):
        local_aliases: dict[str, tuple[str, str]] = {}
        total_tables_in_select = 0
        # Inspect the `FROM` clause to map table aliases (`src_tbl AS a`) to source pairs.
        from_clause = select_node.args.get("from_")
        if from_clause is not None:
            # Walk table references in FROM to bind placeholder names to `(schema, table)`.
            for tbl in from_clause.find_all(exp.Table):
                total_tables_in_select += 1
                tname = tbl.name.lower()
                # Register placeholder table alias if `FROM` references a dbt source().
                if tname in alias_to_source:
                    alias = (tbl.alias or tname).lower()
                    local_aliases[alias] = alias_to_source[tname]
        # Also inspect any `JOIN` clauses within the same `SELECT` scope.
        for join_node in select_node.args.get("joins") or []:
            # Traverse joined table AST nodes inside this JOIN clause.
            for tbl in join_node.find_all(exp.Table):
                total_tables_in_select += 1
                # Lowercase table name for case-insensitive source-map lookup.
                tname = tbl.name.lower()
                # Register joined placeholder aliases identically to FROM aliases.
                if tname in alias_to_source:
                    alias = (tbl.alias or tname).lower()
                    local_aliases[alias] = alias_to_source[tname]

        # Skip SELECT blocks that reference only CTEs or `ref()` models, not raw sources.
        if not local_aliases:
            continue

        # Exclude `SELECT ... AS alias` output names so ORDER BY / GROUP BY aliases
        # are not mistaken for missing upstream Bronze source columns.
        proj_aliases = {
            expr.alias.lower()
            for expr in select_node.expressions
            if isinstance(expr, exp.Alias) and expr.alias
        }
        # Attribute qualified (`alias.col`) and unambiguous unqualified columns to sources.
        for col in _iter_select_direct_columns(select_node):
            tbl_ref = (col.table or "").lower()
            col_name = col.name.lower()
            # Skip wildcard `*` projections and empty column names.
            if not col_name or col_name == "*":
                continue
            # Qualified column (`alias.col`) maps directly to its table's source pair.
            if tbl_ref and tbl_ref in local_aliases:
                refs[local_aliases[tbl_ref]].add(col_name)
            # Unqualified column is only unambiguous when SELECT has a single source table.
            elif not tbl_ref and len(local_aliases) == 1 and total_tables_in_select == 1:
                only_target = next(iter(local_aliases.values()))
                # Ignore output alias references (e.g., `ORDER BY alias`).
                if col_name not in proj_aliases:
                    refs[only_target].add(col_name)

    return refs


def _active_csv_tables_for_tier(tier: int) -> set[str]:
    """Return expected raw CSV table names allowed for the configured ingestion tier.

    Args:
        tier: Progressive ingestion tier (``1`` core, ``2`` mid, ``3`` full).

    Returns:
        Lowercase set of CSV source table names.
    """
    if tier == 1:
        return set(_TIER_1_CSV_TABLES)
    if tier == 2:
        return set(_TIER_2_CSV_TABLES)
    # Tier 3 inspects all declared tables in the CSV adapter `sources.yml`.
    yml_path = DBT_MODELS_DIR / "adapters" / "csv" / "sources.yml"
    doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
    return {str(t["name"]).lower() for t in doc["sources"][0]["tables"]}


def _collect_expected_contracts(
    config: ConnectorConfig,
    models_dir: Path = DBT_MODELS_DIR,
) -> dict[tuple[str, str], tuple[str, set[str]]]:
    """Collect expected Bronze ``(schema, table) -> (model_path, cols)`` contracts.

    Args:
        config: Active connector configuration (synthetic vs. campus ERP + tier).
        models_dir: Path to dbt ``university_analytics/models``.

    Returns:
        Mapping from ``(raw_schema, table_name)`` to ``(first_referencing_model,
        required_column_names)``.
    """
    expected: dict[tuple[str, str], tuple[str, set[str]]] = {}

    if config.source_mode == "synthetic":
        stg_dir = models_dir / "staging"
        # Parse `staging/sources.yml` to separate `raw_sis` and `raw_external` source tables.
        sources_doc = yaml.safe_load((stg_dir / "sources.yml").read_text(encoding="utf-8")) or {}
        # Collect declared `raw_sis` table names from dbt sources YAML.
        raw_sis_tables = {
            # Normalize table names to lowercase for case-insensitive DuckDB lookup.
            str(t["name"]).lower()
            for src in sources_doc.get("sources", [])
            if src["name"] == "raw_sis"
            for t in src.get("tables", [])
        }
        # Collect declared `raw_external` table names from dbt sources YAML.
        raw_ext_tables = {
            # Normalize external table names to lowercase for case-insensitive DuckDB lookup.
            str(t["name"]).lower()
            for src in sources_doc.get("sources", [])
            if src["name"] == "raw_external"
            for t in src.get("tables", [])
        }
        # Union required columns across every `stg_*.sql` model referencing each Bronze table.
        for sql_path in sorted(stg_dir.glob("stg_*.sql")):
            rel = str(sql_path.relative_to(models_dir))
            parsed_refs = _extract_source_columns_from_sql(sql_path.read_text(encoding="utf-8"))
            # Merge SQL-referenced columns into the `(schema, table)` expectation map.
            for (src_name, tbl_name), cols in parsed_refs.items():
                if src_name == "raw_sis" and tbl_name in raw_sis_tables:
                    prev_model, prev_cols = expected.get(("raw_sis", tbl_name), (rel, set()))
                    expected[("raw_sis", tbl_name)] = (prev_model, prev_cols | cols)
                # Also aggregate required columns from external sources (`raw_external`).
                elif src_name == "raw_external" and tbl_name in raw_ext_tables:
                    prev_model, prev_cols = expected.get(("raw_external", tbl_name), (rel, set()))
                    expected[("raw_external", tbl_name)] = (prev_model, prev_cols | cols)
        return expected

    # Campus mode: check models/adapters/<erp>/<erp>__*.sql filtered by active tier
    erp = config.source_erp
    raw_schema = config.raw_schema
    adapter_dir = models_dir / "adapters" / erp
    # Determine which adapter tables are active for the configured ERP + `ingestion_tier`.
    if erp == "banner":
        # Banner SQL tables scoped to the active progressive ingestion tier.
        active_tables = {
            spec.table_name.lower()
            for spec in get_table_specs_for_erp("banner", config.ingestion_tier)
        }
    elif erp == "peoplesoft":
        # PeopleSoft SQL tables scoped to the active progressive ingestion tier.
        active_tables = {
            spec.table_name.lower()
            for spec in get_table_specs_for_erp("peoplesoft", config.ingestion_tier)
        }
    elif erp == "jenzabar":
        # Jenzabar SQL tables scoped to the active progressive ingestion tier.
        active_tables = {
            spec.table_name.lower()
            for spec in get_table_specs_for_erp("jenzabar", config.ingestion_tier)
        }
    elif erp == "ethos":
        # Ethos uses REST resource names (`persons`, `sections`, etc.) per tier.
        active_tables = {
            spec.table_name.lower() for spec in get_ethos_resource_specs(config.ingestion_tier)
        }
    else:
        active_tables = _active_csv_tables_for_tier(config.ingestion_tier)

    # Parse every adapter SQL model for the active ERP and accumulate tier-scoped columns.
    for sql_path in sorted(adapter_dir.glob(f"{erp}__*.sql")):
        rel = str(sql_path.relative_to(models_dir))
        parsed_refs = _extract_source_columns_from_sql(sql_path.read_text(encoding="utf-8"))
        # Skip tables belonging to higher ingestion tiers not yet enabled.
        for (_, tbl_name), cols in parsed_refs.items():
            # Ignore adapter references outside the currently enabled ingestion tier.
            if tbl_name not in active_tables:
                continue
            # Union column set across multiple adapter models referencing the same table.
            prev_model, prev_cols = expected.get((raw_schema, tbl_name), (rel, set()))
            expected[(raw_schema, tbl_name)] = (prev_model, prev_cols | cols)

    return expected


def validate_bronze_schema_contract(
    config: ConnectorConfig | None = None,
    duckdb_path: Path | None = None,
    models_dir: Path = DBT_MODELS_DIR,
    fail_on_error: bool = True,
) -> BronzeContractReport:
    """Validate that DuckDB Bronze tables & columns satisfy dbt SQL contracts.

    Queries ``information_schema.columns`` in read-only mode on DuckDB and
    verifies every table and column referenced by active dbt staging/adapter SQL
    files is present before running ``dbt build``.

    Args:
        config: Optional connector configuration override; loads from env when omitted.
        duckdb_path: Optional override path to the DuckDB lakehouse file.
        models_dir: Path to dbt ``university_analytics/models``.
        fail_on_error: When ``True``, raise ``BronzeSchemaContractError`` if any
            violation is found.

    Returns:
        ``BronzeContractReport`` summarizing checked table/column counts and any
        contract violations.

    Raises:
        BronzeSchemaContractError: If ``fail_on_error`` is ``True`` and one or
            more expected tables or columns are missing.
    """
    cfg = load_connector_config() if config is None else config
    db_path = duckdb_path or cfg.duckdb_path

    # Fail fast with an actionable remediation message when DuckDB does not yet exist.
    if not db_path.exists():
        # Construct failing report with wildcard missing-DB diagnostic.
        report = BronzeContractReport(
            # Mark contract failed (`passed=False`) alongside ERP/tier context.
            passed=False,
            source_mode=cfg.source_mode,
            source_erp=cfg.source_erp,
            # Preserve requested tier & zero checked counts alongside the missing-DB error.
            ingestion_tier=cfg.ingestion_tier,
            checked_tables=0,
            checked_columns=0,
            # Emit wildcard table violation instructing operator to run Bronze load first.
            violations=(
                BronzeContractViolation(
                    # Use `*` wildcard table name for missing database error.
                    schema_name=cfg.raw_schema,
                    table_name="*",
                    column_name=None,
                    dbt_model="all",
                    # Explain missing DuckDB file and exact ingestion step to remediate.
                    reason=f"DuckDB file does not exist at {db_path}.",
                    remediation="Run Bronze ingestion (`dlt_sis_bronze.py` or campus connector) before `dbt build`.",
                ),
            ),
        )
        # Raise immediately in strict mode, or return report for diagnostic callers.
        if fail_on_error:
            raise BronzeSchemaContractError(report)
        return report

    # Collect required `(schema, table) -> (model, required_columns)` contracts from dbt SQL.
    expected = _collect_expected_contracts(cfg, models_dir=models_dir)
    violations: list[BronzeContractViolation] = []
    checked_columns = 0

    # Open DuckDB read-only and snapshot all present `(schema, table, column)` tuples.
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        # Query DuckDB `information_schema.columns` once for all loaded Bronze schemas.
        rows = con.execute(
            """
            SELECT LOWER(table_schema) AS s, LOWER(table_name) AS t, LOWER(column_name) AS c
            FROM information_schema.columns
            """
        ).fetchall()
    finally:
        # Close read-only DuckDB connection immediately after metadata snapshot.
        con.close()

    # Build O(1) lookup mapping `(schema, table) -> {lowercase_column_names}`.
    actual_cols: dict[tuple[str, str], set[str]] = {}
    for s_name, t_name, c_name in rows:
        actual_cols.setdefault((str(s_name), str(t_name)), set()).add(str(c_name))

    # Compare every expected dbt source table and referenced column against DuckDB metadata.
    for (schema_name, table_name), (dbt_model, req_cols) in sorted(expected.items()):
        present_cols = actual_cols.get((schema_name, table_name))
        if present_cols is None:
            # Record table-level violation and skip per-column checks for missing tables.
            violations.append(
                BronzeContractViolation(
                    # Record missing Bronze table name and `column_name=None`.
                    schema_name=schema_name,
                    table_name=table_name,
                    column_name=None,
                    # Capture referencing dbt model plus ERP/tier remediation guidance.
                    dbt_model=dbt_model,
                    reason=f"Required Bronze table '{schema_name}.{table_name}' is missing.",
                    # Explain which ERP/tier settings control extraction of this table.
                    remediation=(
                        f"Verify SOURCE_ERP={cfg.source_erp}, INGESTION_TIER={cfg.ingestion_tier}, "
                        "and upstream connector extraction for this table."
                    ),
                )
            )
            continue

        # Check every SQL-referenced column exists in the loaded Bronze table.
        for col_name in sorted(req_cols):
            checked_columns += 1
            if col_name not in present_cols:
                # Emit per-column violation identifying exact dbt model and extraction hint.
                violations.append(
                    BronzeContractViolation(
                        # Record exact missing column identifier and parent table.
                        schema_name=schema_name,
                        table_name=table_name,
                        column_name=col_name,
                        # Include exact column remediation pointing at upstream adapter extract.
                        dbt_model=dbt_model,
                        # Explain which Bronze table lacks the SQL-referenced column.
                        reason=f"Required column '{col_name}' is missing from '{schema_name}.{table_name}'.",
                        # Instruct operator to expose missing column in adapter view or config.
                        remediation=(
                            f"Add '{col_name}' to upstream extraction (`included_columns` / adapter view) "
                            # Mention ERP permission issues when columns exist upstream but are hidden.
                            "or check ERP permissions for this field."
                        ),
                    )
                )

    # Assemble immutable summary report and raise when strict contract enforcement is enabled.
    report = BronzeContractReport(
        # Mark passed only when zero table/column contract violations exist.
        passed=len(violations) == 0,
        source_mode=cfg.source_mode,
        source_erp=cfg.source_erp,
        ingestion_tier=cfg.ingestion_tier,
        # Record total checked tables, columns, and immutable violations tuple.
        checked_tables=len(expected),
        checked_columns=checked_columns,
        violations=tuple(violations),
    )
    # Raise BronzeSchemaContractError when strict mode is enabled and violations exist.
    if fail_on_error and not report.passed:
        raise BronzeSchemaContractError(report)
    return report
