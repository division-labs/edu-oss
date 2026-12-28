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

import duckdb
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
        """Render a human-readable upstream probe summary table.

        Returns:
            Multi-line summary string reporting probe backend, coverage, and per-table status.
        """
        # Build top-level probe header with backend, mode, ERP, tier, and column coverage %.
        status_word = "PASSED" if self.passed else "GAPS DETECTED"
        lines = [
            (
                f"Upstream contract probe {status_word} "
                # Include probe backend, source mode, ERP slug, and ingestion tier.
                f"(backend={self.probe_backend}, mode={self.source_mode}, erp={self.source_erp}, "
                f"tier={self.ingestion_tier}, tables={self.checked_tables}, coverage={self.coverage_pct:.1f}%)"
            )
        ]
        # Append one bullet line per probed table with matched/expected column counts.
        for tbl in self.tables:
            missing_note = f" missing={list(tbl.missing_columns)}" if tbl.missing_columns else ""
            # Format table status badge, matched/expected column ratio, and missing column list.
            lines.append(
                f"  - [{tbl.status}] {tbl.source_name}: "
                f"{len(tbl.present_columns)}/{len(tbl.expected_columns)} cols{missing_note}"
            )
        # Join header and table rows into a printable CLI summary.
        return "\n".join(lines)


def _iter_select_direct_columns(select_node: exp.Select) -> list[tuple[exp.Column, bool]]:
    """Collect ``(exp.Column, is_post_projection)`` references directly owned by a ``SELECT``.

    Stops recursion at nested ``Select``, ``With``, and ``Subquery`` boundaries
    so inner CTE/subquery column names are resolved against their own local
    ``FROM``/``JOIN`` table aliases instead of leaking outward. ``is_post_projection``
    marks references inside ``GROUP BY``, ``HAVING``, or ``ORDER BY`` where
    unqualified names may alias ``SELECT`` outputs.

    Args:
        select_node: A ``sqlglot.exp.Select`` AST node.

    Returns:
        List of ``(exp.Column, is_post_projection)`` tuples scoped to ``select_node``.
    """
    # Track AST node IDs for post-projection clauses where SELECT aliases are valid identifiers.
    post_nodes = {
        id(select_node.args[k])
        for k in ("group", "having", "order")
        # Include only clauses actually present on this SELECT AST node.
        if select_node.args.get(k) is not None
    }
    cols: list[tuple[exp.Column, bool]] = []

    def _walk(node: exp.Expr, post_proj: bool) -> None:
        """Recursively collect ``exp.Column`` nodes while stopping at nested query scopes.

        Args:
            node: Current ``sqlglot`` expression node being visited.
            post_proj: Whether traversal has entered a ``GROUP BY``/``HAVING``/``ORDER BY`` subtree.
        """
        # Do not descend into child SELECT/WITH/Subquery nodes (they resolve their own aliases).
        if node is not select_node and isinstance(node, (exp.Select, exp.With, exp.Subquery)):
            return
        # Propagate post-projection flag once traversal enters GROUP BY, HAVING, or ORDER BY.
        cur_post = post_proj or (id(node) in post_nodes)
        if isinstance(node, exp.Column):
            cols.append((node, cur_post))
        # Walk direct expression children (WHERE, projections, JOIN ON, GROUP BY).
        for child in node.iter_expressions():
            _walk(child, cur_post)

    # Start recursive AST walk at the current SELECT node and return collected column references.
    _walk(select_node, False)
    return cols


def _extract_source_columns_from_sql(
    sql_text: str,
    *,
    model_label: str = "<sql>",
    warnings: list[str] | None = None,
    compiled_sql_path: Path | None = None,
) -> dict[tuple[str, str], set[str]]:
    """Parse Jinja + DuckDB SQL to extract referenced columns per ``source()``.

    Substitutes ``{{ source('src', 'tbl') }}``, ``{{ sis_source('tbl') }}``, and
    ``{{ external_source('tbl') }}`` macros with deterministic dummy table
    identifiers so ``sqlglot`` can parse the SQL AST without invoking dbt's
    Jinja compiler, then maps qualified and unqualified column references back
    to ``(source_name, table_name)``.

    Args:
        sql_text: Raw dbt model SQL file contents.
        model_label: Relative model label for warning context.
        warnings: Optional list receiving AST parse fallback warnings.
        compiled_sql_path: Optional compiled SQL path used if raw AST parsing fails.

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

    def _replace_external_source(m: re.Match[str]) -> str:
        """Substitute ``{{ external_source(tbl) }}`` with a unique ``raw_external`` SQL placeholder.

        Args:
            m: Regex match containing the named ``tbl`` group.

        Returns:
            Deterministic dummy table identifier registered in ``alias_to_source``.
        """
        # Increment placeholder counter and bind table name to `raw_external`.
        nonlocal counter
        counter += 1
        key = ("raw_external", m.group("tbl").lower())
        # Encode counter and table name so sqlglot parses a valid SQL identifier.
        placeholder = f"__ext_{counter}_{key[1]}"
        alias_to_source[placeholder] = key
        return placeholder

    # Replace Jinja macros with valid SQL identifiers before handing SQL to sqlglot;
    # any remaining Jinja blocks (e.g. `{{ config(...) }}`) are blanked out.
    sanitized = _SOURCE_CALL_RE.sub(_replace_source, sql_text)
    sanitized = _SIS_SOURCE_CALL_RE.sub(_replace_sis_source, sanitized)
    sanitized = _EXTERNAL_SOURCE_CALL_RE.sub(_replace_external_source, sanitized)
    # Replace dbt `ref(...)` calls and remaining Jinja control blocks with safe placeholders.
    sanitized = _REF_CALL_RE.sub("__ref_placeholder", sanitized)
    sanitized = _JINJA_BLOCK_RE.sub(" ", sanitized)

    # Pre-seed output map for every source table found by regex before AST parsing.
    refs: dict[tuple[str, str], set[str]] = {v: set() for v in alias_to_source.values()}
    try:
        # Parse sanitized SQL under DuckDB dialect into a `sqlglot` AST.
        parsed = sqlglot.parse_one(sanitized, read="duckdb")
    except sqlglot_errors.ParseError as exc:
        # Fall back to compiled dbt SQL when complex Jinja syntax prevents raw AST parsing.
        if compiled_sql_path is not None and compiled_sql_path.is_file():
            try:
                parsed = sqlglot.parse_one(compiled_sql_path.read_text(encoding="utf-8"), read="duckdb")
            except sqlglot_errors.ParseError as comp_exc:
                # Log and record warning if even compiled SQL cannot be parsed by sqlglot.
                msg = f"AST parse fallback failed for {model_label}: {comp_exc}"
                LOGGER.warning(msg)
                # Append warning for caller reporting and return regex-seeded source refs.
                if warnings is not None:
                    warnings.append(msg)
                return refs
        else:
            # Record non-fatal warning when no compiled SQL fallback exists on disk.
            msg = f"AST parse incomplete for {model_label} after Jinja stripping: {exc}"
            LOGGER.warning(msg)
            # Propagate warning into caller list before returning partial refs.
            if warnings is not None:
                warnings.append(msg)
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
        for col, is_post_proj in _iter_select_direct_columns(select_node):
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
                # Ignore post-projection output alias references (e.g., `ORDER BY alias`).
                if not is_post_proj or col_name not in proj_aliases:
                    refs[only_target].add(col_name)

    return refs


def _active_csv_tables_for_tier(
    tier: int,
    registry: CanonicalEntitiesRegistry | None = None,
) -> set[str]:
    """Return expected raw CSV table names allowed for the configured ingestion tier.

    Args:
        tier: Progressive ingestion tier (``1`` core, ``2`` mid, ``3`` full).
        registry: Optional preloaded canonical entity contract registry.

    Returns:
        Lowercase set of CSV source table names.
    """
    reg = load_canonical_entities() if registry is None else registry
    if tier in (1, 2):
        return reg.csv_tables_for_tier(tier)
    # Tier 3 inspects all declared tables in the CSV adapter `sources.yml`.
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
    """Collect expected Bronze ``(schema, table) -> (model_path, cols)`` contracts.

    Args:
        config: Active connector configuration (synthetic vs. campus ERP + tier).
        models_dir: Path to dbt ``university_analytics/models``.
        registry: Optional canonical entity contract registry override.
        warnings: Optional list capturing AST parse warnings.
        present_tables: Present ``(schema, table)`` tuples discovered in DuckDB.
        env: Optional environment mapping for external source checks.

    Returns:
        Tuple ``(expected_map, skipped_optional_tables)``.
    """
    # Load canonical entity registry and initialize contract expectation / skip accumulators.
    reg = load_canonical_entities() if registry is None else registry
    expected: dict[tuple[str, str], tuple[str, set[str]]] = {}
    skipped_optional: list[str] = []
    # Resolve environment mapping used to check whether optional external connectors are configured.
    env_map = os.environ if env is None else env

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
            # Parse SQL AST with fallback to compiled dbt SQL when Jinja expressions are complex.
            parsed_refs = _extract_source_columns_from_sql(
                sql_path.read_text(encoding="utf-8"),
                model_label=rel,
                # Forward shared warning list and compiled SQL fallback path.
                warnings=warnings,
                compiled_sql_path=DBT_COMPILED_MODELS_DIR / rel,
            )
            # Merge SQL-referenced columns into the `(schema, table)` expectation map.
            for (src_name, tbl_name), cols in parsed_refs.items():
                # Skip canonical entities belonging to higher progressive tiers.
                entity = reg.get_entity(tbl_name)
                if entity is not None and entity.tier > config.ingestion_tier:
                    continue
                # Accumulate required `raw_sis` columns directly into the expected contract map.
                if src_name == "raw_sis" and tbl_name in raw_sis_tables:
                    prev_model, prev_cols = expected.get(("raw_sis", tbl_name), (rel, set()))
                    expected[("raw_sis", tbl_name)] = (prev_model, prev_cols | cols)
                # Also aggregate required columns from external sources (`raw_external`).
                elif src_name == "raw_external" and tbl_name in raw_ext_tables:
                    # Check env configuration, live DuckDB presence, and registry optionality.
                    env_key = _EXTERNAL_CONFIG_ENV_BY_TABLE.get(tbl_name, "")
                    is_configured = bool(env_key and env_map.get(env_key, "").strip())
                    is_present = present_tables is not None and ("raw_external", tbl_name) in present_tables
                    is_opt = entity.optional if entity is not None else True
                    # Require non-optional, configured, or already-landed external tables; record skips otherwise.
                    if not is_opt or is_configured or is_present:
                        prev_model, prev_cols = expected.get(("raw_external", tbl_name), (rel, set()))
                        expected[("raw_external", tbl_name)] = (prev_model, prev_cols | cols)
                    else:
                        skipped_optional.append(f"raw_external.{tbl_name}")
        # Return deduplicated skipped optional tables alongside expected contract columns.
        return expected, sorted(set(skipped_optional))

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
        active_tables = _active_csv_tables_for_tier(config.ingestion_tier, registry=reg)

    # Parse every adapter SQL model for the active ERP and accumulate tier-scoped columns.
    for sql_path in sorted(adapter_dir.glob(f"{erp}__*.sql")):
        rel = str(sql_path.relative_to(models_dir))
        # Extract source column references with compiled-SQL fallback on Jinja parse errors.
        parsed_refs = _extract_source_columns_from_sql(
            sql_path.read_text(encoding="utf-8"),
            model_label=rel,
            # Pass warning accumulator and compiled model fallback path.
            warnings=warnings,
            compiled_sql_path=DBT_COMPILED_MODELS_DIR / rel,
        )
        # Skip tables belonging to higher ingestion tiers not yet enabled.
        for (_, tbl_name), cols in parsed_refs.items():
            # Ignore adapter references outside the currently enabled ingestion tier.
            if tbl_name not in active_tables:
                continue
            # Union column set across multiple adapter models referencing the same table.
            prev_model, prev_cols = expected.get((raw_schema, tbl_name), (rel, set()))
            expected[(raw_schema, tbl_name)] = (prev_model, prev_cols | cols)

    # At Tier 3, also validate configured or already-landed external LMS/CRM/Aid/NSC tables.
    if config.ingestion_tier >= 3:
        stg_dir = models_dir / "staging"
        ext_map = reg.external_staging_map()
        for model_name in sorted(ext_map):
            # Skip any external staging model file missing from the target models directory.
            sql_path = stg_dir / f"{model_name}.sql"
            if not sql_path.is_file():
                continue
            rel = str(sql_path.relative_to(models_dir))
            # Extract required `raw_external` source columns from the external staging SQL.
            parsed_refs = _extract_source_columns_from_sql(
                sql_path.read_text(encoding="utf-8"),
                model_label=rel,
                # Forward warning list and compiled SQL fallback path.
                warnings=warnings,
                compiled_sql_path=DBT_COMPILED_MODELS_DIR / rel,
            )
            # Enforce configured or present external tables and record unconfigured skips cleanly.
            for (src_name, tbl_name), cols in parsed_refs.items():
                if src_name != "raw_external":
                    continue
                # Determine whether this optional external connector is configured or already loaded.
                env_key = _EXTERNAL_CONFIG_ENV_BY_TABLE.get(tbl_name, "")
                is_configured = bool(env_key and env_map.get(env_key, "").strip())
                is_present = present_tables is not None and ("raw_external", tbl_name) in present_tables
                if is_configured or is_present:
                    # Merge required external columns into the validated Bronze contract map.
                    prev_model, prev_cols = expected.get(("raw_external", tbl_name), (rel, set()))
                    expected[("raw_external", tbl_name)] = (prev_model, prev_cols | cols)
                else:
                    skipped_optional.append(f"raw_external.{tbl_name}")

    # Return expected Bronze contracts and sorted list of skipped optional external tables.
    return expected, sorted(set(skipped_optional))


def validate_bronze_schema_contract(
    config: ConnectorConfig | None = None,
    duckdb_path: Path | None = None,
    models_dir: Path = DBT_MODELS_DIR,
    fail_on_error: bool = True,
    registry: CanonicalEntitiesRegistry | None = None,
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
    reg = load_canonical_entities() if registry is None else registry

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

    # Collect tier-scoped `(schema, table) -> (model, required_columns)` contracts from dbt SQL.
    parse_warnings: list[str] = []
    expected, skipped_optional = _collect_expected_contracts(
        cfg,
        models_dir=models_dir,
        # Pass canonical registry, warning accumulator, and discovered DuckDB tables.
        registry=reg,
        warnings=parse_warnings,
        present_tables=set(actual_cols),
    )
    # Initialize violation accumulator and validated column counter.
    violations: list[BronzeContractViolation] = []
    checked_columns = 0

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
        # Attach non-fatal AST warnings and skipped optional external feed list.
        warnings=tuple(parse_warnings),
        skipped_optional_tables=tuple(skipped_optional),
    )
    # Raise BronzeSchemaContractError when strict mode is enabled and violations exist.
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
    """Perform read-only upstream schema introspection against configured connectors (``PROBE=1``).

    Args:
        config: Optional preloaded ``ConnectorConfig``; reads environment if ``None``.
        csv_dir: Optional directory of campus CSV extracts for header-only probing.
        sql_uri: Optional read-only SQLAlchemy URI for live ERP schema introspection.
        duckdb_path: Optional DuckDB file override for fallback local inspection.
        models_dir: Root dbt models directory used to derive expected column contracts.
        registry: Optional preloaded ``CanonicalEntitiesRegistry``.

    Returns:
        ``UpstreamProbeReport`` summarizing table/column coverage across the probed backend.
    """
    # Resolve active connector config, canonical registry, and optional CSV/SQL probe inputs.
    cfg = load_connector_config() if config is None else config
    reg = load_canonical_entities() if registry is None else registry
    # Resolve optional campus CSV directory from argument or `CAMPUS_CSV_DIR`.
    resolved_csv = csv_dir or (
        Path(os.getenv("CAMPUS_CSV_DIR", "")).expanduser()
        # Expand `~` only when `CAMPUS_CSV_DIR` is non-empty.
        if os.getenv("CAMPUS_CSV_DIR", "").strip()
        else None
    )
    resolved_sql_uri = (sql_uri or os.getenv("CAMPUS_SQL_URI", "")).strip()

    # Initialize probe backend tag and actual vs expected column lookup dictionaries.
    probe_backend = "duckdb"
    actual_cols: dict[str, set[str]] = {}
    expected_map: dict[str, set[str]] = {}

    if cfg.source_mode == "campus" and cfg.source_erp == "csv" and resolved_csv is not None:
        # Mode A: Read CSV header rows only (zero data-row scans) for campus CSV drops.
        probe_backend = "csv"
        csv_expected, _ = _collect_expected_contracts(cfg, models_dir=models_dir, registry=reg)
        # Filter expected contracts to `raw_csv` tables for header-level comparison.
        for (schema_name, tbl_name), (_, cols) in csv_expected.items():
            if schema_name == "raw_csv":
                expected_map[tbl_name] = cols
        # Normalize each CSV filename and header column using the same slug rules as dlt.
        if resolved_csv.is_dir():
            for csv_file in sorted(resolved_csv.glob("*.csv")):
                clean_name = re.sub(r"[^a-zA-Z0-9]+", "_", csv_file.stem.strip()).strip("_").lower()
                # Read only the first header line so large campus CSV extracts probe in O(1).
                with csv_file.open("r", encoding="utf-8", newline="") as fh:
                    header = next(csv.reader(fh), [])
                # Store normalized lowercase header column names for O(1) contract diffing.
                actual_cols[clean_name] = {
                    re.sub(r"[^a-zA-Z0-9]+", "_", str(c).strip()).strip("_").lower()
                    for c in header
                    # Ignore blank trailing header cells.
                    if str(c).strip()
                }
    elif cfg.source_mode == "campus" and cfg.source_erp in {"banner", "peoplesoft", "jenzabar"} and resolved_sql_uri:
        # Mode B: Introspect read-only ERP catalog metadata via SQLAlchemy `inspect()`.
        probe_backend = "sql"
        import sqlalchemy as sa

        # Collect expected vendor columns from the ERP's tier-scoped SQL table specs.
        for spec in get_table_specs_for_erp(cfg.source_erp, cfg.ingestion_tier):  # type: ignore[arg-type]
            expected_map[spec.table_name.lower()] = {c.lower() for c in spec.included_columns}
        engine = sa.create_engine(resolved_sql_uri)
        try:
            # Query upstream table and column metadata without running data SELECTs.
            insp = sa.inspect(engine)
            schema_arg = os.getenv("CAMPUS_SQL_SCHEMA", "").strip() or None
            # Record lowercase column names for every table visible in the configured ERP schema.
            for raw_tbl in insp.get_table_names(schema=schema_arg):
                col_defs = insp.get_columns(raw_tbl, schema=schema_arg)
                actual_cols[raw_tbl.lower()] = {str(c["name"]).lower() for c in col_defs}
        finally:
            # Dispose pooled SQLAlchemy connections cleanly after introspection.
            engine.dispose()
    else:
        # Mode C: Fall back to read-only inspection of already-landed DuckDB Bronze tables.
        db_target = duckdb_path or cfg.duckdb_path
        if db_target.exists():
            con = duckdb.connect(str(db_target), read_only=True)
            try:
                # Snapshot all materialized table/column identifiers from DuckDB information_schema.
                rows = con.execute(
                    "SELECT LOWER(table_schema), LOWER(table_name), LOWER(column_name) FROM information_schema.columns"
                ).fetchall()
            finally:
                con.close()
            # Group observed column names by `schema.table` key.
            for s_name, t_name, c_name in rows:
                actual_cols.setdefault(f"{s_name}.{t_name}", set()).add(str(c_name))
        # Derive expected `schema.table` column sets from dbt staging/adapter SQL contracts.
        contracts, _ = _collect_expected_contracts(cfg, models_dir=models_dir, registry=reg)
        for (s_name, t_name), (_, cols) in contracts.items():
            expected_map[f"{s_name}.{t_name}"] = cols

    # Initialize per-table probe results and aggregate coverage counters.
    table_results: list[UpstreamTableProbe] = []
    total_expected = 0
    total_present = 0
    all_ok = bool(expected_map)

    # Compare every expected upstream table against introspected column sets.
    for src_name, exp_cols in sorted(expected_map.items()):
        present = actual_cols.get(src_name)
        total_expected += len(exp_cols)
        if present is None:
            # Flag missing upstream tables explicitly with all expected columns listed as missing.
            all_ok = False
            table_results.append(
                UpstreamTableProbe(
                    # Record missing table identifier and `MISSING_TABLE` status.
                    source_name=src_name,
                    status="MISSING_TABLE",
                    # Preserve sorted column tuples for deterministic report rendering.
                    expected_columns=tuple(sorted(exp_cols)),
                    present_columns=(),
                    # Mark all expected columns as missing when the entire table is absent.
                    missing_columns=tuple(sorted(exp_cols)),
                    extra_columns=(),
                )
            )
            continue

        # Compute matched, missing, and extra upstream column sets for present tables.
        matched = exp_cols & present
        missing = sorted(exp_cols - present)
        extra = sorted(present - exp_cols)
        total_present += len(matched)
        # Mark table OK only when zero expected columns are absent.
        status = "OK" if not missing else "MISSING_COLUMNS"
        if missing:
            all_ok = False
        # Append per-table probe result containing matched, missing, and extra columns.
        table_results.append(
            UpstreamTableProbe(
                source_name=src_name,
                # Record table readiness status and sorted column breakdown tuples.
                status=status,
                expected_columns=tuple(sorted(exp_cols)),
                present_columns=tuple(sorted(matched)),
                # Capture any missing contract columns alongside non-contract extra columns.
                missing_columns=tuple(missing),
                extra_columns=tuple(extra),
            )
        )

    # Compute overall percentage of expected columns satisfied across all probed tables.
    coverage = 100.0 if total_expected == 0 else (100.0 * total_present / total_expected)
    return UpstreamProbeReport(
        passed=all_ok,
        source_mode=cfg.source_mode,
        # Record ERP slug, tier, backend type, and aggregate coverage metrics.
        source_erp=cfg.source_erp,
        ingestion_tier=cfg.ingestion_tier,
        probe_backend=probe_backend,
        checked_tables=len(table_results),
        # Attach overall column coverage percentage and immutable per-table probe results.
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
    """Generate starter dbt adapter SQL views, ``sources.yml``, and crosswalk CSV skeletons.

    Args:
        erp: Lowercase ERP slug matching ``^[a-z][a-z0-9_]{1,31}$``.
        out_dir: Optional output directory; defaults to ``data/exports/scaffold/<erp>``.
        ingestion_tier: Maximum canonical entity tier (1–3) to scaffold.
        registry: Optional preloaded ``CanonicalEntitiesRegistry``.

    Returns:
        Tuple ``(target_dir, written_file_paths)`` for all generated adapter and seed files.

    Raises:
        ValueError: If ``erp`` fails identifier validation.
    """
    # Validate ERP slug strictly before constructing filesystem paths or SQL identifiers.
    slug = erp.strip().lower()
    if not _ERP_SLUG_RE.fullmatch(slug):
        raise ValueError(f"Invalid ERP slug {erp!r}; expected lowercase identifier matching ^[a-z][a-z0-9_]{{1,31}}$.")

    # Resolve canonical registry and prepare output directories for adapter models and seeds.
    reg = load_canonical_entities() if registry is None else registry
    target_dir = out_dir or (REPO_ROOT / "data" / "exports" / "scaffold" / slug)
    adapter_dir = target_dir / "models" / f"raw_{slug}_adapter"
    seeds_dir = target_dir / "seeds"
    # Create target adapter and seed directories idempotently.
    adapter_dir.mkdir(parents=True, exist_ok=True)
    seeds_dir.mkdir(parents=True, exist_ok=True)

    # Select canonical `raw_sis` entities active for the requested onboarding tier.
    written: list[Path] = []
    entities = reg.entities_for_tier(ingestion_tier, schema_name="raw_sis")

    # Build dbt `sources.yml` referencing env-overridable raw ERP schema and entity tables.
    sources_doc = {
        "version": 2,
        "sources": [
            {
                "name": f"raw_{slug}",
                # Allow campuses to override the physical ERP landing schema via env_var().
                "schema": f"{{{{ env_var('DBT_RAW_{slug.upper()}_SCHEMA', 'raw_{slug}') }}}}",
                "tables": [{"name": spec.csv_alias or ename} for ename, spec in entities.items()],
            }
        ],
    }
    # Write formatted YAML source contract and record its output path.
    sources_path = adapter_dir / "sources.yml"
    sources_path.write_text(yaml.safe_dump(sources_doc, sort_keys=False), encoding="utf-8")
    written.append(sources_path)

    # Emit one typed zero-row starter SQL adapter view per canonical SIS entity.
    for ename, spec in entities.items():
        raw_tbl = spec.csv_alias or ename
        # Build typed NULL projection lines matching every canonical entity column.
        proj_lines = [
            f"    cast(null as {col.sql_type.lower()}) as {col.name.lower()}"
            for col in spec.columns
        ]
        # Assemble compilable starter SELECT with explicit `where 1 = 0` safety guard.
        sql_body = (
            "select\n"
            + ",\n".join(proj_lines)
            + f"\nfrom {{{{ source('raw_{slug}', '{raw_tbl}') }}}}\nwhere 1 = 0\n"
        )
        # Persist starter SQL view named `<erp>__<entity>.sql`.
        view_path = adapter_dir / f"{slug}__{ename}.sql"
        view_path.write_text(sql_body, encoding="utf-8")
        written.append(view_path)

    # Define header-only institutional crosswalk CSV templates required for campus standup.
    skeleton_seeds: dict[str, list[str]] = {
        "seed_campuses.csv": [
            "campus_code",
            "campus_name",
            # Institution-level identifiers for IPEDS and Title IV OPEID reporting.
            "institution_code",
            "ipeds_unitid",
            "opeid",
            "state_campus_code",
            # Boolean campus flags controlling main/online classification and active status.
            "is_main_campus",
            "is_online_campus",
            "is_active",
        ],
        # Course registration status crosswalk mapping ERP codes to census/withdraw/drop flags.
        "seed_reg_status_crosswalk.csv": [
            "reg_status_code",
            "reg_status_desc",
            "counts_in_census",
            # Track official withdrawals separately from pre-census drops.
            "is_withdrawn",
            "is_dropped",
        ],
        # Term enrollment status crosswalk mapping ERP codes to enrolled/census/withdrawal booleans.
        "seed_enrollment_status_crosswalk.csv": [
            "enrollment_status_code",
            "enrollment_status_desc",
            "counts_as_enrolled",
            # Distinguish census-counted enrollment from full-term withdrawals.
            "counts_in_census",
            "is_term_withdrawal",
        ],
        # Residency code crosswalk aligning ERP residency codes with State SLDS and tuition tiers.
        "seed_residency_crosswalk.csv": [
            "residency_code",
            "residency_desc",
            # Map ERP residency code to State SLDS code and institutional tuition tier.
            "slds_residency_code",
            "tuition_tier_code",
        ],
    }
    # Write each crosswalk CSV header skeleton with UTF-8 encoding and track output paths.
    for fname, headers in skeleton_seeds.items():
        fpath = seeds_dir / fname
        # Write single CSV header row so campuses can populate rows without guessing columns.
        with fpath.open("w", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow(headers)
        written.append(fpath)

    # Return scaffold root directory and full list of written starter files.
    return target_dir, written
