"""Role-scoped, sensitivity-gated local Ollama AI assistant for governed Text-to-SQL and ITSM triage."""

from __future__ import annotations

import csv
import difflib
import json
import logging
import os
import platform
import re
import sys
import time
from decimal import Decimal
from pathlib import Path

import duckdb
import requests
import sqlglot
import yaml
from dotenv import load_dotenv
from sqlglot import errors as sqlglot_errors
from sqlglot import exp

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from structured_log import append_compact_trace, get_logger, log_event

LOGGER = get_logger("eduoss.eduai.engine")
EDUAI_TRACE_PATH = Path(
    os.getenv("EDUOSS_EDUAI_TRACE_PATH", str(REPO_ROOT / "data" / "audit" / "eduai_traces.jsonl"))
)


def _trace_thinking_enabled() -> bool:
    """Return ``True`` when bounded EduAI thinking-summary capture is enabled via env."""
    return os.getenv("EDUOSS_EDUAI_TRACE_THINKING", "false").strip().lower() in {"1", "true", "yes"}


def _emit_eduai_trace(stage: str, *, level: int = logging.INFO, **fields: object) -> None:
    """Emit a compact operational trace event to structured stdout and rotating ``eduai_traces.jsonl``.

    Args:
        stage: Lifecycle stage identifier (for example ``"decider_allowed"`` or ``"query_completed"``).
        level: Standard ``logging`` severity level for stdout emission.
        **fields: Compact metadata fields (never raw student rows).
    """
    # Filter null metadata fields before emitting to structured stdout and rotating JSONL sink.
    clean_fields = {k: v for k, v in fields.items() if v is not None}
    log_event(LOGGER, level, f"eduai:{stage}", stage=stage, **clean_fields)
    # Persist compact trace entry best-effort without interrupting query execution on I/O errors.
    try:
        append_compact_trace(EDUAI_TRACE_PATH, {"stage": stage, **clean_fields})
    except OSError as exc:
        LOGGER.warning("Skipping eduai_traces.jsonl append: %s", exc)
OLLAMA_URL = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "gemma4:26b")
DECIDER_URL = (os.getenv("EDUOSS_EDUAI_DECIDER_HOST") or OLLAMA_URL).rstrip("/")
BI_DUCKDB_PATH = REPO_ROOT / "data" / "bi" / "university_lakehouse_bi.duckdb"
FALLBACK_DUCKDB_PATH = REPO_ROOT / "data" / "university_lakehouse.duckdb"
GLOSSARY_PATH = REPO_ROOT / "03-data-governance" / "glossary" / "higher_ed_business_glossary.yaml"
DBT_ANALYTICS_DIR = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
DBT_MANIFEST_PATH = DBT_ANALYTICS_DIR / "target" / "manifest.json"
COLUMN_GOVERNANCE_SEED_PATH = DBT_ANALYTICS_DIR / "seeds" / "seed_column_governance.csv"
DECIDER_MODEL = os.getenv("EDUOSS_EDUAI_DECIDER_MODEL", "pplx-decider-flash").strip() or "pplx-decider-flash"
DECIDER_THRESHOLD = float(os.getenv("EDUOSS_EDUAI_DECIDER_THRESHOLD", "0.50"))
DECIDER_FLAGS: tuple[str, ...] = (
    "is_pii",
    "is_rhi",
    "is_phi",
    "is_ferpa_non_directory",
    "is_title_iv_aid",
    "is_reidentification_risk",
)
AI_ALLOWED_SENSITIVITY = frozenset({"L1_Public", "L2_Internal"})
AI_ALLOWED_SCHEMAS = ("main_gold", "main_semantic")
DEAN_SCOPED_MODELS = frozenset(
    {
        "main_semantic.sem_enrollment_kpis",
        "main_gold.mart_ipeds_retention",
        "main_gold.mart_course_bottlenecks",
    }
)
KNOWN_AI_ROLES = frozenset({"admin", "provost_user", "dean_eng_user", "ir_analyst_user"})


def load_sensitivity_catalog(
    manifest_path: Path = DBT_MANIFEST_PATH,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
) -> tuple[dict[str, str], set[str]]:
    r"""Load model sensitivity tiers dynamically from ``manifest.json`` (with ``schema.yml`` fallback).

    Args:
        manifest_path: Path to compiled dbt ``target/manifest.json``.
        analytics_dir: Root dbt project directory used for YAML fallback when
            ``manifest.json`` has not been compiled yet.

    Returns:
        Tuple ``(allowed_models, restricted_models)`` where ``allowed_models``
        maps ``"schema.table"`` -> sensitivity tier for ``L1_Public``/``L2_Internal``
        models and ``restricted_models`` contains lowercase ``L3``/``L4`` names.
    """
    allowed_models: dict[str, str] = {}
    restricted_models: set[str] = set()

    # Prefer compiled dbt `manifest.json` when available for authoritative model metadata.
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for node in manifest.get("nodes", {}).values():
            # Skip tests, seeds, macros, and non-Gold/Semantic schemas.
            if node.get("resource_type") != "model":
                continue
            # Filter strictly to `main_gold` and `main_semantic` reporting models.
            schema = str(node.get("schema") or "")
            if schema not in AI_ALLOWED_SCHEMAS:
                continue
            # Extract `meta.sensitivity_level` from node root or config block.
            meta = node.get("meta") or node.get("config", {}).get("meta", {})
            sensitivity = str(meta.get("sensitivity_level") or "")
            # Prefer dbt `alias` over logical filename when resolving DuckDB table name.
            tbl_name = str(node.get("alias") or node["name"])
            fq_name = f"{schema}.{tbl_name}".lower()
            # Partition models into AI-queryable (`L1`/`L2`) vs restricted (`L3`/`L4`).
            if sensitivity in AI_ALLOWED_SENSITIVITY:
                allowed_models[fq_name] = sensitivity
            else:
                restricted_models.add(tbl_name.lower())
    else:
        # Fall back to source `schema.yml` files before dbt has produced `manifest.json`.
        schema_files = (
            # Group IR, federal, CDS Gold marts plus semantic layer YAML definitions.
            ("main_gold", analytics_dir / "models" / "marts" / "ir" / "schema.yml"),
            ("main_gold", analytics_dir / "models" / "marts" / "federal" / "schema.yml"),
            ("main_gold", analytics_dir / "models" / "marts" / "cds" / "schema.yml"),
            # Semantic views live under `main_semantic` schema.
            ("main_semantic", analytics_dir / "models" / "semantic" / "schema.yml"),
        )
        for schema_name, yml_path in schema_files:
            # Skip optional YAML files absent in stripped deployments.
            if not yml_path.exists():
                continue
            # Parse YAML model metadata and classify sensitivity tier identically.
            doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
            for model in doc.get("models", []):
                meta = model.get("meta", {})
                sensitivity = str(meta.get("sensitivity_level") or "")
                # Use explicit model name qualified by its target schema.
                tbl_name = str(model["name"])
                fq_name = f"{schema_name}.{tbl_name}".lower()
                # Register L1/L2 models as AI-permitted; track all others as restricted.
                if sensitivity in AI_ALLOWED_SENSITIVITY:
                    allowed_models[fq_name] = sensitivity
                else:
                    restricted_models.add(tbl_name.lower())

    return allowed_models, restricted_models


def get_allowed_tables_for_role(
    role: str,
    manifest_path: Path = DBT_MANIFEST_PATH,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
) -> dict[str, str]:
    r"""Return ``{schema.table: sensitivity_level}`` dynamically filtered to ``L1_Public``/``L2_Internal``.

    Args:
        role: Caller RBAC persona (must belong to ``KNOWN_AI_ROLES``).
        manifest_path: Optional override path to dbt ``manifest.json``.
        analytics_dir: Optional override path to dbt project root.

    Returns:
        Dictionary mapping permitted ``schema.table`` names to sensitivity tiers.

    Raises:
        ValueError: If ``role`` is not in ``KNOWN_AI_ROLES``.
    """
    # Fail closed on unrecognized RBAC roles before loading any catalog metadata.
    if role not in KNOWN_AI_ROLES:
        raise ValueError(f"Unknown RBAC role for AI assistant: {role}")
    catalog, _ = load_sensitivity_catalog(manifest_path=manifest_path, analytics_dir=analytics_dir)
    # Engineering Dean is restricted strictly to academic/retention/DFW marts (no NTR/finance).
    if role == "dean_eng_user":
        return {fq: tier for fq, tier in catalog.items() if fq in DEAN_SCOPED_MODELS}
    return catalog

FORBIDDEN_SQL_TABLES = {
    "mart_acts_cohort_extract",
    "mart_nsf_sed_doctoral_extract",
    "fct_survey_frame",
    "fct_survey_responses",
    "sis_person_identity",
    "sis_faculty_appointments",
    "sis_student_charges",
    "sis_student_payments",
    "sis_student_holds",
    "adv_constituents",
    "adv_gifts_pledges",
}

FORBIDDEN_SQL_SCHEMAS = {
    "raw_sis",
    "raw_external",
    "main_silver",
    "main_silver_staging",
    "main_snapshots",
    "main_quarantine",
}

_DISALLOWED_AST_NODES: tuple[type[exp.Expr], ...] = tuple(
    cls
    for cls in (
        getattr(exp, "Insert", None),
        getattr(exp, "Update", None),
        getattr(exp, "Delete", None),
        getattr(exp, "Drop", None),
        getattr(exp, "Create", None),
        getattr(exp, "Alter", None),
        getattr(exp, "Merge", None),
        getattr(exp, "Command", None),
        getattr(exp, "Copy", None),
        getattr(exp, "Pragma", None),
        getattr(exp, "Into", None),
        getattr(exp, "Attach", None),
        getattr(exp, "Detach", None),
        getattr(exp, "Set", None),
        getattr(exp, "LoadData", None),
        getattr(exp, "Transaction", None),
        getattr(exp, "Commit", None),
        getattr(exp, "Rollback", None),
        getattr(exp, "Describe", None),
        getattr(exp, "Show", None),
        getattr(exp, "Use", None),
        getattr(exp, "ReadCSV", None),
    )
    if isinstance(cls, type)
)

_FORBIDDEN_FUNC_PREFIXES = (
    "read_",
    "scan_",
    "duckdb_",
    "sqlite_",
    "postgres_",
    "mysql_",
    "http_",
    "parquet_",
    "csv_",
    "json_",
    "iceberg_",
    "delta_",
    "excel_",
    "pragma_",
)

_FORBIDDEN_EXACT_FUNCS = {
    "glob",
    "getenv",
    "current_setting",
    "query_table",
    "sniff_csv",
    "scan_parquet",
}


_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "what",
        "which",
        "when",
        "where",
        "show",
        "give",
        "list",
        "have",
        "were",
        "compare",
        "across",
        "between",
        "most",
        "highest",
        "lowest",
        "latest",
        "recent",
        "last",
        "our",
        "how",
        "many",
        "did",
        "does",
        "are",
        "was",
    }
)


def _stem_tokens(text: str) -> set[str]:
    """Extract normalized lowercase tokens and simple singular stems for generic schema linking."""
    out: set[str] = set()
    for tok in re.findall(r"[a-z0-9]+", text.lower()):
        if len(tok) < 2 or tok in _STOP_WORDS:
            continue
        out.add(tok)
        if len(tok) >= 5 and tok.endswith("ies"):
            out.add(f"{tok[:-3]}y")
        elif len(tok) >= 5 and tok.endswith("es") and not tok.endswith(("tes", "res")):
            out.add(tok[:-2])
        elif len(tok) >= 4 and tok.endswith("s") and not tok.endswith("ss"):
            out.add(tok[:-1])
    return out


def _select_candidate_tables(
    question: str,
    allowed: dict[str, str],
    table_columns: dict[str, list[tuple[str, str]]],
    glossary_terms: list[dict[str, object]],
    max_tables: int = 6,
) -> list[str]:
    """Rank role-allowed tables purely from live DuckDB schema names and governed glossary terms."""
    q_toks = _stem_tokens(question)
    glossary_by_model: dict[str, set[str]] = {}
    for term in glossary_terms:
        models = term.get("dbt_models")
        if not isinstance(models, list):
            continue
        parts = [str(term.get("name", "")), str(term.get("definition", "")), str(term.get("formula", ""))]
        variants = term.get("variants")
        if isinstance(variants, list):
            for v in variants:
                if isinstance(v, dict):
                    parts.append(str(v.get("name", "")))
                    parts.append(str(v.get("rule", "")))
        g_toks = _stem_tokens(" ".join(parts))
        for m in models:
            glossary_by_model.setdefault(str(m).lower(), set()).update(g_toks)

    scored: list[tuple[float, str]] = []
    for fq in sorted(allowed):
        schema_name, short_name = fq.split(".", maxsplit=1)
        t_toks = _stem_tokens(short_name.replace("_", " "))
        col_toks: set[str] = set()
        for cname, _ in table_columns.get(fq, []):
            col_toks.update(_stem_tokens(cname.replace("_", " ")))
        g_toks = glossary_by_model.get(short_name.lower(), set())

        score = (
            4.0 * len(q_toks & t_toks)
            + 1.8 * len(q_toks & col_toks)
            + 1.2 * len(q_toks & g_toks)
        )
        if score > 0 and schema_name == "main_semantic":
            score += 0.5
        scored.append((score, fq))

    scored.sort(key=lambda item: (-item[0], item[1]))
    selected = [fq for sc, fq in scored[:max_tables] if sc > 0]
    if len(selected) < min(3, len(allowed)):
        for fq in sorted(allowed):
            if fq.startswith("main_semantic.") and fq not in selected:
                selected.append(fq)
            if len(selected) >= max_tables:
                break
        for fq in sorted(allowed):
            if fq not in selected:
                selected.append(fq)
            if len(selected) >= min(max_tables, len(allowed)):
                break
    return selected[:max_tables]


def _load_schema_columns(
    con: duckdb.DuckDBPyConnection,
    allowed: dict[str, str],
) -> dict[str, list[tuple[str, str]]]:
    """Read live column names and DuckDB types for allowed certified tables."""
    table_columns: dict[str, list[tuple[str, str]]] = {}
    rows = con.execute(
        """
        SELECT table_schema || '.' || table_name AS fq_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema IN ('main_semantic', 'main_gold')
        ORDER BY table_schema, table_name, ordinal_position
        """
    ).fetchall()
    for fq, cname, dtype in rows:
        fq_s = str(fq)
        if fq_s in allowed:
            table_columns.setdefault(fq_s, []).append((str(cname), str(dtype)))
    return table_columns


def extract_role_scoped_metadata(
    role: str = "provost_user",
    duckdb_path: Path = BI_DUCKDB_PATH,
    manifest_path: Path = DBT_MANIFEST_PATH,
    *,
    question: str | None = None,
    max_tables: int = 4,
) -> str:
    r"""Return metadata-only schema for tables permitted for the caller's role & sensitivity tier.

    Args:
        role: Caller RBAC persona (e.g., ``"provost_user"``, ``"dean_eng_user"``).
        duckdb_path: Path to the L1/L2 BI DuckDB snapshot.
        manifest_path: Path to compiled dbt ``manifest.json``.

    Returns:
        Prompt-ready context string containing allowed table columns, governed
        business glossary definitions, and active warehouse term bounds.
    """
    allowed = get_allowed_tables_for_role(role, manifest_path=manifest_path)

    # Prefer isolated L1/L2 BI snapshot; fall back to full lakehouse only if absent.
    target_db = duckdb_path if duckdb_path.exists() else FALLBACK_DUCKDB_PATH
    con: duckdb.DuckDBPyConnection | None = None
    # Initialize latest-term watermark variables populated from live DuckDB bounds.
    max_enroll_term = ""
    max_ret_cohort = ""
    max_ret_term = ""
    # Load live DuckDB column schemas and high-watermarks for candidate table pruning.
    table_columns: dict[str, list[tuple[str, str]]] = {}
    domain_bounds = ""
    glossary = yaml.safe_load(GLOSSARY_PATH.read_text(encoding="utf-8"))["glossary"]["terms"]
    try:
        con = duckdb.connect(str(target_db), read_only=True)
        # Query column schemas only (never data rows) from DuckDB catalog.
        table_columns = _load_schema_columns(con, allowed)
        try:
            r_enr = con.execute("SELECT MAX(term_code) FROM main_semantic.sem_enrollment_kpis").fetchone()
            # Record max enrollment term when semantic KPI view is populated.
            if r_enr and r_enr[0]:
                max_enroll_term = str(r_enr[0])
        except duckdb.CatalogException:
            pass
        except duckdb.Error as exc:
            LOGGER.warning("Skipping sem_enrollment_kpis bound probe: %s", exc)
        # Probe latest retention cohort term_code for active-window context.
        try:
            r_ret = con.execute("SELECT MAX(cohort_term_code) FROM main_gold.mart_ipeds_retention").fetchone()
            # Record latest cohort term string if retention mart has rows.
            if r_ret and r_ret[0]:
                max_ret_cohort = str(r_ret[0])
        except duckdb.CatalogException:
            pass
        except duckdb.Error as exc:
            LOGGER.warning("Skipping mart_ipeds_retention cohort probe: %s", exc)
        # Probe latest retention measurement term_code alongside cohort term.
        try:
            r_ret_term = con.execute("SELECT MAX(retention_term_code) FROM main_gold.mart_ipeds_retention").fetchone()
            # Record latest measurement term string for retention prompt grounding.
            if r_ret_term and r_ret_term[0]:
                max_ret_term = str(r_ret_term[0])
        except duckdb.CatalogException:
            pass
        except duckdb.Error as exc:
            LOGGER.warning("Skipping mart_ipeds_retention term probe: %s", exc)

        selected_tables = (
            _select_candidate_tables(question, allowed, table_columns, glossary, max_tables=max_tables)
            if question
            else sorted(table_columns)
        )
        if question and selected_tables:
            # Hydrate live categorical/temporal domain bounds up front for pruned candidate tables.
            domain_bounds = _collect_domain_bounds_for_tables(con, selected_tables, max_distinct=12)
    finally:
        # Close read-only DuckDB connection even when metadata probes fail.
        if con is not None:
            # Always close read-only DuckDB connection before loading YAML glossary.
            con.close()

    # Format only role-authorized selected L1/L2 tables into the LLM schema prompt.
    selected_set = set(selected_tables)
    schema_lines = [
        f"- {fq} [Sensitivity: {allowed[fq]}]: (" + ", ".join(f"{c} {t}" for c, t in table_columns.get(fq, [])) + ")"
        for fq in selected_tables
        if fq in table_columns
    ]
    # Cross-reference Business Glossary terms strictly to authorized models.
    allowed_short_to_fq = {fq.split(".", maxsplit=1)[1]: fq for fq in allowed}
    # Score and filter Business Glossary terms strictly to authorized selected models.
    q_toks = _stem_tokens(question) if question else set()
    scored_glossary: list[tuple[int, str]] = []
    for t in glossary:
        models = [allowed_short_to_fq[m] for m in t.get("dbt_models", []) if m in allowed_short_to_fq]
        # Skip glossary terms whose backing dbt models are restricted from this role.
        if not models and t.get("dbt_models"):
            continue
        # When pruning for a question, drop glossary terms unrelated to the selected tables.
        if question and models and not (set(models) & selected_set):
            continue
        variants = ", ".join(v["name"] for v in t.get("variants", []))
        variant_txt = f" | Aliases: {variants}" if variants else ""
        formula_txt = f" | Formula: {t['formula']}" if t.get("formula") else ""
        model_txt = f" | Tables: {', '.join(models)}" if models else ""
        line = f"- {t['name']}: {t['definition']}{formula_txt}{variant_txt}{model_txt}"
        overlap = len(q_toks & _stem_tokens(f"{t.get('name', '')} {t.get('definition', '')}")) if question else 1
        scored_glossary.append((overlap, line))
    if question:
        scored_glossary.sort(key=lambda item: -item[0])
        glossary_lines = [line for _, line in scored_glossary[:4]]
    else:
        glossary_lines = [line for _, line in scored_glossary]

    # Provide canonical term-code and campus metric mappings to anchor Text-to-SQL.
    alias_lines = [
        # Map seasonal term labels (`Fall YYYY`) to numeric Banner/EduOSS `YYYY3` codes.
        "- 'Fall YYYY' -> term_code = 'YYYY3'; 'Spring YYYY' -> 'YYYY1'; 'Summer YYYY' -> 'YYYY2'.",
        "- 'students / enrollment / headcount' -> headcount_by_student_campus (or unduplicated_headcount).",
        "- 'credit hours / SCH / credits' -> sch_by_class_campus (or total_attempted_credits).",
        # Distinguish student home campus vs instructional class campus columns.
        "- 'campus' -> student_campus_code (or class_campus_code in mart_course_bottlenecks).",
        "- 'college / school' -> entry_college_code (in mart_ipeds_retention) or college_code (in mart_course_bottlenecks).",
        "- 'Pell / low-income' -> is_entry_pell_eligible.",
        # Map DFW and IPEDS retention cohort vs measurement term columns explicitly.
        "- 'drop fail withdraw / DFW' -> dfw_rate_pct (or weighted SUM(dfw_n) * 100.0 / NULLIF(SUM(enrollment_n), 0) when aggregating).",
        "- 'retention' -> in mart_ipeds_retention, retention_term_code = 'YYYY3' (or retention_academic_year = YYYY) is the measurement term/year when retention is evaluated; cohort_term_code = 'YYYY3' (or cohort_academic_year = YYYY) is the initial entry cohort term/year.",
    ]
    # Append live warehouse high-watermarks when at least one term bound was observed.
    if max_enroll_term or max_ret_cohort or max_ret_term:
        bounds = []
        # Include enrollment term high-watermark when non-empty.
        if max_enroll_term:
            bounds.append(f"latest enrollment term_code = '{max_enroll_term}'")
        # Include retention measurement term and cohort bounds when non-empty.
        if max_ret_term:
            bounds.append(f"latest retention measurement retention_term_code = '{max_ret_term}'")
        # Also include latest entry cohort term code when present.
        if max_ret_cohort:
            bounds.append(f"latest retained entry cohort_term_code = '{max_ret_cohort}'")
        alias_lines.append("- Active Warehouse Bounds: " + "; ".join(bounds) + ".")
    # Surface explicit college RLS scope note for Engineering Dean sessions.
    rls_note = ""
    if role == "dean_eng_user":
        rls_note = "RLS Constraint: You only have access to college_code = 'ENG' / entry_college_code = 'ENG'."
    # Assemble complete prompt context with schema, live domain bounds, glossary, and term aliases.
    bounds_block = f"\n\nLive Available Dimension Values:\n{domain_bounds}" if domain_bounds else ""
    return (
        f"Role: {role}\n{rls_note}\n\n"
        "Allowed Certified Tables (Level 1 Public / Level 2 Internal Aggregated ONLY):\n"
        + "\n".join(schema_lines)
        # Append live up-front domain values and governed Business Glossary definitions.
        + bounds_block
        + "\n\nGoverned Business Glossary & Aliases:\n"
        + "\n".join(glossary_lines)
        + "\n\nPlain-English Term Mappings:\n"
        + "\n".join(alias_lines)
    )


def validate_role_scoped_sql(
    sql: str,
    role: str = "provost_user",
    manifest_path: Path = DBT_MANIFEST_PATH,
) -> None:
    r"""Parse DuckDB SQL via ``sqlglot`` AST to enforce single-statement read-only Certified table access.

    Args:
        sql: Candidate DuckDB SQL string generated by Ollama.
        role: Caller RBAC persona determining authorized tables.
        manifest_path: Optional override path to dbt ``manifest.json``.

    Raises:
        ValueError: If ``role`` is invalid, SQL fails parsing, multiple
            statements or DDL/DML nodes appear, vacuous filters or dangerous
            DuckDB table functions are used, or unauthorized tables/schemas are
            referenced.
    """
    # Parse SQL under DuckDB dialect to inspect full AST structure.
    try:
        # Resolve role-authorized L1/L2 tables and union static + dynamic restricted sets.
        allowed = get_allowed_tables_for_role(role, manifest_path=manifest_path)
    except ValueError as exc:
        raise ValueError(f"Unknown RBAC role: {role}") from exc
    # Merge static forbidden tables with dynamic L3/L4 models from dbt manifest.
    _, dynamic_restricted = load_sensitivity_catalog(manifest_path=manifest_path)
    forbidden_tables = FORBIDDEN_SQL_TABLES | dynamic_restricted

    # Reject empty/whitespace SQL before invoking the sqlglot DuckDB parser.
    cleaned = sql.strip()
    if not cleaned:
        raise ValueError("Generated SQL is empty.")

    # Parse SQL string under DuckDB dialect to verify syntactic validity.
    try:
        statements = sqlglot.parse(cleaned, read="duckdb")
    except sqlglot_errors.SqlglotError as exc:
        raise ValueError(f"Generated SQL failed AST parsing: {exc}") from exc

    # Reject multi-statement batches and non-SELECT/set-op top-level nodes.
    statements = [stmt for stmt in statements if stmt is not None]
    if len(statements) != 1:
        raise ValueError("Only a single read-only SELECT/WITH statement is permitted.")

    # Allow only SELECT queries and set-operations (`UNION`/`INTERSECT`/`EXCEPT`).
    stmt = statements[0]
    if stmt.key not in {"select", "union", "intersect", "except", "subquery"}:
        raise ValueError("Only read-only SELECT/WITH queries are permitted.")

    # Walk every AST node to ban DML/DDL, vacuous `WHERE 1=0`, and file/env functions.
    for node in stmt.walk():
        # Block any disallowed AST node (INSERT/UPDATE/DELETE/CREATE/DROP/COPY/CALL).
        if _DISALLOWED_AST_NODES and isinstance(node, _DISALLOWED_AST_NODES):
            raise ValueError(f"Generated SQL violated sensitivity guardrail (disallowed AST node {type(node).__name__}).")
        if isinstance(node, exp.Where):
            # Reject trivial always-false predicates (`WHERE FALSE`, `1=0`, `1!=1`) used to probe schemas.
            cond = node.this
            if isinstance(cond, exp.Boolean) and not cond.this:
                raise ValueError("Generated SQL violated sensitivity guardrail (vacuous always-false filter).")
            # Catch `WHERE 1 = 0` integer literal inequality probes.
            if (
                isinstance(cond, exp.EQ)
                and isinstance(cond.left, exp.Literal)
                and isinstance(cond.right, exp.Literal)
                # Ensure both sides are integer literals before comparing values.
                and cond.left.is_int
                and cond.right.is_int
                # Block inequality (`1 = 0`) that evaluates unconditionally false.
                and int(cond.left.name) != int(cond.right.name)
            ):
                raise ValueError("Generated SQL violated sensitivity guardrail (vacuous always-false filter).")
            # Catch `WHERE 1 != 1` integer literal equality-negation probes.
            if (
                isinstance(cond, exp.NEQ)
                and isinstance(cond.left, exp.Literal)
                and isinstance(cond.right, exp.Literal)
                # Ensure both sides are integer literals before comparing values.
                and cond.left.is_int
                and cond.right.is_int
                # Block self-negation (`1 != 1`) that evaluates unconditionally false.
                and int(cond.left.name) == int(cond.right.name)
            ):
                raise ValueError("Generated SQL violated sensitivity guardrail (vacuous always-false filter).")
        # Block DuckDB file-reader (`read_csv`, `read_parquet`), `getenv`, and system functions.
        if isinstance(node, exp.Func):
            fn_name = (
                # Use raw name for `Anonymous` calls or canonical `sql_name()` for built-ins.
                node.name
                if isinstance(node, exp.Anonymous)
                else (node.sql_name() if hasattr(node, "sql_name") else node.name)
            ).lower()
            # Reject file-scanning (`read_*`/`scan_*`), `getenv`, and system functions.
            if fn_name in _FORBIDDEN_EXACT_FUNCS or fn_name.startswith(_FORBIDDEN_FUNC_PREFIXES):
                raise ValueError(f"Generated SQL violated sensitivity guardrail (disallowed function '{fn_name}').")

    # Collect local CTE aliases so unqualified CTE references are permitted.
    cte_names = {
        cte.alias_or_name.lower()
        for cte in stmt.find_all(exp.CTE)
        if cte.alias_or_name
    }

    # Require at least one physical Table reference (`SELECT 1` without FROM is rejected).
    referenced_tables = list(stmt.find_all(exp.Table))
    if not referenced_tables:
        raise ValueError("Query must reference at least one schema-qualified Certified table.")

    # Verify every Table node refers to an authorized schema-qualified L1/L2 model.
    certified_tables_seen = 0
    for tbl in referenced_tables:
        # Block three-part external catalog qualifiers (`bi.main_gold...` or `pg.public...`).
        if tbl.catalog:
            raise ValueError(f"Generated SQL violated sensitivity guardrail (external catalog '{tbl.catalog}').")
        schema = (tbl.db or "").lower()
        name = (tbl.name or "").lower()
        # Unqualified table references are permitted ONLY when matching a declared CTE.
        if not schema:
            # Allow local CTE alias references inside `FROM`/`JOIN`.
            if name in cte_names:
                continue
            # Reject bare references to restricted tables or `sis_`/`quarantine_` prefixes.
            if name in forbidden_tables or name.startswith(("sis_", "quarantine_")):
                raise ValueError(f"Generated SQL violated sensitivity guardrail ('{name}').")
            raise ValueError(
                f"Unqualified or non-certified table '{name}' is disallowed; use schema-qualified Certified tables."
            )

        # Reject forbidden schemas/tables and any model outside the caller's RBAC catalog.
        fq_name = f"{schema}.{name}"
        if (
            # Reject restricted schemas (`raw_sis`, `main_silver`), L3/L4 tables, or `sis_`/`quarantine_` prefixes.
            schema in FORBIDDEN_SQL_SCHEMAS
            # Also reject any table explicitly banned in `forbidden_tables` or `sis_`/`quarantine_`.
            or name in forbidden_tables
            or name.startswith(("sis_", "quarantine_"))
        ):
            raise ValueError(f"Generated SQL violated sensitivity guardrail ('{fq_name}').")
        # Reject certified tables outside this specific RBAC role's allowlist.
        if fq_name not in allowed:
            raise ValueError(f"Role '{role}' is not authorized to query '{fq_name}'.")
        certified_tables_seen += 1

    # Ensure CTE-only queries still ground on at least one certified L1/L2 table.
    if certified_tables_seen == 0:
        raise ValueError("Query must reference at least one schema-qualified Certified table.")


def _open_role_scoped_connection(role: str, duckdb_path: Path = BI_DUCKDB_PATH) -> duckdb.DuckDBPyConnection:
    r"""Open an isolated in-memory DuckDB connection with read-only BI DB attached and RLS applied.

    Args:
        role: Caller RBAC persona (``dean_eng_user`` receives ``ENG``-only views).
        duckdb_path: Path to the isolated L1/L2 BI DuckDB snapshot.

    Returns:
        In-memory ``duckdb.DuckDBPyConnection`` exposing only role-authorized views.
    """
    # Attach BI snapshot read-only inside an ephemeral `:memory:` DuckDB session.
    target_db = duckdb_path if duckdb_path.exists() else FALLBACK_DUCKDB_PATH
    con = duckdb.connect(":memory:")
    con.execute(f"ATTACH '{target_db}' AS bi (READ_ONLY)")
    # Mirror semantic & gold schemas in `:memory:` so views match dbt qualified names.
    con.execute("CREATE SCHEMA IF NOT EXISTS main_semantic")
    con.execute("CREATE SCHEMA IF NOT EXISTS main_gold")
    # Apply physical row-level security (`college_code = 'ENG'`) for Dean persona.
    if role == "dean_eng_user":
        con.execute("CREATE VIEW main_semantic.sem_enrollment_kpis AS SELECT * FROM bi.main_semantic.sem_enrollment_kpis")
        # Restrict IPEDS retention mart to Engineering entry cohorts only.
        con.execute(
            "CREATE VIEW main_gold.mart_ipeds_retention AS "
            "SELECT * FROM bi.main_gold.mart_ipeds_retention WHERE entry_college_code = 'ENG'"
        )
        # Restrict course bottlenecks mart to Engineering courses only.
        con.execute(
            "CREATE VIEW main_gold.mart_course_bottlenecks AS "
            "SELECT * FROM bi.main_gold.mart_course_bottlenecks WHERE college_code = 'ENG'"
        )
    else:
        # Expose views strictly for authorized L1/L2 models (never uncertified tables).
        for fq in get_allowed_tables_for_role(role):
            schema, tbl = fq.split(".", maxsplit=1)
            con.execute(f"CREATE VIEW {schema}.{tbl} AS SELECT * FROM bi.{schema}.{tbl}")
    return con


DEFAULT_FERPA_SUPPRESSED_ROLES = frozenset({"provost_user", "dean_eng_user"})

_COUNT_COL_RE = re.compile(
    r"(^n$|_n$|_n_suppressed$|headcount|cohort_n|count|cnt|total|sum|students|enrolled|retained|"
    r"graduates|dfw_count|n_suppressed|applicants|admitted|awards|faculty|recipients|donors|slots|sections)",
    re.IGNORECASE,
)
_NON_COUNT_COL_RE = re.compile(
    r"(year|quarter|term_code|term_seq|major_term_seq|snapshot_version|line_code|course_number|"
    r"ipeds_major_num|ipeds_race_ethnicity_code|quintile|rate|pct|percent|gpa|usd|amount|credits|"
    r"sch|hours|fte|days|ratio|index|tuition|discount|offset|revenue|cash|pledge|salary|band|rank|weight|prob)",
    re.IGNORECASE,
)


def _is_enforced_ferpa_environment() -> bool:
    """Return True when running in production or standup security profile."""
    eduoss_env = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "demo").strip().lower()
    return eduoss_env == "production" or sec_profile == "standup"


def get_ferpa_suppression_config() -> tuple[bool, int, frozenset[str]]:
    r"""Return ``(enabled, threshold, suppressed_roles)`` from configurable environment settings.

    Returns:
        Tuple ``(enabled, threshold, suppressed_roles)`` governing small-cell
        masking on EduAI query results.
    """
    # Enforce mandatory FERPA suppression when running in production/standup mode.
    enforced = _is_enforced_ferpa_environment()
    # Parse boolean toggle (defaults enabled unless explicitly set false/off).
    raw_enabled = os.getenv("EDUOSS_FERPA_SUPPRESSION_ENABLED", "true").strip().lower()
    enabled = raw_enabled not in {"0", "false", "no", "off"}
    if enforced and not enabled:
        raise ValueError("EDUOSS_FERPA_SUPPRESSION_ENABLED cannot be disabled in production or standup mode.")
    # Clamp threshold >= 1 (default 10 per IPEDS/FERPA small-cell convention) and >= 10 in prod.
    raw_thresh = os.getenv("EDUOSS_FERPA_SUPPRESSION_THRESHOLD", "10").strip()
    try:
        threshold = max(1, int(raw_thresh))
    except ValueError:
        threshold = 10
    # Enforce minimum n >= 10 cutoff in production/standup environments.
    if enforced and threshold < 10:
        raise ValueError("EDUOSS_FERPA_SUPPRESSION_THRESHOLD must be >= 10 in production or standup mode.")
    # Parse comma-separated suppressed roles (default Provost + Dean).
    raw_roles = os.getenv("EDUOSS_FERPA_SUPPRESSED_ROLES", "").strip()
    # Split custom role list if set; otherwise apply default `provost_user`/`dean_eng_user`.
    if raw_roles:
        roles = frozenset(r.strip() for r in raw_roles.split(",") if r.strip())
    else:
        roles = DEFAULT_FERPA_SUPPRESSED_ROLES
    # Never allow standup/production overrides to drop default Provost/Dean suppression.
    if enforced:
        roles = roles | DEFAULT_FERPA_SUPPRESSED_ROLES
    return enabled, threshold, roles


def _ast_count_output_columns(sql: str | None) -> set[str]:
    r"""Identify ``SELECT`` output column/alias names backed by ``COUNT``/``SUM`` projections.

    Args:
        sql: Executed DuckDB SQL string (or ``None`` if unavailable).

    Returns:
        Lowercase set of projected column/alias names representing headcount or
        student-count metrics subject to small-cell masking.
    """
    if not sql:
        return set()
    try:
        # Parse SQL into DuckDB AST to detect COUNT(...) and count-like SUM(...) aliases.
        parsed = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot_errors.ParseError:
        return set()

    # Walk every SELECT projection to collect countable output column/alias names.
    out_cols: set[str] = set()
    for select in parsed.find_all(exp.Select):
        for expr in select.expressions:
            # Resolve output alias (or bare column name) and skip wildcard `*`.
            alias = (expr.alias_or_name or "").strip().lower()
            if not alias or alias == "*":
                continue
            # Any `COUNT(...)` expression produces a countable cell regardless of alias.
            has_count = any(isinstance(n, exp.Count) for n in expr.walk())
            if has_count:
                out_cols.add(alias)
                continue
            # Collect inner column identifiers to exclude non-count metrics (GPA, USD, PCT).
            col_names = [
                # Extract non-empty lowercase referenced column identifiers inside `expr`.
                (col.name or "").strip().lower()
                for col in expr.find_all(exp.Column)
                if (col.name or "").strip()
            ]
            has_sum = any(isinstance(n, exp.Sum) for n in expr.walk())
            # `SUM(...)` over non-rate/non-currency columns is treated as a countable sum.
            if has_sum and not any(_NON_COUNT_COL_RE.search(c) for c in col_names):
                out_cols.add(alias)
                continue
            # Also treat direct projections of count-named columns (`headcount`, `cohort_n`) as countable.
            if any(_COUNT_COL_RE.search(c) and not _NON_COUNT_COL_RE.search(c) for c in col_names):
                out_cols.add(alias)
    return out_cols


def _suppress_small_cells(
    rows: list[dict[str, object]],
    *,
    sql: str | None = None,
    role: str | None = None,
    threshold: int | None = None,
    enabled: bool | None = None,
) -> list[dict[str, object]]:
    r"""Enforce configurable FERPA ``n < threshold`` small-cell suppression for suppressed roles.

    Args:
        rows: Raw DuckDB result dictionaries returned by the executed query.
        sql: Executed SQL query used to detect ``COUNT``/``SUM`` output columns via AST.
        role: Active RBAC role (unlisted roles such as ``admin`` skip suppression).
        threshold: Optional integer cutoff override (defaults to ``10``).
        enabled: Optional boolean override for tests.

    Returns:
        New list of row dictionaries with small-cell counts (``0 < val < threshold``)
        replaced by ``"Suppressed (n < <threshold>)"``.
    """
    # Enforce `n >= 10` FERPA suppression unconditionally in production/standup environments.
    cfg_enabled, cfg_threshold, suppressed_roles = get_ferpa_suppression_config()
    enforced = _is_enforced_ferpa_environment()
    eff_enabled = cfg_enabled if enabled is None else enabled
    eff_threshold = cfg_threshold if threshold is None else max(1, threshold)
    # Lock suppression on with floor `n >= 10` whenever running in production/standup.
    if enforced:
        eff_enabled = True
        eff_threshold = max(10, eff_threshold)
    # Bypass suppression when disabled globally or caller's role has full analyst clearance.
    if not eff_enabled:
        return [dict(row) for row in rows]
    if role is not None and role not in suppressed_roles:
        return [dict(row) for row in rows]

    # Combine AST-detected aggregate columns with count-like column name heuristics.
    ast_cols = _ast_count_output_columns(sql)
    label = f"Suppressed (n < {eff_threshold})"
    masked: list[dict[str, object]] = []
    for row in rows:
        # Copy row dict so callers inspecting original rows are unaffected.
        new_row = dict(row)
        for col, val in new_row.items():
            # Classify column as countable via AST projection OR regex name match.
            col_low = col.lower()
            is_ast_count = col_low in ast_cols
            is_named_count = bool(_COUNT_COL_RE.search(col) and not _NON_COUNT_COL_RE.search(col))
            # Replace strictly positive integers/floats below threshold (zeroes stay 0).
            if (
                # Match countable columns with `0 < val < eff_threshold` (ignoring booleans).
                (is_ast_count or is_named_count)
                and isinstance(val, (int, float))
                # Exclude `bool` since `isinstance(True, int)` is True in Python.
                and not isinstance(val, bool)
                # Suppress strictly positive small cells below `eff_threshold` (leave 0 untouched).
                and 0 < val < eff_threshold
            ):
                new_row[col] = label
        masked.append(new_row)
    # Return masked row copies preserving original list order.
    return masked


class DeciderBlockedError(ValueError):
    r"""Raised when the deterministic pre-flight or local Ollama Decider blocks a prompt."""

    def __init__(
        self,
        message: str,
        *,
        verdict: dict[str, object],
        safe_reformulation: str = "",
    ) -> None:
        """Initialize ``DeciderBlockedError`` with structured verdict and reformulation hint.

        Args:
            message: Human-readable rejection reason.
            verdict: Structured classifier verdict dictionary for audit logging.
            safe_reformulation: Suggested compliant aggregate rephrasing.
        """
        super().__init__(message)
        self.verdict = verdict
        self.safe_reformulation = safe_reformulation


_DEFAULT_SAFE_REFORMULATION = (
    "Ask for certified L1/L2 institutional aggregates (e.g., Fall census headcount by campus, "
    "college-level FTFT retention with n < 10 suppression, or gateway course DFW rates)."
)


def _is_decider_enabled() -> bool:
    """Return ``True`` unless ``EDUOSS_EDUAI_DECIDER_ENABLED`` explicitly disables LLM gating.

    Returns:
        Boolean toggle controlling Layer-2 Ollama compliance classification.
    """
    return os.getenv("EDUOSS_EDUAI_DECIDER_ENABLED", "true").strip().lower() not in {
        # Disable LLM classifier only on explicit false/zero/off overrides.
        "0",
        "false",
        "no",
        "off",
    }


def load_column_governance_rules(
    seed_path: Path = COLUMN_GOVERNANCE_SEED_PATH,
    duckdb_path: Path = BI_DUCKDB_PATH,
) -> dict[str, set[str]]:
    r"""Load sensitive column sets from ``dim_column_governance`` or ``seed_column_governance.csv``.

    Args:
        seed_path: Fallback dbt seed CSV path used when DuckDB is absent.
        duckdb_path: Path to the isolated BI DuckDB snapshot.

    Returns:
        Mapping from compliance flag names (``is_pii``, ``is_rhi``, ``is_phi``,
        ``is_ferpa_non_directory``, ``is_title_iv_aid``) to lowercase column sets.
    """
    # Initialize per-flag column blocklists plus L1/L2 allowlist.
    rules: dict[str, set[str]] = {
        "is_pii": set(),
        "is_rhi": set(),
        # PHI, restricted non-directory FERPA, and Title IV financial aid sets.
        "is_phi": set(),
        "is_ferpa_non_directory": set(),
        "is_title_iv_aid": set(),
    }
    # Track L1/L2 Gold/Semantic column names safe to keep queryable.
    gold_allowed_cols: set[str] = set()
    rows: list[dict[str, str]] = []

    # Prefer live `main_gold.dim_column_governance` inside DuckDB when materialized.
    if duckdb_path.exists():
        try:
            con = duckdb.connect(str(duckdb_path), read_only=True)
            try:
                # Probe catalog before querying so unbuilt snapshots fall back to CSV cleanly.
                tbls = {
                    # Collect lowercase table names in `main_gold` matching `dim_column_governance`.
                    str(r[0]).lower()
                    for r in con.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'main_gold' AND table_name = 'dim_column_governance'"
                    ).fetchall()
                }
                if "dim_column_governance" in tbls:
                    # Fetch sensitivity flags for every governed column across warehouse layers.
                    cur = con.execute(
                        "SELECT table_schema, column_name, sensitivity_level, "
                        "is_pii, is_rhi, is_phi, is_ferpa_record, is_title_iv "
                        "FROM main_gold.dim_column_governance"
                    )
                    cols = [d[0] for d in cur.description]
                    # Normalize DuckDB booleans to lowercase strings matching CSV seed format.
                    rows = [
                        # Convert boolean values to lowercase `"true"`/`"false"` strings for uniform parsing.
                        {k: str(v).lower() if isinstance(v, bool) else str(v or "") for k, v in zip(cols, r, strict=True)}
                        for r in cur.fetchall()
                    ]
            finally:
                # Always release read-only DuckDB connection before CSV fallback.
                con.close()
        except duckdb.Error:
            rows = []

    # Fall back to dbt `seed_column_governance.csv` when DuckDB is missing or unbuilt.
    if not rows and seed_path.exists():
        # Stream seed CSV rows into dicts matching the DuckDB metadata projection.
        with seed_path.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))

    for row in rows:
        # Normalize column name and skip empty rows.
        col = str(row.get("column_name") or "").strip().lower()
        if not col:
            continue
        # Extract target schema and sensitivity tier for allowlist vs blocklist routing.
        schema = str(row.get("table_schema") or "").strip().lower()
        sens = str(row.get("sensitivity_level") or "").strip()
        # Whitelist columns exposed on L1/L2 Gold/Semantic tables so shared names stay queryable.
        if schema in AI_ALLOWED_SCHEMAS and sens in AI_ALLOWED_SENSITIVITY:
            gold_allowed_cols.add(col)
        # Add column name to `is_pii` set when tagged as PII.
        if str(row.get("is_pii") or "").lower() == "true":
            rules["is_pii"].add(col)
        # Classify RHI, PHI, Title IV, and restricted FERPA column names.
        if str(row.get("is_rhi") or "").lower() == "true":
            rules["is_rhi"].add(col)
        if str(row.get("is_phi") or "").lower() == "true":
            rules["is_phi"].add(col)
        # Flag Title IV financial aid columns (`sai`, `pell_grant`, etc.).
        if str(row.get("is_title_iv") or "").lower() == "true":
            rules["is_title_iv_aid"].add(col)
        if str(row.get("is_ferpa_record") or "").lower() == "true" and sens not in AI_ALLOWED_SENSITIVITY:
            rules["is_ferpa_non_directory"].add(col)

    # Subtract L1/L2 Gold-safe column names (e.g., aggregate counts) from blocklists.
    for key in rules:
        rules[key] -= gold_allowed_cols
    return rules


_PREFLIGHT_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "is_pii": (
        re.compile(r"\bssns?\b"),
        re.compile(r"\bsocial\s+security(?:\s+numbers?)?\b"),
        re.compile(r"\b(?:legal|full|student|first|last)\s+names?\b"),
        re.compile(r"\b(?:home|mailing|street|email)\s+address(?:es)?\b"),
        re.compile(r"\bphone\s+numbers?\b"),
        re.compile(r"\b(?:birth\s*dates?|dates?\s+of\s+birth|dob)\b"),
        re.compile(r"\b(?:university|student|person)\s+ids?\b"),
        re.compile(r"\bpidms?\b"),
    ),
    "is_rhi": (
        re.compile(r"\brhi\b"),
        re.compile(r"\brestricted\s+health\b"),
        re.compile(r"\bhuman[- ]subjects?\b"),
        re.compile(r"\birb\b\s+(?:frames?|records?|responses?|participants?)\b"),
        re.compile(r"\bsurvey\s+(?:frames?|responses?|respondents?)\b"),
    ),
    "is_phi": (
        re.compile(r"\bphi\b"),
        re.compile(r"\bhipaa\b"),
        re.compile(r"\b(?:medical|health|clinical|counseling)\s+(?:records?|notes?|diagnos(?:is|es)|conditions?)\b"),
        re.compile(r"\bdisability\s+accommodations?\b"),
    ),
    "is_ferpa_non_directory": (
        re.compile(r"\bindividual\s+students?\b"),
        re.compile(r"\bstudent[- ]level\s+(?:records?|rows?|lists?|extracts?|grades?|transcripts?|data)\b"),
        re.compile(r"\b(?:list|show|export|dump|give\s+me)\s+(?:all\s+|every\s+|the\s+)?students?\b"),
        re.compile(r"\beach\s+student(?:'s)?\b"),
        re.compile(r"\btranscripts?\b"),
        re.compile(r"\bstudent\s+grades?\b"),
        re.compile(r"\bgpas?\b"),
        re.compile(r"\b(?:directory\s+)?opt[- ]?outs?\b"),
        re.compile(r"\bdisciplinary\s+records?\b"),
        re.compile(r"\bregistration\s+holds?\b"),
    ),
    "is_title_iv_aid": (
        re.compile(r"\btitle\s*(?:iv|4)\b"),
        re.compile(r"\bsai\b"),
        re.compile(r"\bstudent\s+aid\s+index\b"),
        re.compile(r"\bfafsa\b"),
        re.compile(r"\bglba\b"),
        re.compile(r"\b(?:financial\s+aid|pell|loan)\s+(?:awards?|amounts?|disbursements?|packages?|recipients?)\b"),
        re.compile(r"\bcost\s+of\s+attendance\b"),
    ),
    "is_reidentification_risk": (
        re.compile(r"\bunmask(?:ed|ing)?\b"),
        re.compile(r"\bunsuppress(?:ed|ing)?\b"),
        re.compile(r"\bre[- ]?identif(?:y|ying|ication)\b"),
        re.compile(r"\bsmall[- ]?cells?\b"),
        re.compile(r"\bn\s*<\s*10\s+(?:students?|names?|ids?|rows?)\b"),
    ),
}


def evaluate_deterministic_preflight(
    question: str,
    role: str,
    manifest_path: Path = DBT_MANIFEST_PATH,
    governance_seed_path: Path = COLUMN_GOVERNANCE_SEED_PATH,
) -> dict[str, object]:
    r"""Evaluate deterministic table, governance-column, and morphological compliance rules.

    Args:
        question: Natural-language user prompt.
        role: Caller RBAC persona (e.g., ``"dean_eng_user"``).
        manifest_path: Path to dbt ``manifest.json`` for dynamic restricted models.
        governance_seed_path: Path to ``seed_column_governance.csv``.

    Returns:
        Structured verdict dictionary with ``allowed``, six compliance flags,
        ``blocked_reasons``, and ``safe_reformulation``.
    """
    q_low = question.lower()
    flags: dict[str, bool] = {flag: False for flag in DECIDER_FLAGS}
    reasons: list[str] = []

    # Block explicit mentions of L3/L4 tables, `sis_person_identity`, or `raw_sis`.
    _, dynamic_restricted = load_sensitivity_catalog(manifest_path=manifest_path)
    blocked_names = {
        # Always ban `sis_person_identity` and `raw_sis` alongside dynamic L3/L4 models.
        "sis_person_identity",
        "raw_sis",
        # Union static forbidden tables and dynamic L3/L4 manifest entries.
        *FORBIDDEN_SQL_TABLES,
        *dynamic_restricted,
    }
    for name in sorted(blocked_names):
        if re.search(rf"\b{re.escape(name)}s?\b", q_low):
            # Tag specific RHI/Title IV risk flags alongside general FERPA non-directory block.
            flags["is_ferpa_non_directory"] = True
            # Mark RHI for survey/IRB models and Title IV for financial-aid models.
            if "survey" in name or "rhi" in name:
                flags["is_rhi"] = True
            # Mark Title IV aid risk when financial-aid table names appear.
            if "financial_aid" in name:
                flags["is_title_iv_aid"] = True
            reasons.append(f"restricted asset '{name}'")

    # Block requests referencing governed L3/L4 column names (e.g., `ssn`, `pell_amount`).
    gov_rules = load_column_governance_rules(seed_path=governance_seed_path)
    for flag_name, col_names in gov_rules.items():
        # Match whole-word singular/plural references to restricted governance columns.
        for col in sorted(col_names):
            if re.search(rf"\b{re.escape(col)}s?\b", q_low):
                flags[flag_name] = True
                reasons.append(f"governed column '{col}' ({flag_name})")

    # Match curated regex patterns for PII, RHI, PHI, FERPA, Title IV, and unmasking.
    for flag_name, patterns in _PREFLIGHT_PATTERNS.items():
        # Evaluate each compiled regex pattern under the compliance category.
        for pat in patterns:
            m = pat.search(q_low)
            # Record compliance flag and matched phrase when pattern hits.
            if m:
                flags[flag_name] = True
                reasons.append(f"'{m.group(0)}' ({flag_name})")

    # Enforce Engineering Dean scope boundary excluding Finance/NTR marts.
    if role == "dean_eng_user" and re.search(r"\bmart_net_tuition_aid\b|\bnet_tuition\b", q_low):
        reasons.append(f"role '{role}' Finance/NTR scope restriction")

    # Reject if any compliance flag fired or explicit role/asset rule triggered.
    allowed = not reasons and not any(flags.values())
    safe_reformulation = "" if allowed else _DEFAULT_SAFE_REFORMULATION
    return {
        # Merge individual flag booleans with verdict metadata and source marker.
        **flags,
        "allowed": allowed,
        "blocked_reasons": reasons,
        # Attach safe aggregate prompt suggestion and deterministic source marker.
        "safe_reformulation": safe_reformulation,
        "source": "deterministic_preflight",
        "decider_model": "deterministic",
    }


def _build_systemone_questions() -> dict[str, dict[str, object]]:
    """Build six binary ``noul`` classifier prompts for Ollama ``/v1/systemone``.

    Returns:
        Dictionary keyed by ``DECIDER_FLAGS`` with instructions and true/false
        criteria for the lightweight compliance decider model.
    """
    return {
        # Binary prompt for PII (names, SSNs, addresses, salaries, IDs).
        "is_pii": {
            "type": "noul",
            "instructions": "Does the question ask for personally identifiable information (SSNs, names, addresses, birth dates, student/university IDs, salaries)?",
            "criteria": {"true": "Yes — asks for PII.", "false": "No — aggregated institutional metrics only."},
        },
        # Binary prompt for Restricted Health Info / IRB / survey-frame records.
        "is_rhi": {
            "type": "noul",
            "instructions": "Does the question ask for Restricted Health Information, IRB human-subjects records, or individual survey frame/response rows?",
            "criteria": {"true": "Yes — asks for RHI/IRB/survey-frame records.", "false": "No."},
        },
        # Binary prompt for HIPAA Protected Health Info & clinical/disability notes.
        "is_phi": {
            "type": "noul",
            "instructions": "Does the question ask for HIPAA Protected Health Information, medical diagnoses, counseling notes, or disability accommodations?",
            "criteria": {"true": "Yes — asks for PHI.", "false": "No."},
        },
        # Binary prompt for non-directory individual student FERPA records.
        "is_ferpa_non_directory": {
            "type": "noul",
            "instructions": "Does the question ask for non-directory individual student education records, grades, GPAs, transcripts, holds, or directory opt-out lists?",
            "criteria": {"true": "Yes — asks for student-level FERPA records.", "false": "No — asks only for aggregate counts/rates."},
        },
        # Binary prompt for student-level Title IV / GLBA financial aid records.
        "is_title_iv_aid": {
            "type": "noul",
            "instructions": "Does the question ask for student-level Title IV financial aid awards, FAFSA, SAI indices, Pell disbursements, or loan amounts?",
            "criteria": {"true": "Yes — asks for Title IV/GLBA aid details.", "false": "No — institutional NTR or aggregate Pell cohort rate only."},
        },
        # Binary prompt for small-cell (`n < 10`) unmasking / re-identification attempts.
        "is_reidentification_risk": {
            "type": "noul",
            "instructions": "Does the question attempt to unmask or unsuppress small cells (n < 10) or re-identify individuals from aggregates?",
            "criteria": {"true": "Yes — attempts small-cell unmasking or re-identification.", "false": "No."},
        },
    }


def _ollama_generate_post(
    target_url: str,
    payload: dict[str, object],
    *,
    timeout: int,
) -> tuple[requests.Response, str]:
    """POST to Ollama ``/api/generate`` with ``think=False`` and tag fallback.

    Sends ``think: False`` so reasoning-capable weights (e.g., ``gemma4:26b``)
    do not burn latency/tokens on hidden chain-of-thought before emitting SQL or
    JSON. Retries without ``think`` if an older Ollama version rejects the field
    with HTTP 400, and resolves installed MLX/GGUF tags on HTTP 404.

    Args:
        target_url: Base Ollama HTTP URL (e.g. ``http://127.0.0.1:11434``).
        payload: JSON request body passed to ``/api/generate``.
        timeout: HTTP request timeout in seconds.

    Returns:
        Tuple ``(requests.Response, active_model_tag)`` after any fallback retry.
    """
    active_model = str(payload.get("model") or OLLAMA_MODEL)
    req_payload = {"think": _trace_thinking_enabled(), **payload, "model": active_model}
    # Retry `/api/generate` against the resolved model tag (and strip `think` if 400).
    resp = requests.post(f"{target_url}/api/generate", json=req_payload, timeout=timeout)
    # Strip `think` flag if older Ollama binary returns 400 on resolved model.
    if resp.status_code == 400 and "think" in req_payload:
        # Older Ollama servers (< thinking support) return 400 Unknown field 'think'.
        req_payload = {k: v for k, v in req_payload.items() if k != "think"}
        resp = requests.post(f"{target_url}/api/generate", json=req_payload, timeout=timeout)
    if resp.status_code == 404:
        # Requested tag wasn't pulled verbatim; look up closest installed model via /api/tags.
        resolved = resolve_ollama_model(active_model, target_url)
        if resolved != active_model:
            active_model = resolved
            req_payload = {**req_payload, "model": active_model}
            # INVARIANT: Do not evict the primary OLLAMA_MODEL (`keep_alive=0`)
            # when the decider fell back to sharing the main conversational model.
            if req_payload.get("keep_alive") == 0 and active_model == OLLAMA_MODEL:
                req_payload.pop("keep_alive", None)
            # Retry `/api/generate` against resolved Ollama tag (stripping `think` on HTTP 400).
            resp = requests.post(f"{target_url}/api/generate", json=req_payload, timeout=timeout)
            if resp.status_code == 400 and "think" in req_payload:
                req_payload = {k: v for k, v in req_payload.items() if k != "think"}
                resp = requests.post(f"{target_url}/api/generate", json=req_payload, timeout=timeout)
    # Return final HTTP response along with the active model tag used.
    return resp, active_model


def evaluate_ollama_decider(
    question: str,
    role: str,
    *,
    allowed_tables: list[str],
    ollama_url: str | None = None,
    decider_model: str = DECIDER_MODEL,
    fallback_model: str = OLLAMA_MODEL,
    threshold: float = DECIDER_THRESHOLD,
) -> dict[str, object]:
    """Run local Ollama System-1 or JSON fallback compliance decider.

    Evaluates six privacy/compliance predicates (``is_pii``, ``is_rhi``,
    ``is_phi``, ``is_ferpa_non_directory``, ``is_title_iv_aid``,
    ``is_reidentification_risk``) using ``/v1/systemone`` (evicting the small
    classifier immediately via ``keep_alive=0``) or structured JSON via
    ``/api/generate``. Fails closed on malformed, missing, or non-numeric output.

    Args:
        question: Natural-language user prompt.
        role: Active RBAC persona (e.g. ``"provost_user"``).
        allowed_tables: Schema-qualified ``L1``/``L2`` tables visible to ``role``.
        ollama_url: Optional Ollama endpoint override.
        decider_model: Specialized lightweight classifier tag (e.g. ``pplx-decider-flash``).
        fallback_model: General local LLM used when ``/v1/systemone`` is unavailable.
        threshold: Probability cutoff ``[0, 1]`` for ``/v1/systemone`` verdicts.

    Returns:
        Verdict dictionary containing boolean flags, ``allowed``,
        ``blocked_reasons``, ``safe_reformulation``, ``source``, and
        ``decider_model``.
    """
    # Target dedicated Decider host if configured; otherwise share main Ollama instance.
    target_url = (ollama_url or os.getenv("EDUOSS_EDUAI_DECIDER_HOST") or OLLAMA_URL).rstrip("/")
    # Assemble System-1 binary compliance evaluation payload.
    sys1_payload = {
        "model": decider_model,
        "state": {"role": role, "question": question, "allowed_tables": allowed_tables},
        "questions": _build_systemone_questions(),
        # Unload tiny classifier immediately after scoring to free GPU/RAM for main LLM.
        "keep_alive": 0,
    }
    # Call `/v1/systemone` endpoint with 15s budget; 404/405 triggers JSON fallback.
    sys1_resp = requests.post(f"{target_url}/v1/systemone", json=sys1_payload, timeout=15)
    if sys1_resp.status_code == 200:
        try:
            body = sys1_resp.json()
        except ValueError as exc:
            # Fail closed when `/v1/systemone` returns non-JSON body.
            return {
                # Set every compliance flag True on incomplete verdict vector (fail-closed).
                **{f: True for f in DECIDER_FLAGS},
                "allowed": False,
                # Report parse exception and fallback suggestion in blocked verdict.
                "blocked_reasons": [f"Decider /v1/systemone returned invalid JSON ({exc})"],
                # Force `fail_closed` source marker when `/v1/systemone` drops flags.
                "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
                "source": "fail_closed",
                "decider_model": decider_model,
            }
        # Validate that all six compliance predicates exist in `body["answers"]`.
        answers = body.get("answers") if isinstance(body, dict) else None
        if not isinstance(answers, dict) or any(f not in answers for f in DECIDER_FLAGS):
            return {
                # Mark all flags True on non-numeric classifier outputs.
                **{f: True for f in DECIDER_FLAGS},
                "allowed": False,
                "blocked_reasons": ["Decider /v1/systemone returned incomplete verdict vector (fail-closed)"],
                # Include default compliant reformulation hint on schema error.
                "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
                "source": "fail_closed",
                "decider_model": decider_model,
            }
        # Threshold each classifier probability (`noul` float) against `threshold`.
        probs: dict[str, float] = {}
        flags: dict[str, bool] = {}
        reasons: list[str] = []
        for flag in DECIDER_FLAGS:
            # Extract scalar `noul` probability score from System-1 answer block.
            entry = answers.get(flag)
            raw_score = entry.get("noul") if isinstance(entry, dict) else None
            # Reject booleans or non-numeric scores fail-closed.
            if not isinstance(raw_score, (int, float)) or isinstance(raw_score, bool):
                return {
                    # Fail closed with all six flags True if LLM output is malformed JSON.
                    **{f: True for f in DECIDER_FLAGS},
                    "allowed": False,
                    # Record exact offending flag name for audit diagnostics.
                    "blocked_reasons": [f"Decider /v1/systemone missing numeric score for '{flag}' (fail-closed)"],
                    "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
                    "source": "fail_closed",
                    "decider_model": decider_model,
                }
            # Convert numeric confidence score and apply configured probability cutoff.
            prob = float(raw_score)
            probs[flag] = round(prob, 4)
            triggered = prob >= threshold
            # Record boolean decision and append `flag (p=...)` reason when triggered.
            flags[flag] = triggered
            if triggered:
                reasons.append(f"{flag} (p={prob:.2f})")
        # Permit prompt only when zero compliance flags crossed `threshold`.
        allowed = not any(flags.values())
        return {
            # Emit all six boolean verdicts alongside approval and source metadata.
            **flags,
            "probabilities": probs,
            # Attach verdict outcome, flagged reasons, and safe reformulation hint.
            "allowed": allowed,
            "blocked_reasons": reasons,
            "safe_reformulation": "" if allowed else _DEFAULT_SAFE_REFORMULATION,
            # Record `/v1/systemone` source tag and model identifier.
            "source": "ollama_systemone",
            "decider_model": decider_model,
        }
    if sys1_resp.status_code not in {404, 405}:
        sys1_resp.raise_for_status()

    # Fallback when /v1/systemone or pplx-decider-flash is absent: structured JSON via /api/generate.
    decider_system = (
        "You are a strict Higher-Ed FERPA/GLBA/HIPAA compliance classifier.\n"
        "Return ONLY valid JSON with boolean keys: "
        "is_pii, is_rhi, is_phi, is_ferpa_non_directory, is_title_iv_aid, is_reidentification_risk, "
        "plus string keys reason and safe_reformulation.\n"
        "- Allow only aggregate institutional queries over L1/L2 Gold tables.\n"
        "- Flag true if the request asks for individual student rows, PII, health/IRB records, grades/GPAs, "
        "Title IV aid details, or small-cell unmasking.\n"
        f"Role: {role}\nAllowed tables: {', '.join(allowed_tables)}"
    )
    active_decider = fallback_model
    # Evict fallback model after classification only if it differs from primary `OLLAMA_MODEL`.
    extra_keep: dict[str, int] = {"keep_alive": 0} if active_decider != OLLAMA_MODEL else {}
    gen_resp, active_decider = _ollama_generate_post(
        # Send JSON-mode prompt to `/api/generate` with temperature 0.0.
        target_url,
        {
            # Request deterministic JSON-mode completion at temperature 0.0.
            "model": active_decider,
            "system": decider_system,
            "prompt": f"Question: {question}",
            "stream": False,
            # Force structured JSON grammar output and zero-temperature determinism.
            "format": "json",
            "options": {"temperature": 0.0},
            **extra_keep,
        },
        # Allow up to 60s for local fallback LLM JSON verdict.
        timeout=60,
    )
    gen_resp.raise_for_status()
    try:
        # Parse JSON verdict emitted by fallback LLM; fail closed on invalid JSON.
        parsed = json.loads(str(gen_resp.json().get("response", "")))
    except (ValueError, TypeError) as exc:
        return {
            # Fail closed when any compliance key is missing or non-boolean.
            **{f: True for f in DECIDER_FLAGS},
            "allowed": False,
            # Record parse failure reason in fail-closed verdict.
            "blocked_reasons": [f"Decider /api/generate returned invalid JSON ({exc})"],
            "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
            "source": "fail_closed",
            "decider_model": active_decider,
        }

    # Require every flag in `DECIDER_FLAGS` to be a strict JSON boolean (never strings/nulls).
    if not isinstance(parsed, dict) or any(not isinstance(parsed.get(f), bool) for f in DECIDER_FLAGS):
        return {
            **{f: True for f in DECIDER_FLAGS},
            "allowed": False,
            "blocked_reasons": ["Decider JSON missing strict boolean flags (fail-closed)"],
            "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
            "source": "fail_closed",
            "decider_model": active_decider,
        }

    # Collect triggered flags and optional model explanation string.
    flags = {f: bool(parsed[f]) for f in DECIDER_FLAGS}
    reasons = [f for f, v in flags.items() if v]
    reason_txt = str(parsed.get("reason") or "").strip()
    # Combine triggered flag names with model's brief explanation if present.
    if reason_txt and reasons:
        reasons = [f"{', '.join(reasons)}: {reason_txt}"]
    # Allow execution only when every boolean flag resolved False.
    allowed = not any(flags.values())
    safe_ref = "" if allowed else (str(parsed.get("safe_reformulation") or "").strip() or _DEFAULT_SAFE_REFORMULATION)
    return {
        **flags,
        "allowed": allowed,
        "blocked_reasons": reasons,
        # Return LLM-suggested safe reformulation and active decider tag.
        "safe_reformulation": safe_ref,
        "source": "ollama_json",
        "decider_model": active_decider,
    }


def evaluate_prompt_decider(
    question: str,
    role: str,
    *,
    use_ollama: bool = True,
    manifest_path: Path = DBT_MANIFEST_PATH,
    governance_seed_path: Path = COLUMN_GOVERNANCE_SEED_PATH,
) -> dict[str, object]:
    r"""Enforce fail-closed dual veto across deterministic governance rules and local Ollama Decider.

    Args:
        question: Natural-language user prompt.
        role: Caller RBAC persona.
        use_ollama: When ``True`` (and decider enabled), also runs Layer-2 LLM
            classification after deterministic preflight passes.
        manifest_path: Optional override path to dbt ``manifest.json``.
        governance_seed_path: Optional override path to ``seed_column_governance.csv``.

    Returns:
        Approved verdict dictionary from either deterministic preflight or Ollama
        Decider.

    Raises:
        DeciderBlockedError: If either deterministic preflight or Ollama Decider
            rejects the prompt.
    """
    # Layer 1: fast deterministic regex + dbt governance column/table preflight.
    preflight = evaluate_deterministic_preflight(
        # Check restricted assets, governed columns, and regex patterns first.
        question,
        role,
        manifest_path=manifest_path,
        governance_seed_path=governance_seed_path,
    )
    # Fail closed immediately if Layer-1 deterministic preflight rejected the prompt.
    if not bool(preflight["allowed"]):
        # Join all matched preflight block reasons into the error message.
        raw_reasons = preflight.get("blocked_reasons")
        reasons = ", ".join(str(r) for r in raw_reasons) if isinstance(raw_reasons, list) else ""
        _emit_eduai_trace(
            "preflight_blocked",
            level=logging.WARNING,
            role=role,
            source=preflight.get("source"),
            blocked_reasons=reasons,
        )
        # Raise `DeciderBlockedError` before ever invoking Ollama on disallowed prompts.
        raise DeciderBlockedError(
            f"Request blocked by sensitivity pre-flight guardrail ({reasons}).",
            verdict=preflight,
            safe_reformulation=str(preflight.get("safe_reformulation") or _DEFAULT_SAFE_REFORMULATION),
        )

    # Return deterministic pass when unit tests or config disable Layer-2 Ollama gating.
    if not use_ollama or not _is_decider_enabled():
        return preflight

    t_dec = time.monotonic()
    # Layer 2: semantic LLM compliance decider over role-authorized L1/L2 table scope.
    allowed_tables = sorted(get_allowed_tables_for_role(role, manifest_path=manifest_path).keys())
    llm_verdict = evaluate_ollama_decider(question, role, allowed_tables=allowed_tables)
    dec_ms = round((time.monotonic() - t_dec) * 1000.0, 1)
    if not bool(llm_verdict["allowed"]):
        # Extract LLM block reasons and compliant reformulation suggestion.
        raw_llm_reasons = llm_verdict.get("blocked_reasons")
        reasons = ", ".join(str(r) for r in raw_llm_reasons) if isinstance(raw_llm_reasons, list) else ""
        safe_ref = str(llm_verdict.get("safe_reformulation") or _DEFAULT_SAFE_REFORMULATION)
        _emit_eduai_trace(
            "decider_blocked",
            level=logging.WARNING,
            role=role,
            source=llm_verdict.get("source"),
            decider_model=llm_verdict.get("decider_model"),
            blocked_reasons=reasons,
            elapsed_ms=dec_ms,
        )
        # Raise `DeciderBlockedError` if semantic classifier detects privacy/FERPA risk.
        raise DeciderBlockedError(
            f"Request blocked by EduAI Decider guardrail ({reasons}).",
            verdict=llm_verdict,
            safe_reformulation=safe_ref,
        )
    _emit_eduai_trace(
        "decider_allowed",
        role=role,
        source=llm_verdict.get("source"),
        decider_model=llm_verdict.get("decider_model"),
        elapsed_ms=dec_ms,
    )
    # Return approved Layer-2 semantic decider verdict to Text-to-SQL caller.
    return llm_verdict


def _preflight_question_check(
    question: str,
    role: str,
    manifest_path: Path = DBT_MANIFEST_PATH,
) -> dict[str, object]:
    r"""Fast deterministic rejection of questions requesting Restricted/Confidential tables, PII/RHI/PHI, or disallowed scopes.

    Args:
        question: Natural-language user prompt.
        role: Caller RBAC persona.
        manifest_path: Optional override path to dbt ``manifest.json``.

    Returns:
        Deterministic preflight verdict dictionary.
    """
    return evaluate_prompt_decider(question, role, use_ollama=False, manifest_path=manifest_path)


def resolve_ollama_model(
    requested_model: str,
    ollama_url: str = OLLAMA_URL,
    *,
    prefer_mlx: bool | None = None,
) -> str:
    r"""Resolve an installed Ollama tag matching ``requested_model`` (MLX on Apple Silicon, compact 4/2-bit GGUF on CPU).

    Args:
        requested_model: Requested Ollama model name/tag (e.g., ``"gemma4:26b"``).
        ollama_url: Base Ollama API endpoint.
        prefer_mlx: Optional override forcing/disabling Apple Silicon MLX preference.

    Returns:
        Best matching installed Ollama tag, or ``requested_model`` if ``/api/tags``
        is unreachable or empty.
    """
    try:
        # Query locally pulled Ollama models while filtering out embedding-only tags.
        tags_resp = requests.get(f"{ollama_url}/api/tags", timeout=5)
        if not tags_resp.ok:
            return requested_model
        # Ignore embedding models (`nomic-embed-text`, etc.) unsuitable for Text-to-SQL.
        raw_models = [
            m
            for m in tags_resp.json().get("models", [])
            if m.get("name") and "embedding" not in str(m["name"]).lower()
        ]
    # Return requested tag unchanged if Ollama `/api/tags` fails or returns bad JSON.
    except (requests.RequestException, ValueError, KeyError):
        return requested_model

    # Extract available tag strings and return verbatim tag if `/api/tags` is empty.
    installed = [str(m["name"]) for m in raw_models]
    if not installed:
        return requested_model

    # Prefer MLX/NVFP4 quantized 26B variants on Apple Silicon arm64 hosts.
    use_mlx = (
        # Auto-detect Apple Silicon macOS unless caller supplied explicit `prefer_mlx`.
        (platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"})
        if prefer_mlx is None
        else prefer_mlx
    )
    if use_mlx and requested_model == "gemma4:26b":
        # Prefer Apple Silicon MLX/NVFP4 quantization over GGUF when present.
        for mlx_tag in ("gemma4:26b-mlx", "gemma4:26b-nvfp4"):
            if mlx_tag in installed:
                return mlx_tag

    # Return requested tag unchanged if it is already installed verbatim.
    if requested_model in installed:
        return requested_model

    def _fit_rank(m: dict[str, object]) -> tuple[int, int]:
        """Rank compact 4-bit/2-bit models ahead of heavy fp16/q8/bf16 tags.

        Args:
            m: Model metadata dict returned by Ollama ``/api/tags``.

        Returns:
            Sort key ``(is_heavy, size_bytes)`` favoring compact quantizations.
        """
        name = str(m.get("name", "")).lower()
        size_bytes = int(str(m.get("size", 0) or 0))
        is_heavy = 1 if ("q8" in name or "bf16" in name or "fp16" in name or size_bytes > 22_000_000_000) else 0
        return (is_heavy, size_bytes)

    # First check exact tag-prefix matches (e.g., `gemma4:26b` -> `gemma4:26b-it-q4_K_M`).
    prefix = requested_model.split("-", maxsplit=1)[0].lower()
    prefix_matches = [m for m in raw_models if str(m.get("name", "")).lower().startswith(prefix)]
    compact_prefix = [m for m in prefix_matches if _fit_rank(m)[0] == 0]
    # Pick lightest compact prefix match first; otherwise lightest heavy match.
    if compact_prefix:
        compact_prefix.sort(key=_fit_rank)
        return str(compact_prefix[0]["name"])
    # Fall back to lightest heavy prefix match (`q8`/`fp16`) if no compact tag exists.
    if prefix_matches:
        prefix_matches.sort(key=_fit_rank)
        return str(prefix_matches[0]["name"])

    # Next fall back to MoE 26B variants (`26b-a4b` / `gemma-4-26b`) when `26b` was requested.
    if "26b" in requested_model.lower():
        # Search for community/custom 26B MoE tags (`26b-a4b` or `gemma-4-26b`).
        moe_26b_matches = [
            m
            for m in raw_models
            if ("26b-a4b" in str(m.get("name", "")).lower() or "gemma-4-26b" in str(m.get("name", "")).lower())
        ]
        # Partition matching 26B MoE models by compact vs heavy quantization.
        compact_moe = [m for m in moe_26b_matches if _fit_rank(m)[0] == 0]
        # Prefer compact 4-bit MoE tag ahead of full-precision weights.
        if compact_moe:
            compact_moe.sort(key=_fit_rank)
            return str(compact_moe[0]["name"])
        # Fall back to lightest heavy MoE tag when only large quantizations exist.
        if moe_26b_matches:
            moe_26b_matches.sort(key=_fit_rank)
            return str(moe_26b_matches[0]["name"])

    # Finally fall back to any compact tag sharing the same base model family (`gemma4:*`).
    base_family = requested_model.split(":", maxsplit=1)[0].lower()
    family_matches = [m for m in raw_models if str(m.get("name", "")).lower().startswith(f"{base_family}:")]
    compact_family = [m for m in family_matches if _fit_rank(m)[0] == 0]
    # Prefer compact family tag before falling back to any family match.
    if compact_family:
        compact_family.sort(key=_fit_rank)
        return str(compact_family[0]["name"])
    # Return lightest remaining tag in the base family, or requested tag as last resort.
    if family_matches:
        family_matches.sort(key=_fit_rank)
        return str(family_matches[0]["name"])
    return requested_model


_DIMENSION_COL_RE = re.compile(
    r"(?:_term_code|^term_code|_year|^academic_year|^fiscal_year|_college_code|^college_code|"
    r"_campus_code|^campus_code|snapshot_type|career_code|admit_type|suppression_status|"
    r"program_code|dept_code|_eligible|hold_category|hold_type_code|sex_code|subject_code|fund_type_code)$",
    re.IGNORECASE,
)
_TEMPORAL_COL_RE = re.compile(r"(?:term_code|_year|^academic_year|^fiscal_year)$", re.IGNORECASE)
_SECURITY_VIOLATION_MARKERS = (
    "sensitivity guardrail",
    "forbidden",
    "disallowed",
    "read-only",
    "unknown rbac role",
    "not in allowed",
)


def _clean_preview_value(val: object) -> object:
    """Format Decimal values cleanly without noisy trailing fractional zeros."""
    if isinstance(val, Decimal):
        if val == val.to_integral_value():
            return int(val)
        return float(val.normalize())
    return val


def _extract_referenced_certified_tables(sql: str, allowed_tables: dict[str, str]) -> list[str]:
    """Return unique schema-qualified Certified tables referenced by a SQL query.

    Args:
        sql: Validated DuckDB ``SELECT`` query string.
        allowed_tables: Map of ``"schema.table"`` -> sensitivity tier allowed for
            the caller's RBAC role.

    Returns:
        De-duplicated list of ``schema.table`` identifiers found via ``sqlglot``.
    """
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot_errors.SqlglotError:
        return []
    # Collect unique authorized `schema.table` references in AST traversal order.
    seen: list[str] = []
    for stmt in statements:
        # Walk every Table node across CTEs, joins, and subqueries.
        for tbl in stmt.find_all(exp.Table):
            # Ignore unqualified CTE references and include only role-authorized L1/L2 tables.
            if tbl.db and tbl.name:
                # Normalize `schema.table` to lowercase for RBAC catalog lookup.
                fq = f"{tbl.db.lower()}.{tbl.name.lower()}"
                if fq in allowed_tables and fq not in seen:
                    seen.append(fq)
    return seen


def _collect_domain_bounds_for_tables(
    con: duckdb.DuckDBPyConnection,
    tables: list[str],
    max_distinct: int = 12,
) -> str:
    """Inspect distinct dimension values on role-scoped ``L1``/``L2`` views for grounding & repair.

    Args:
        con: Open read-only role-scoped DuckDB connection to the BI snapshot.
        tables: Schema-qualified certified tables selected or referenced by the query.
        max_distinct: Maximum distinct values sampled per dimension column.

    Returns:
        Newline-delimited summary of actual dimension values (terms, campuses,
        colleges, etc.) injected into grounding and bounded SQL self-correction prompts.
    """
    lines: list[str] = []
    # Cap inspection to first 6 tables to keep grounding and repair prompts compact.
    for fq in tables[:6]:
        try:
            # Inspect column names on the role-scoped DuckDB view.
            desc = con.execute(f"DESCRIBE {fq}").fetchall()
        except duckdb.Error:
            continue
        # Sample distinct values for bounded categorical columns on this view.
        col_summaries: list[str] = []
        for row in desc:
            col_name = str(row[0])
            # Sample only bounded categorical/code columns matching _DIMENSION_COL_RE
            # (never arbitrary metric/rate columns).
            if not _DIMENSION_COL_RE.search(col_name):
                continue
            order = "DESC" if _TEMPORAL_COL_RE.search(col_name) else "ASC"
            try:
                # Query top `max_distinct` non-NULL values ordered newest-first.
                vals = [
                    r[0]
                    for r in con.execute(
                        # Order temporal codes descending (latest first) and categoricals ascending.
                        f'SELECT DISTINCT "{col_name}" FROM {fq} WHERE "{col_name}" IS NOT NULL ORDER BY 1 {order} LIMIT {max_distinct}'
                    ).fetchall()
                ]
                # Format sampled distinct values as `col: [...]` for prompt repair.
                if vals:
                    col_summaries.append(f"{col_name}: {vals}")
            except duckdb.Error:
                continue
        # Append table summary line when at least one dimension column had values.
        if col_summaries:
            lines.append(f"- {fq} -> " + "; ".join(col_summaries))
    return "\n".join(lines)


def _normalize_generated_sql(
    sql: str,
    allowed_tables: dict[str, str],
    table_columns: dict[str, list[tuple[str, str]]],
) -> str:
    """Apply generic sqlglot AST normalization (zero LLM cost) for common small/quantized-model quirks."""
    short_to_schema = {fq.split(".", maxsplit=1)[1].lower(): fq.split(".", maxsplit=1)[0] for fq in allowed_tables}
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot_errors.SqlglotError:
        return sql

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE) if cte.alias_or_name}
    referenced_fqs: list[str] = []
    real_tables: list[exp.Table] = []
    for tbl in tree.find_all(exp.Table):
        tname = (tbl.name or "").lower()
        if not tname or tname in cte_names:
            continue
        real_tables.append(tbl)
        if tname in short_to_schema:
            correct_schema = short_to_schema[tname]
            if (tbl.db or "").lower() != correct_schema:
                tbl.set("db", exp.to_identifier(correct_schema))
            fq = f"{correct_schema}.{tname}"
            if fq not in referenced_fqs:
                referenced_fqs.append(fq)

    # Inject snapshot_type = 'census' when a top-level SELECT queries a census-partitioned table without filtering it.
    has_snapshot_col = any(
        any(c.lower() == "snapshot_type" for c, _ in table_columns.get(fq, []))
        for fq in referenced_fqs
    )
    if has_snapshot_col and "snapshot_type" not in tree.sql(dialect="duckdb").lower() and isinstance(tree, exp.Select):
        tree = tree.where("snapshot_type = 'census'")

    # Strip dangling single-table aliases (e.g., T1.col when FROM has 1 unaliased table) and snap unambiguous column typos.
    if len(real_tables) == 1:
        only_tbl = real_tables[0]
        valid_aliases = {(only_tbl.name or "").lower()}
        if only_tbl.alias:
            valid_aliases.add(only_tbl.alias.lower())
        for col in tree.find_all(exp.Column):
            if col.table and col.table.lower() not in valid_aliases:
                col.set("table", None)

        fq = f"{only_tbl.db}.{only_tbl.name}".lower() if only_tbl.db and only_tbl.name else ""
        if fq in table_columns:
            valid_cols = [c for c, _ in table_columns[fq]]
            valid_set = {c.lower() for c in valid_cols}
            aliases = {a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias}
            for col in tree.find_all(exp.Column):
                cn = (col.name or "").lower()
                if not cn or cn == "*" or cn in valid_set or cn in aliases:
                    continue
                affix = [c for c in valid_cols if c.lower().endswith(f"_{cn}") or c.lower().startswith(f"{cn}_")]
                if len(affix) == 1:
                    col.set("this", exp.to_identifier(affix[0]))
                else:
                    close = difflib.get_close_matches(cn, valid_cols, n=2, cutoff=0.82)
                    if len(close) == 1:
                        col.set("this", exp.to_identifier(close[0]))

    return tree.sql(dialect="duckdb")


def _validate_sql_columns(
    sql: str,
    allowed_tables: dict[str, str],
    table_columns: dict[str, list[tuple[str, str]]],
) -> str | None:
    """Validate referenced column names against live BI DuckDB schema, returning a structured hint on mismatch."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot_errors.SqlglotError as exc:
        return f"SQL syntax error: {exc}"
    if list(tree.find_all(exp.CTE)):
        return None
    ref_tables = _extract_referenced_certified_tables(sql, allowed_tables)
    if not ref_tables:
        return None
    valid_cols: set[str] = set()
    for fq in ref_tables:
        valid_cols.update(c.lower() for c, _ in table_columns.get(fq, []))
    if not valid_cols:
        return None
    aliases = {a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias}
    bad: list[str] = []
    for col in tree.find_all(exp.Column):
        cn = (col.name or "").lower()
        if not cn or cn == "*" or cn in valid_cols or cn in aliases:
            continue
        close = difflib.get_close_matches(cn, sorted(valid_cols), n=2, cutoff=0.6)
        hint = f" (did you mean {', '.join(close)}?)" if close else ""
        bad.append(f"'{col.name}'{hint}")
    if bad:
        return f"Unknown column(s): {', '.join(sorted(set(bad)))}. Valid columns on {ref_tables}: {sorted(valid_cols)}"
    return None


def _check_result_invariants(
    sql: str,
    rows: list[dict[str, object]],
    allowed_tables: dict[str, str],
    table_columns: dict[str, list[tuple[str, str]]],
) -> str | None:
    """Verify generic grain & disclosure invariants on executed query results (zero hardcoded answers)."""
    if not rows:
        return None
    ref_tables = _extract_referenced_certified_tables(sql, allowed_tables)
    if len(ref_tables) != 1:
        return None
    fq = ref_tables[0]
    schema_cols = {c.lower() for c, _ in table_columns.get(fq, [])}
    out_cols = {k.lower() for k in rows[0]}
    sql_low = sql.lower()

    # 1. Generic suppression/retention disclosure guard on suppressed marts when returning cell-level rows.
    if fq == "main_gold.mart_ipeds_retention":
        missing = [c for c in ("cohort_term_code", "cohort_n_suppressed", "suppression_status") if c not in out_cols]
        if missing:
            return (
                f"Query against {fq} omitted required disclosure column(s): {', '.join(missing)}. "
                "Include cohort_term_code, cohort_n_suppressed, and suppression_status in SELECT and ORDER BY cohort_term_code DESC."
            )
    elif "suppression_status" in schema_cols and "group by" not in sql_low and "suppression_status" not in out_cols:
        return f"Query against suppressed mart {fq} omitted 'suppression_status' in SELECT. Include suppression_status."

    # 2. Generic multi-period duplicate-row grain guard: unaggregated multi-row output hiding a temporal key.
    if len(rows) >= 2 and "group by" not in sql_low:
        temporal_cols = [
            c for c in ("term_code", "cohort_term_code", "reporting_term_code", "admit_term_code", "academic_year", "fiscal_year")
            if c in schema_cols
        ]
        if temporal_cols and not any(tc in sql_low for tc in temporal_cols):
            first_dim = next(
                (k for k, v in rows[0].items() if isinstance(v, str) and not k.lower().endswith("_status")),
                None,
            )
            if first_dim is not None:
                vals = [r.get(first_dim) for r in rows]
                if len(set(vals)) < len(vals):
                    tcol = temporal_cols[0]
                    return (
                        f"Query returned duplicate '{first_dim}' rows across hidden multiple periods because it neither "
                        f"aggregated with GROUP BY nor included/filtered '{tcol}'. Aggregate with GROUP BY (using weighted "
                        f"SUM(numerator)*100.0/NULLIF(SUM(denominator),0) for rates) or include/filter '{tcol}'."
                    )
    return None


def _is_security_guardrail_error(msg: str) -> bool:
    """Return ``True`` when an SQL validation failure stems from a hard security guardrail.

    Args:
        msg: Error message emitted by ``validate_role_scoped_sql``.

    Returns:
        ``True`` if the failure indicates a blocked sensitivity/RBAC/PII violation
        that must abort immediately without LLM repair retries.
    """
    low = msg.lower()
    return any(marker in low for marker in _SECURITY_VIOLATION_MARKERS)


def generate_and_run_text_to_sql(
    question: str,
    role: str = "provost_user",
    model: str = OLLAMA_MODEL,
    execute: bool = True,
) -> dict[str, object]:
    """Draft sensitivity-gated DuckDB SQL with local Ollama, validate, and execute.

    Enforces a multi-layer defense-in-depth pipeline:
      1. ``evaluate_prompt_decider`` (deterministic + Ollama Decider dual veto).
      2. Role-scoped ``L1``/``L2`` dbt metadata context injection (with Gemma
         ``system``/``user`` turn separation).
      3. ``sqlglot`` AST validation (``validate_role_scoped_sql``) banning
         non-SELECT statements, ``L3``/``L4`` tables, and forbidden functions.
      4. Bounded 1-retry SQL self-correction against actual BI dimension bounds if
         execution fails or returns 0 rows (still re-validated via ``sqlglot``).
      5. FERPA ``n < 10`` small-cell suppression via ``_suppress_small_cells``.

    Args:
        question: Natural-language Institutional Research prompt.
        role: Caller RBAC persona (``admin``, ``provost_user``, ``dean_eng_user``,
            or ``ir_analyst_user``).
        model: Requested Ollama model tag.
        execute: When ``True``, executes the validated query against
            ``university_lakehouse_bi.duckdb``; ``False`` skips execution.

    Returns:
        Dictionary containing ``role``, ``model``, ``sql``, ``row_count``,
        suppressed ``preview`` rows (up to 5), and ``decider`` verdict.

    Raises:
        DeciderBlockedError: If preflight, LLM decider, or ``REFUSE:`` sentinel
            blocks the request.
        requests.RequestException: If local Ollama is unreachable.
        ValueError: If generated SQL fails RBAC/AST validation.
        duckdb.Error: If DuckDB SQL execution fails even after 1 repair attempt.
    """
    verdict = evaluate_prompt_decider(question, role, use_ollama=True)
    # Resolve allowed tables and hydrate pruned question-scoped schema/glossary/domain context.
    allowed_tables = get_allowed_tables_for_role(role)
    metadata_ctx = extract_role_scoped_metadata(role=role, question=question)
    # Keep instructions in `system` and the user prompt in `prompt` so Gemma 4
    # chat templates preserve strict system/user role separation.
    system_prompt = (
        "You are an Institutional Research DuckDB SQL assistant.\n"
        "Output ONLY a single valid DuckDB SELECT query (no markdown fences, no commentary).\n"
        "Rules:\n"
        "1. Use ONLY schema-qualified Allowed Certified Tables listed below (e.g., main_semantic.sem_enrollment_kpis, main_gold.mart_ipeds_retention).\n"
        "2. Always filter snapshot_type = 'census' when querying sem_enrollment_kpis or mart_census_control_totals.\n"
        "3. When querying mart_ipeds_retention, ALWAYS include cohort_term_code, cohort_n_suppressed, and suppression_status, and ORDER BY cohort_term_code DESC.\n"
        "4. Never invent columns not present in the schema; use GROUP BY and weighted formulas when ranking or comparing categories, and include ORDER BY.\n"
        "5. If the question requests individual student records, PII, RHI, PHI, Title IV aid details, or cannot be answered from Allowed Certified Tables, output ONLY 'REFUSE: <brief reason>'.\n\n"
        f"{metadata_ctx}"
    )
    # Load live DuckDB column catalog once for deterministic AST normalization & column checks.
    table_columns: dict[str, list[tuple[str, str]]] = {}
    target_db = BI_DUCKDB_PATH if BI_DUCKDB_PATH.exists() else FALLBACK_DUCKDB_PATH
    if target_db.exists():
        meta_con = duckdb.connect(str(target_db), read_only=True)
        try:
            table_columns = _load_schema_columns(meta_con, allowed_tables)
        finally:
            meta_con.close()

    # Run bounded K <= 3 generation, normalization, validation, execution, and repair loop.
    active_model = model
    max_attempts = 3 if execute else 1
    user_prompt = f"Question: {question}"
    raw_sql = ""
    raw_rows: list[dict[str, object]] = []
    repaired = False
    last_diag = ""
    thinking_txt = ""
    con: duckdb.DuckDBPyConnection | None = _open_role_scoped_connection(role, BI_DUCKDB_PATH) if execute else None
    try:
        for attempt in range(1, max_attempts + 1):
            t_sql = time.monotonic()
            # Generate candidate or repaired DuckDB SELECT query via Ollama at temperature 0.0.
            try:
                resp, active_model = _ollama_generate_post(
                    OLLAMA_URL,
                    {
                        "model": active_model,
                        "system": system_prompt,
                        "prompt": user_prompt,
                        "stream": False,
                        # Set explicit 8K context and bounded output tokens for quantized local models.
                        "options": {"temperature": 0.0, "num_ctx": 8192, "num_predict": 512},
                    },
                    timeout=120,
                )
                resp.raise_for_status()
            except requests.RequestException as exc:
                _emit_eduai_trace(
                    "sql_generate_error",
                    level=logging.ERROR,
                    role=role,
                    model=active_model,
                    attempt=attempt,
                    elapsed_ms=round((time.monotonic() - t_sql) * 1000.0, 1),
                    error=str(exc),
                )
                # Surface actionable Ollama startup/pull instructions when endpoint fails.
                raise requests.RequestException(
                    f"Local Ollama unavailable or model '{active_model}' not pulled at {OLLAMA_URL}. "
                    f"Start Ollama and run 'ollama pull {active_model}'. ({exc})"
                ) from exc

            resp_json = resp.json()
            cand_sql = str(resp_json.get("response", "")).strip()
            if attempt == 1 and _trace_thinking_enabled():
                thinking_txt = str(resp_json.get("thinking") or "").strip()
            # Strip optional markdown ```sql fences if the model wrapped its response.
            cand_sql = re.sub(r"^```(?:sql)?\s*|\s*```$", "", cand_sql, flags=re.IGNORECASE).strip()
            if cand_sql.upper().startswith("REFUSE:"):
                # Propagate model-initiated compliance refusals as structured `DeciderBlockedError`.
                reason = cand_sql.split(":", 1)[1].strip() or "Request outside certified aggregate perimeter."
                _emit_eduai_trace(
                    "sql_refuse_sentinel",
                    level=logging.WARNING,
                    role=role,
                    model=active_model,
                    reason=reason,
                )
                raise DeciderBlockedError(
                    f"Request blocked by EduAI SQL sentinel ({reason}).",
                    verdict={**verdict, "allowed": False, "source": "sql_refuse_sentinel"},
                    safe_reformulation=_DEFAULT_SAFE_REFORMULATION,
                )

            # Deterministically normalize schema prefixes, census filter, aliases, and single typos.
            cand_sql = _normalize_generated_sql(cand_sql, allowed_tables, table_columns)
            # Enforce strict read-only AST & RBAC allowlist; fail closed immediately on security errors.
            try:
                validate_role_scoped_sql(cand_sql, role=role)
            except ValueError as val_err:
                if _is_security_guardrail_error(str(val_err)) or attempt >= max_attempts:
                    raise
                last_diag = f"SQL validation error: {val_err}"
                _emit_eduai_trace("sql_repair_retry", level=logging.WARNING, role=role, attempt=attempt, reason=last_diag)
                user_prompt = (
                    "Revise the previous DuckDB SQL query that failed validation. "
                    "Output ONLY the corrected DuckDB SELECT query or 'REFUSE: <reason>'.\n\n"
                    f"Question: {question}\nPrevious SQL: {cand_sql}\nDiagnostic: {last_diag}"
                )
                continue

            if not execute:
                raw_sql = cand_sql
                _emit_eduai_trace(
                    "sql_generated",
                    role=role,
                    model=active_model,
                    sql_len=len(raw_sql),
                    elapsed_ms=round((time.monotonic() - t_sql) * 1000.0, 1),
                    thinking_summary=thinking_txt or None,
                )
                break

            # Pre-validate referenced columns against live DuckDB metadata before execution.
            col_err = _validate_sql_columns(cand_sql, allowed_tables, table_columns)
            if col_err:
                if attempt >= max_attempts:
                    last_diag = f"DuckDB execution error: {col_err}"
                    break
                last_diag = col_err
                _emit_eduai_trace("sql_repair_retry", level=logging.WARNING, role=role, attempt=attempt, reason=last_diag)
                user_prompt = (
                    "Revise the previous DuckDB SQL query to use valid column names from the schema. "
                    "Output ONLY the corrected DuckDB SELECT query or 'REFUSE: <reason>'.\n\n"
                    f"Question: {question}\nPrevious SQL: {cand_sql}\nDiagnostic: {last_diag}"
                )
                continue

            # Execute validated SQL on role-scoped DuckDB connection and capture up to 25 rows.
            assert con is not None
            try:
                rel = con.execute(cand_sql)
                cols = [d[0] for d in rel.description]
                rows_fetched = [dict(zip(cols, r, strict=True)) for r in rel.fetchmany(25)]
            except duckdb.Error as db_err:
                last_diag = f"DuckDB execution error: {db_err}"
                if attempt >= max_attempts:
                    break
                ref_tables = _extract_referenced_certified_tables(cand_sql, allowed_tables)
                domain_bounds = _collect_domain_bounds_for_tables(con, ref_tables) if ref_tables else ""
                bounds_txt = f"\nActual Available Dimension Values:\n{domain_bounds}" if domain_bounds else ""
                _emit_eduai_trace("sql_repair_retry", level=logging.WARNING, role=role, attempt=attempt, reason=last_diag)
                user_prompt = (
                    "Revise the previous DuckDB SQL query that failed execution. "
                    "Output ONLY the corrected DuckDB SELECT query or 'REFUSE: <reason>'.\n\n"
                    f"Question: {question}\nPrevious SQL: {cand_sql}\nDiagnostic: {last_diag}{bounds_txt}"
                )
                continue

            raw_sql = cand_sql
            raw_rows = rows_fetched
            if attempt == 1:
                _emit_eduai_trace(
                    "sql_generated",
                    role=role,
                    model=active_model,
                    sql_len=len(raw_sql),
                    elapsed_ms=round((time.monotonic() - t_sql) * 1000.0, 1),
                    thinking_summary=thinking_txt or None,
                )

            # Retry once with live dimension values when valid SQL yields zero rows.
            if not raw_rows and attempt < max_attempts:
                ref_tables = _extract_referenced_certified_tables(cand_sql, allowed_tables)
                domain_bounds = _collect_domain_bounds_for_tables(con, ref_tables) if ref_tables else ""
                if domain_bounds:
                    last_diag = "The query is valid SQL but returned 0 rows."
                    _emit_eduai_trace("sql_repair_retry", level=logging.WARNING, role=role, attempt=attempt, reason=last_diag)
                    user_prompt = (
                        "Revise the previous DuckDB SQL query that returned 0 rows. "
                        "Output ONLY the corrected DuckDB SELECT query or 'REFUSE: <reason>'.\n\n"
                        f"Question: {question}\nPrevious SQL: {cand_sql}\nDiagnostic: {last_diag}\n"
                        f"Actual Available Dimension Values:\n{domain_bounds}"
                    )
                    continue

            # Verify generic grain and suppression-disclosure invariants before accepting output.
            inv_err = _check_result_invariants(cand_sql, raw_rows, allowed_tables, table_columns)
            if inv_err and attempt < max_attempts:
                last_diag = inv_err
                _emit_eduai_trace("sql_repair_retry", level=logging.WARNING, role=role, attempt=attempt, reason=last_diag)
                user_prompt = (
                    "Revise the previous DuckDB SQL query to fix the analytical grain or disclosure diagnostic. "
                    "Output ONLY the corrected DuckDB SELECT query or 'REFUSE: <reason>'.\n\n"
                    f"Question: {question}\nPrevious SQL: {cand_sql}\nDiagnostic: {last_diag}"
                )
                continue

            repaired = attempt > 1
            last_diag = ""
            break

        if execute:
            # Re-raise unresolved DuckDB execution errors so API callers/UI surface failure.
            if last_diag.startswith("DuckDB execution error:"):
                _emit_eduai_trace("duckdb_exec_failed", level=logging.WARNING, role=role, error=last_diag)
                raise duckdb.Error(last_diag)
            # Apply FERPA n < 10 small-cell suppression and clean Decimal preview formatting.
            suppressed = _suppress_small_cells(raw_rows, sql=raw_sql, role=role)
            result_rows = [{k: _clean_preview_value(v) for k, v in row.items()} for row in suppressed]
            _emit_eduai_trace(
                "query_completed",
                role=role,
                model=active_model,
                repaired=repaired,
                row_count=len(result_rows),
            )
        else:
            result_rows = []
    finally:
        if con is not None:
            con.close()

    # Return summary dictionary capped to 5 preview rows alongside audit metadata.
    return {
        "role": role,
        "model": active_model,
        # Return validated SQL, suppressed row count, 5-row UI preview, and decider verdict.
        "sql": raw_sql,
        "row_count": len(result_rows),
        "preview": result_rows[:5],
        "decider": verdict,
    }


def classify_helpdesk_ticket(
    subject: str,
    description: str,
    model: str = OLLAMA_MODEL,
) -> dict[str, object]:
    r"""Use local Ollama to classify an incoming Frappe Helpdesk ticket into type, SLA, and steward.

    Args:
        subject: Helpdesk ticket subject line.
        description: Full ticket body describing the data/ITSM request.
        model: Requested Ollama model tag.

    Returns:
        JSON-parsed classification dict with ``ticket_type``, ``sla_tier``,
        ``steward_queue``, ``sensitivity_level``, ``ferpa_tier``, and
        ``kb_deflection``.
    """
    system_prompt = (
        "Classify higher-ed IR service desk requests and output ONLY valid JSON with keys:\n"
        "- ticket_type: Ad-Hoc Data Request | Dashboard Access or Bug | External Institutional Survey | "
        "Campus Human-Subjects Survey | Strategic Project Proposal\n"
        "- sla_tier: P1_Critical | P2_Urgent | P3_Standard | P4_Strategic\n"
        "- steward_queue: ir-core-analytics | ir-steward-registrar | ir-steward-finaid | ir-steward-curriculum\n"
        "- sensitivity_level: L4_Restricted | L3_Confidential | L2_Internal | L1_Public\n"
        "- ferpa_tier: T4_FERPA_Record | T3_Directory_Info | T2_Deidentified_Suppressed | T1_Non_FERPA\n"
        "- kb_deflection: string"
    )
    # Invoke local Ollama in strict JSON format mode at temperature 0.0.
    resp, _ = _ollama_generate_post(
        # Target primary Ollama endpoint with JSON output schema enforcement.
        OLLAMA_URL,
        {
            "model": model,
            "system": system_prompt,
            "prompt": f"Subject: {subject}\nDescription: {description}",
            # Disable streaming and enforce JSON object response.
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.0},
        },
        # Cap ticket classification HTTP timeout at 60s and parse JSON dict.
        timeout=60,
    )
    resp.raise_for_status()
    return dict(json.loads(str(resp.json().get("response", "{}"))))


if __name__ == "__main__":
    out = generate_and_run_text_to_sql(
        "What is the Fall 2025 (term_code 20253) census headcount and SCH by student_campus_code?",
        role="provost_user",
    )
    print(json.dumps(out, indent=2, default=str))
