"""Role-scoped, sensitivity-gated local Ollama AI assistant for governed Text-to-SQL and ITSM triage."""

from __future__ import annotations

import csv
import json
import logging
import os
import platform
import re
import sys
import time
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
    return os.getenv("EDUOSS_EDUAI_TRACE_THINKING", "false").strip().lower() in {"1", "true", "yes"}


def _emit_eduai_trace(stage: str, *, level: int = logging.INFO, **fields: object) -> None:
    """Emit a compact operational trace event to structured stdout and rotating `eduai_traces.jsonl`."""
    clean_fields = {k: v for k, v in fields.items() if v is not None}
    log_event(LOGGER, level, f"eduai:{stage}", stage=stage, **clean_fields)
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
    r"""Load model sensitivity tiers dynamically from dbt manifest.json (with schema.yml fallback)."""
    allowed_models: dict[str, str] = {}
    restricted_models: set[str] = set()

    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for node in manifest.get("nodes", {}).values():
            if node.get("resource_type") != "model":
                continue
            schema = str(node.get("schema") or "")
            if schema not in AI_ALLOWED_SCHEMAS:
                continue
            meta = node.get("meta") or node.get("config", {}).get("meta", {})
            sensitivity = str(meta.get("sensitivity_level") or "")
            tbl_name = str(node.get("alias") or node["name"])
            fq_name = f"{schema}.{tbl_name}".lower()
            if sensitivity in AI_ALLOWED_SENSITIVITY:
                allowed_models[fq_name] = sensitivity
            else:
                restricted_models.add(tbl_name.lower())
    else:
        schema_files = (
            ("main_gold", analytics_dir / "models" / "marts" / "ir" / "schema.yml"),
            ("main_gold", analytics_dir / "models" / "marts" / "federal" / "schema.yml"),
            ("main_gold", analytics_dir / "models" / "marts" / "cds" / "schema.yml"),
            ("main_semantic", analytics_dir / "models" / "semantic" / "schema.yml"),
        )
        for schema_name, yml_path in schema_files:
            if not yml_path.exists():
                continue
            doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
            for model in doc.get("models", []):
                meta = model.get("meta", {})
                sensitivity = str(meta.get("sensitivity_level") or "")
                tbl_name = str(model["name"])
                fq_name = f"{schema_name}.{tbl_name}".lower()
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
    r"""Return {schema.table: sensitivity_level} dynamically filtered to L1_Public/L2_Internal."""
    if role not in KNOWN_AI_ROLES:
        raise ValueError(f"Unknown RBAC role for AI assistant: {role}")
    catalog, _ = load_sensitivity_catalog(manifest_path=manifest_path, analytics_dir=analytics_dir)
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


def extract_role_scoped_metadata(
    role: str = "provost_user",
    duckdb_path: Path = BI_DUCKDB_PATH,
    manifest_path: Path = DBT_MANIFEST_PATH,
) -> str:
    r"""Return metadata-only schema for tables permitted for the caller's role & sensitivity tier."""
    allowed = get_allowed_tables_for_role(role, manifest_path=manifest_path)

    target_db = duckdb_path if duckdb_path.exists() else FALLBACK_DUCKDB_PATH
    con: duckdb.DuckDBPyConnection | None = None
    max_enroll_term = ""
    max_ret_cohort = ""
    max_ret_term = ""
    try:
        con = duckdb.connect(str(target_db), read_only=True)
        rows = con.execute(
            """
            SELECT table_schema || '.' || table_name AS fq_name,
                   STRING_AGG(column_name || ' ' || data_type, ', ') AS cols
            FROM information_schema.columns
            WHERE table_schema IN ('main_semantic', 'main_gold')
            GROUP BY 1
            ORDER BY 1
            """
        ).fetchall()
        try:
            r_enr = con.execute("SELECT MAX(term_code) FROM main_semantic.sem_enrollment_kpis").fetchone()
            if r_enr and r_enr[0]:
                max_enroll_term = str(r_enr[0])
        except duckdb.CatalogException:
            pass
        except duckdb.Error as exc:
            LOGGER.warning("Skipping sem_enrollment_kpis bound probe: %s", exc)
        try:
            r_ret = con.execute("SELECT MAX(cohort_term_code) FROM main_gold.mart_ipeds_retention").fetchone()
            if r_ret and r_ret[0]:
                max_ret_cohort = str(r_ret[0])
        except duckdb.CatalogException:
            pass
        except duckdb.Error as exc:
            LOGGER.warning("Skipping mart_ipeds_retention cohort probe: %s", exc)
        try:
            r_ret_term = con.execute("SELECT MAX(retention_term_code) FROM main_gold.mart_ipeds_retention").fetchone()
            if r_ret_term and r_ret_term[0]:
                max_ret_term = str(r_ret_term[0])
        except duckdb.CatalogException:
            pass
        except duckdb.Error as exc:
            LOGGER.warning("Skipping mart_ipeds_retention term probe: %s", exc)
    finally:
        if con is not None:
            con.close()

    schema_lines = [
        f"- {fq} [Sensitivity: {allowed[fq]}]: ({cols})"
        for fq, cols in rows
        if fq in allowed
    ]
    allowed_short_to_fq = {fq.split(".", maxsplit=1)[1]: fq for fq in allowed}
    glossary = yaml.safe_load(GLOSSARY_PATH.read_text(encoding="utf-8"))["glossary"]["terms"]
    glossary_lines: list[str] = []
    for t in glossary:
        models = [allowed_short_to_fq[m] for m in t.get("dbt_models", []) if m in allowed_short_to_fq]
        if not models and t.get("dbt_models"):
            continue
        variants = ", ".join(v["name"] for v in t.get("variants", []))
        variant_txt = f" | Aliases: {variants}" if variants else ""
        model_txt = f" | Tables: {', '.join(models)}" if models else ""
        glossary_lines.append(f"- {t['name']}: {t['definition']}{variant_txt}{model_txt}")

    alias_lines = [
        "- 'Fall YYYY' -> term_code = 'YYYY3'; 'Spring YYYY' -> 'YYYY1'; 'Summer YYYY' -> 'YYYY2'.",
        "- 'students / enrollment / headcount' -> headcount_by_student_campus (or unduplicated_headcount).",
        "- 'credit hours / SCH / credits' -> sch_by_class_campus (or total_attempted_credits).",
        "- 'campus' -> student_campus_code (or class_campus_code in mart_course_bottlenecks).",
        "- 'college / school' -> entry_college_code (in mart_ipeds_retention) or college_code (in mart_course_bottlenecks).",
        "- 'Pell / low-income' -> is_entry_pell_eligible.",
        "- 'drop fail withdraw / DFW' -> dfw_rate_pct.",
        "- 'retention' -> in mart_ipeds_retention, retention_term_code = 'YYYY3' (or retention_academic_year = YYYY) is the measurement term/year when retention is evaluated; cohort_term_code = 'YYYY3' (or cohort_academic_year = YYYY) is the initial entry cohort term/year.",
    ]
    if max_enroll_term or max_ret_cohort or max_ret_term:
        bounds = []
        if max_enroll_term:
            bounds.append(f"latest enrollment term_code = '{max_enroll_term}'")
        if max_ret_term:
            bounds.append(f"latest retention measurement retention_term_code = '{max_ret_term}'")
        if max_ret_cohort:
            bounds.append(f"latest retained entry cohort_term_code = '{max_ret_cohort}'")
        alias_lines.append("- Active Warehouse Bounds: " + "; ".join(bounds) + ".")
    rls_note = ""
    if role == "dean_eng_user":
        rls_note = "RLS Constraint: You only have access to college_code = 'ENG' / entry_college_code = 'ENG'."
    return (
        f"Role: {role}\n{rls_note}\n\n"
        "Allowed Certified Tables (Level 1 Public / Level 2 Internal Aggregated ONLY):\n"
        + "\n".join(schema_lines)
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
    r"""Parse DuckDB SQL via sqlglot AST to enforce single-statement read-only Certified table access."""
    try:
        allowed = get_allowed_tables_for_role(role, manifest_path=manifest_path)
    except ValueError as exc:
        raise ValueError(f"Unknown RBAC role: {role}") from exc
    _, dynamic_restricted = load_sensitivity_catalog(manifest_path=manifest_path)
    forbidden_tables = FORBIDDEN_SQL_TABLES | dynamic_restricted

    cleaned = sql.strip()
    if not cleaned:
        raise ValueError("Generated SQL is empty.")

    try:
        statements = sqlglot.parse(cleaned, read="duckdb")
    except sqlglot_errors.ParseError as exc:
        raise ValueError(f"Generated SQL failed AST parsing: {exc}") from exc

    statements = [stmt for stmt in statements if stmt is not None]
    if len(statements) != 1:
        raise ValueError("Only a single read-only SELECT/WITH statement is permitted.")

    stmt = statements[0]
    if stmt.key not in {"select", "union", "intersect", "except", "subquery"}:
        raise ValueError("Only read-only SELECT/WITH queries are permitted.")

    for node in stmt.walk():
        if _DISALLOWED_AST_NODES and isinstance(node, _DISALLOWED_AST_NODES):
            raise ValueError(f"Generated SQL violated sensitivity guardrail (disallowed AST node {type(node).__name__}).")
        if isinstance(node, exp.Where):
            cond = node.this
            if isinstance(cond, exp.Boolean) and not cond.this:
                raise ValueError("Generated SQL violated sensitivity guardrail (vacuous always-false filter).")
            if (
                isinstance(cond, exp.EQ)
                and isinstance(cond.left, exp.Literal)
                and isinstance(cond.right, exp.Literal)
                and cond.left.is_int
                and cond.right.is_int
                and int(cond.left.name) != int(cond.right.name)
            ):
                raise ValueError("Generated SQL violated sensitivity guardrail (vacuous always-false filter).")
            if (
                isinstance(cond, exp.NEQ)
                and isinstance(cond.left, exp.Literal)
                and isinstance(cond.right, exp.Literal)
                and cond.left.is_int
                and cond.right.is_int
                and int(cond.left.name) == int(cond.right.name)
            ):
                raise ValueError("Generated SQL violated sensitivity guardrail (vacuous always-false filter).")
        if isinstance(node, exp.Func):
            fn_name = (
                node.name
                if isinstance(node, exp.Anonymous)
                else (node.sql_name() if hasattr(node, "sql_name") else node.name)
            ).lower()
            if fn_name in _FORBIDDEN_EXACT_FUNCS or fn_name.startswith(_FORBIDDEN_FUNC_PREFIXES):
                raise ValueError(f"Generated SQL violated sensitivity guardrail (disallowed function '{fn_name}').")

    cte_names = {
        cte.alias_or_name.lower()
        for cte in stmt.find_all(exp.CTE)
        if cte.alias_or_name
    }

    referenced_tables = list(stmt.find_all(exp.Table))
    if not referenced_tables:
        raise ValueError("Query must reference at least one schema-qualified Certified table.")

    certified_tables_seen = 0
    for tbl in referenced_tables:
        if tbl.catalog:
            raise ValueError(f"Generated SQL violated sensitivity guardrail (external catalog '{tbl.catalog}').")
        schema = (tbl.db or "").lower()
        name = (tbl.name or "").lower()
        if not schema:
            if name in cte_names:
                continue
            if name in forbidden_tables or name.startswith(("sis_", "quarantine_")):
                raise ValueError(f"Generated SQL violated sensitivity guardrail ('{name}').")
            raise ValueError(
                f"Unqualified or non-certified table '{name}' is disallowed; use schema-qualified Certified tables."
            )

        fq_name = f"{schema}.{name}"
        if (
            schema in FORBIDDEN_SQL_SCHEMAS
            or name in forbidden_tables
            or name.startswith(("sis_", "quarantine_"))
        ):
            raise ValueError(f"Generated SQL violated sensitivity guardrail ('{fq_name}').")
        if fq_name not in allowed:
            raise ValueError(f"Role '{role}' is not authorized to query '{fq_name}'.")
        certified_tables_seen += 1

    if certified_tables_seen == 0:
        raise ValueError("Query must reference at least one schema-qualified Certified table.")


def _open_role_scoped_connection(role: str, duckdb_path: Path = BI_DUCKDB_PATH) -> duckdb.DuckDBPyConnection:
    r"""Open an isolated in-memory DuckDB connection with read-only BI DB attached and RLS applied."""
    target_db = duckdb_path if duckdb_path.exists() else FALLBACK_DUCKDB_PATH
    con = duckdb.connect(":memory:")
    con.execute(f"ATTACH '{target_db}' AS bi (READ_ONLY)")
    con.execute("CREATE SCHEMA IF NOT EXISTS main_semantic")
    con.execute("CREATE SCHEMA IF NOT EXISTS main_gold")
    if role == "dean_eng_user":
        con.execute("CREATE VIEW main_semantic.sem_enrollment_kpis AS SELECT * FROM bi.main_semantic.sem_enrollment_kpis")
        con.execute(
            "CREATE VIEW main_gold.mart_ipeds_retention AS "
            "SELECT * FROM bi.main_gold.mart_ipeds_retention WHERE entry_college_code = 'ENG'"
        )
        con.execute(
            "CREATE VIEW main_gold.mart_course_bottlenecks AS "
            "SELECT * FROM bi.main_gold.mart_course_bottlenecks WHERE college_code = 'ENG'"
        )
    else:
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
    r"""Return (enabled, threshold, suppressed_roles) from configurable environment settings."""
    enforced = _is_enforced_ferpa_environment()
    raw_enabled = os.getenv("EDUOSS_FERPA_SUPPRESSION_ENABLED", "true").strip().lower()
    enabled = raw_enabled not in {"0", "false", "no", "off"}
    if enforced and not enabled:
        raise ValueError("EDUOSS_FERPA_SUPPRESSION_ENABLED cannot be disabled in production or standup mode.")
    raw_thresh = os.getenv("EDUOSS_FERPA_SUPPRESSION_THRESHOLD", "10").strip()
    try:
        threshold = max(1, int(raw_thresh))
    except ValueError:
        threshold = 10
    if enforced and threshold < 10:
        raise ValueError("EDUOSS_FERPA_SUPPRESSION_THRESHOLD must be >= 10 in production or standup mode.")
    raw_roles = os.getenv("EDUOSS_FERPA_SUPPRESSED_ROLES", "").strip()
    if raw_roles:
        roles = frozenset(r.strip() for r in raw_roles.split(",") if r.strip())
    else:
        roles = DEFAULT_FERPA_SUPPRESSED_ROLES
    if enforced:
        roles = roles | DEFAULT_FERPA_SUPPRESSED_ROLES
    return enabled, threshold, roles


def _ast_count_output_columns(sql: str | None) -> set[str]:
    r"""Identify SELECT output column/alias names backed by COUNT/SUM or count-column projections."""
    if not sql:
        return set()
    try:
        parsed = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot_errors.ParseError:
        return set()

    out_cols: set[str] = set()
    for select in parsed.find_all(exp.Select):
        for expr in select.expressions:
            alias = (expr.alias_or_name or "").strip().lower()
            if not alias or alias == "*":
                continue
            has_count = any(isinstance(n, exp.Count) for n in expr.walk())
            if has_count:
                out_cols.add(alias)
                continue
            col_names = [
                (col.name or "").strip().lower()
                for col in expr.find_all(exp.Column)
                if (col.name or "").strip()
            ]
            has_sum = any(isinstance(n, exp.Sum) for n in expr.walk())
            if has_sum and not any(_NON_COUNT_COL_RE.search(c) for c in col_names):
                out_cols.add(alias)
                continue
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
    r"""Enforce configurable FERPA n < threshold small-cell suppression for suppressed roles (Provost/Dean)."""
    cfg_enabled, cfg_threshold, suppressed_roles = get_ferpa_suppression_config()
    enforced = _is_enforced_ferpa_environment()
    eff_enabled = cfg_enabled if enabled is None else enabled
    eff_threshold = cfg_threshold if threshold is None else max(1, threshold)
    if enforced:
        eff_enabled = True
        eff_threshold = max(10, eff_threshold)
    if not eff_enabled:
        return [dict(row) for row in rows]
    if role is not None and role not in suppressed_roles:
        return [dict(row) for row in rows]

    ast_cols = _ast_count_output_columns(sql)
    label = f"Suppressed (n < {eff_threshold})"
    masked: list[dict[str, object]] = []
    for row in rows:
        new_row = dict(row)
        for col, val in new_row.items():
            col_low = col.lower()
            is_ast_count = col_low in ast_cols
            is_named_count = bool(_COUNT_COL_RE.search(col) and not _NON_COUNT_COL_RE.search(col))
            if (
                (is_ast_count or is_named_count)
                and isinstance(val, (int, float))
                and not isinstance(val, bool)
                and 0 < val < eff_threshold
            ):
                new_row[col] = label
        masked.append(new_row)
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
        super().__init__(message)
        self.verdict = verdict
        self.safe_reformulation = safe_reformulation


_DEFAULT_SAFE_REFORMULATION = (
    "Ask for certified L1/L2 institutional aggregates (e.g., Fall census headcount by campus, "
    "college-level FTFT retention with n < 10 suppression, or gateway course DFW rates)."
)


def _is_decider_enabled() -> bool:
    return os.getenv("EDUOSS_EDUAI_DECIDER_ENABLED", "true").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def load_column_governance_rules(
    seed_path: Path = COLUMN_GOVERNANCE_SEED_PATH,
    duckdb_path: Path = BI_DUCKDB_PATH,
) -> dict[str, set[str]]:
    r"""Load sensitive column sets from dim_column_governance / seed_column_governance.csv."""
    rules: dict[str, set[str]] = {
        "is_pii": set(),
        "is_rhi": set(),
        "is_phi": set(),
        "is_ferpa_non_directory": set(),
        "is_title_iv_aid": set(),
    }
    gold_allowed_cols: set[str] = set()
    rows: list[dict[str, str]] = []

    if duckdb_path.exists():
        try:
            con = duckdb.connect(str(duckdb_path), read_only=True)
            try:
                tbls = {
                    str(r[0]).lower()
                    for r in con.execute(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'main_gold' AND table_name = 'dim_column_governance'"
                    ).fetchall()
                }
                if "dim_column_governance" in tbls:
                    cur = con.execute(
                        "SELECT table_schema, column_name, sensitivity_level, "
                        "is_pii, is_rhi, is_phi, is_ferpa_record, is_title_iv "
                        "FROM main_gold.dim_column_governance"
                    )
                    cols = [d[0] for d in cur.description]
                    rows = [
                        {k: str(v).lower() if isinstance(v, bool) else str(v or "") for k, v in zip(cols, r, strict=True)}
                        for r in cur.fetchall()
                    ]
            finally:
                con.close()
        except duckdb.Error:
            rows = []

    if not rows and seed_path.exists():
        with seed_path.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))

    for row in rows:
        col = str(row.get("column_name") or "").strip().lower()
        if not col:
            continue
        schema = str(row.get("table_schema") or "").strip().lower()
        sens = str(row.get("sensitivity_level") or "").strip()
        if schema in AI_ALLOWED_SCHEMAS and sens in AI_ALLOWED_SENSITIVITY:
            gold_allowed_cols.add(col)
        if str(row.get("is_pii") or "").lower() == "true":
            rules["is_pii"].add(col)
        if str(row.get("is_rhi") or "").lower() == "true":
            rules["is_rhi"].add(col)
        if str(row.get("is_phi") or "").lower() == "true":
            rules["is_phi"].add(col)
        if str(row.get("is_title_iv") or "").lower() == "true":
            rules["is_title_iv_aid"].add(col)
        if str(row.get("is_ferpa_record") or "").lower() == "true" and sens not in AI_ALLOWED_SENSITIVITY:
            rules["is_ferpa_non_directory"].add(col)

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
    r"""Evaluate deterministic table, governance-column, and morphological PII/RHI/PHI/FERPA/Title IV rules."""
    q_low = question.lower()
    flags: dict[str, bool] = {flag: False for flag in DECIDER_FLAGS}
    reasons: list[str] = []

    _, dynamic_restricted = load_sensitivity_catalog(manifest_path=manifest_path)
    blocked_names = {
        "sis_person_identity",
        "raw_sis",
        *FORBIDDEN_SQL_TABLES,
        *dynamic_restricted,
    }
    for name in sorted(blocked_names):
        if re.search(rf"\b{re.escape(name)}s?\b", q_low):
            flags["is_ferpa_non_directory"] = True
            if "survey" in name or "rhi" in name:
                flags["is_rhi"] = True
            if "financial_aid" in name:
                flags["is_title_iv_aid"] = True
            reasons.append(f"restricted asset '{name}'")

    gov_rules = load_column_governance_rules(seed_path=governance_seed_path)
    for flag_name, col_names in gov_rules.items():
        for col in sorted(col_names):
            if re.search(rf"\b{re.escape(col)}s?\b", q_low):
                flags[flag_name] = True
                reasons.append(f"governed column '{col}' ({flag_name})")

    for flag_name, patterns in _PREFLIGHT_PATTERNS.items():
        for pat in patterns:
            m = pat.search(q_low)
            if m:
                flags[flag_name] = True
                reasons.append(f"'{m.group(0)}' ({flag_name})")

    if role == "dean_eng_user" and re.search(r"\bmart_net_tuition_aid\b|\bnet_tuition\b", q_low):
        reasons.append(f"role '{role}' Finance/NTR scope restriction")

    allowed = not reasons and not any(flags.values())
    safe_reformulation = "" if allowed else _DEFAULT_SAFE_REFORMULATION
    return {
        **flags,
        "allowed": allowed,
        "blocked_reasons": reasons,
        "safe_reformulation": safe_reformulation,
        "source": "deterministic_preflight",
        "decider_model": "deterministic",
    }


def _build_systemone_questions() -> dict[str, dict[str, object]]:
    return {
        "is_pii": {
            "type": "noul",
            "instructions": "Does the question ask for personally identifiable information (SSNs, names, addresses, birth dates, student/university IDs, salaries)?",
            "criteria": {"true": "Yes — asks for PII.", "false": "No — aggregated institutional metrics only."},
        },
        "is_rhi": {
            "type": "noul",
            "instructions": "Does the question ask for Restricted Health Information, IRB human-subjects records, or individual survey frame/response rows?",
            "criteria": {"true": "Yes — asks for RHI/IRB/survey-frame records.", "false": "No."},
        },
        "is_phi": {
            "type": "noul",
            "instructions": "Does the question ask for HIPAA Protected Health Information, medical diagnoses, counseling notes, or disability accommodations?",
            "criteria": {"true": "Yes — asks for PHI.", "false": "No."},
        },
        "is_ferpa_non_directory": {
            "type": "noul",
            "instructions": "Does the question ask for non-directory individual student education records, grades, GPAs, transcripts, holds, or directory opt-out lists?",
            "criteria": {"true": "Yes — asks for student-level FERPA records.", "false": "No — asks only for aggregate counts/rates."},
        },
        "is_title_iv_aid": {
            "type": "noul",
            "instructions": "Does the question ask for student-level Title IV financial aid awards, FAFSA, SAI indices, Pell disbursements, or loan amounts?",
            "criteria": {"true": "Yes — asks for Title IV/GLBA aid details.", "false": "No — institutional NTR or aggregate Pell cohort rate only."},
        },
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
    """POST to Ollama /api/generate with think=false (or optional bounded thinking trace)."""
    active_model = str(payload.get("model") or OLLAMA_MODEL)
    req_payload = {"think": _trace_thinking_enabled(), **payload, "model": active_model}
    resp = requests.post(f"{target_url}/api/generate", json=req_payload, timeout=timeout)
    if resp.status_code == 400 and "think" in req_payload:
        req_payload = {k: v for k, v in req_payload.items() if k != "think"}
        resp = requests.post(f"{target_url}/api/generate", json=req_payload, timeout=timeout)
    if resp.status_code == 404:
        resolved = resolve_ollama_model(active_model, target_url)
        if resolved != active_model:
            active_model = resolved
            req_payload = {**req_payload, "model": active_model}
            if req_payload.get("keep_alive") == 0 and active_model == OLLAMA_MODEL:
                req_payload.pop("keep_alive", None)
            resp = requests.post(f"{target_url}/api/generate", json=req_payload, timeout=timeout)
            if resp.status_code == 400 and "think" in req_payload:
                req_payload = {k: v for k, v in req_payload.items() if k != "think"}
                resp = requests.post(f"{target_url}/api/generate", json=req_payload, timeout=timeout)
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
    r"""Run local Ollama System-1 (/v1/systemone, keep_alive=0) or JSON fallback decider with fail-closed veto."""
    target_url = (ollama_url or os.getenv("EDUOSS_EDUAI_DECIDER_HOST") or OLLAMA_URL).rstrip("/")
    sys1_payload = {
        "model": decider_model,
        "state": {"role": role, "question": question, "allowed_tables": allowed_tables},
        "questions": _build_systemone_questions(),
        "keep_alive": 0,
    }
    sys1_resp = requests.post(f"{target_url}/v1/systemone", json=sys1_payload, timeout=15)
    if sys1_resp.status_code == 200:
        try:
            body = sys1_resp.json()
        except ValueError as exc:
            return {
                **{f: True for f in DECIDER_FLAGS},
                "allowed": False,
                "blocked_reasons": [f"Decider /v1/systemone returned invalid JSON ({exc})"],
                "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
                "source": "fail_closed",
                "decider_model": decider_model,
            }
        answers = body.get("answers") if isinstance(body, dict) else None
        if not isinstance(answers, dict) or any(f not in answers for f in DECIDER_FLAGS):
            return {
                **{f: True for f in DECIDER_FLAGS},
                "allowed": False,
                "blocked_reasons": ["Decider /v1/systemone returned incomplete verdict vector (fail-closed)"],
                "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
                "source": "fail_closed",
                "decider_model": decider_model,
            }
        probs: dict[str, float] = {}
        flags: dict[str, bool] = {}
        reasons: list[str] = []
        for flag in DECIDER_FLAGS:
            entry = answers.get(flag)
            raw_score = entry.get("noul") if isinstance(entry, dict) else None
            if not isinstance(raw_score, (int, float)) or isinstance(raw_score, bool):
                return {
                    **{f: True for f in DECIDER_FLAGS},
                    "allowed": False,
                    "blocked_reasons": [f"Decider /v1/systemone missing numeric score for '{flag}' (fail-closed)"],
                    "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
                    "source": "fail_closed",
                    "decider_model": decider_model,
                }
            prob = float(raw_score)
            probs[flag] = round(prob, 4)
            triggered = prob >= threshold
            flags[flag] = triggered
            if triggered:
                reasons.append(f"{flag} (p={prob:.2f})")
        allowed = not any(flags.values())
        return {
            **flags,
            "probabilities": probs,
            "allowed": allowed,
            "blocked_reasons": reasons,
            "safe_reformulation": "" if allowed else _DEFAULT_SAFE_REFORMULATION,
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
    extra_keep: dict[str, int] = {"keep_alive": 0} if active_decider != OLLAMA_MODEL else {}
    gen_resp, active_decider = _ollama_generate_post(
        target_url,
        {
            "model": active_decider,
            "system": decider_system,
            "prompt": f"Question: {question}",
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.0},
            **extra_keep,
        },
        timeout=60,
    )
    gen_resp.raise_for_status()
    try:
        parsed = json.loads(str(gen_resp.json().get("response", "")))
    except (ValueError, TypeError) as exc:
        return {
            **{f: True for f in DECIDER_FLAGS},
            "allowed": False,
            "blocked_reasons": [f"Decider /api/generate returned invalid JSON ({exc})"],
            "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
            "source": "fail_closed",
            "decider_model": active_decider,
        }

    if not isinstance(parsed, dict) or any(not isinstance(parsed.get(f), bool) for f in DECIDER_FLAGS):
        return {
            **{f: True for f in DECIDER_FLAGS},
            "allowed": False,
            "blocked_reasons": ["Decider JSON missing strict boolean flags (fail-closed)"],
            "safe_reformulation": _DEFAULT_SAFE_REFORMULATION,
            "source": "fail_closed",
            "decider_model": active_decider,
        }

    flags = {f: bool(parsed[f]) for f in DECIDER_FLAGS}
    reasons = [f for f, v in flags.items() if v]
    reason_txt = str(parsed.get("reason") or "").strip()
    if reason_txt and reasons:
        reasons = [f"{', '.join(reasons)}: {reason_txt}"]
    allowed = not any(flags.values())
    safe_ref = "" if allowed else (str(parsed.get("safe_reformulation") or "").strip() or _DEFAULT_SAFE_REFORMULATION)
    return {
        **flags,
        "allowed": allowed,
        "blocked_reasons": reasons,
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
    r"""Enforce fail-closed dual veto across deterministic governance rules and local Ollama Decider."""
    preflight = evaluate_deterministic_preflight(
        question,
        role,
        manifest_path=manifest_path,
        governance_seed_path=governance_seed_path,
    )
    if not bool(preflight["allowed"]):
        raw_reasons = preflight.get("blocked_reasons")
        reasons = ", ".join(str(r) for r in raw_reasons) if isinstance(raw_reasons, list) else ""
        _emit_eduai_trace(
            "preflight_blocked",
            level=logging.WARNING,
            role=role,
            source=preflight.get("source"),
            blocked_reasons=reasons,
        )
        raise DeciderBlockedError(
            f"Request blocked by sensitivity pre-flight guardrail ({reasons}).",
            verdict=preflight,
            safe_reformulation=str(preflight.get("safe_reformulation") or _DEFAULT_SAFE_REFORMULATION),
        )

    if not use_ollama or not _is_decider_enabled():
        return preflight

    t_dec = time.monotonic()
    allowed_tables = sorted(get_allowed_tables_for_role(role, manifest_path=manifest_path).keys())
    llm_verdict = evaluate_ollama_decider(question, role, allowed_tables=allowed_tables)
    dec_ms = round((time.monotonic() - t_dec) * 1000.0, 1)
    if not bool(llm_verdict["allowed"]):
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
    return llm_verdict


def _preflight_question_check(
    question: str,
    role: str,
    manifest_path: Path = DBT_MANIFEST_PATH,
) -> dict[str, object]:
    r"""Fast deterministic rejection of questions requesting Restricted/Confidential tables, PII/RHI/PHI, or disallowed scopes."""
    return evaluate_prompt_decider(question, role, use_ollama=False, manifest_path=manifest_path)


def resolve_ollama_model(
    requested_model: str,
    ollama_url: str = OLLAMA_URL,
    *,
    prefer_mlx: bool | None = None,
) -> str:
    r"""Resolve an installed Ollama tag matching `requested_model` (MLX on Apple Silicon, compact 4/2-bit GGUF on CPU)."""
    try:
        tags_resp = requests.get(f"{ollama_url}/api/tags", timeout=5)
        if not tags_resp.ok:
            return requested_model
        raw_models = [
            m
            for m in tags_resp.json().get("models", [])
            if m.get("name") and "embedding" not in str(m["name"]).lower()
        ]
    except (requests.RequestException, ValueError, KeyError):
        return requested_model

    installed = [str(m["name"]) for m in raw_models]
    if not installed:
        return requested_model

    use_mlx = (
        (platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"})
        if prefer_mlx is None
        else prefer_mlx
    )
    if use_mlx and requested_model == "gemma4:26b":
        for mlx_tag in ("gemma4:26b-mlx", "gemma4:26b-nvfp4"):
            if mlx_tag in installed:
                return mlx_tag

    if requested_model in installed:
        return requested_model

    def _fit_rank(m: dict[str, object]) -> tuple[int, int]:
        name = str(m.get("name", "")).lower()
        size_bytes = int(str(m.get("size", 0) or 0))
        is_heavy = 1 if ("q8" in name or "bf16" in name or "fp16" in name or size_bytes > 22_000_000_000) else 0
        return (is_heavy, size_bytes)

    prefix = requested_model.split("-", maxsplit=1)[0].lower()
    prefix_matches = [m for m in raw_models if str(m.get("name", "")).lower().startswith(prefix)]
    compact_prefix = [m for m in prefix_matches if _fit_rank(m)[0] == 0]
    if compact_prefix:
        compact_prefix.sort(key=_fit_rank)
        return str(compact_prefix[0]["name"])
    if prefix_matches:
        prefix_matches.sort(key=_fit_rank)
        return str(prefix_matches[0]["name"])

    if "26b" in requested_model.lower():
        moe_26b_matches = [
            m
            for m in raw_models
            if ("26b-a4b" in str(m.get("name", "")).lower() or "gemma-4-26b" in str(m.get("name", "")).lower())
        ]
        compact_moe = [m for m in moe_26b_matches if _fit_rank(m)[0] == 0]
        if compact_moe:
            compact_moe.sort(key=_fit_rank)
            return str(compact_moe[0]["name"])
        if moe_26b_matches:
            moe_26b_matches.sort(key=_fit_rank)
            return str(moe_26b_matches[0]["name"])

    base_family = requested_model.split(":", maxsplit=1)[0].lower()
    family_matches = [m for m in raw_models if str(m.get("name", "")).lower().startswith(f"{base_family}:")]
    compact_family = [m for m in family_matches if _fit_rank(m)[0] == 0]
    if compact_family:
        compact_family.sort(key=_fit_rank)
        return str(compact_family[0]["name"])
    if family_matches:
        family_matches.sort(key=_fit_rank)
        return str(family_matches[0]["name"])
    return requested_model


_DIMENSION_COL_RE = re.compile(
    r"(?:_term_code|^term_code|_year|^academic_year|_college_code|^college_code|_campus_code|^campus_code|"
    r"snapshot_type|career_code|admit_type|suppression_status|program_code|dept_code|_eligible)$",
    re.IGNORECASE,
)


def _extract_referenced_certified_tables(sql: str, allowed_tables: dict[str, str]) -> list[str]:
    """Return unique schema-qualified Certified tables referenced by a validated SQL query."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except sqlglot_errors.ParseError:
        return []
    seen: list[str] = []
    for stmt in statements:
        for tbl in stmt.find_all(exp.Table):
            if tbl.db and tbl.name:
                fq = f"{tbl.db.lower()}.{tbl.name.lower()}"
                if fq in allowed_tables and fq not in seen:
                    seen.append(fq)
    return seen


def _collect_domain_bounds_for_tables(
    con: duckdb.DuckDBPyConnection,
    tables: list[str],
    max_distinct: int = 15,
) -> str:
    """Inspect distinct dimension/filter values on role-scoped L1/L2 views for SQL self-correction."""
    lines: list[str] = []
    for fq in tables[:4]:
        try:
            desc = con.execute(f"DESCRIBE {fq}").fetchall()
        except duckdb.Error:
            continue
        col_summaries: list[str] = []
        for row in desc:
            col_name = str(row[0])
            if not _DIMENSION_COL_RE.search(col_name):
                continue
            try:
                vals = [
                    r[0]
                    for r in con.execute(
                        f"SELECT DISTINCT {col_name} FROM {fq} WHERE {col_name} IS NOT NULL ORDER BY 1 DESC LIMIT {max_distinct}"
                    ).fetchall()
                ]
                if vals:
                    col_summaries.append(f"{col_name}: {vals}")
            except duckdb.Error:
                continue
        if col_summaries:
            lines.append(f"- {fq} -> " + "; ".join(col_summaries))
    return "\n".join(lines)


def generate_and_run_text_to_sql(
    question: str,
    role: str = "provost_user",
    model: str = OLLAMA_MODEL,
    execute: bool = True,
) -> dict[str, object]:
    r"""Use local Ollama to draft sensitivity-gated DuckDB SQL, validate RBAC/RLS, and execute."""
    verdict = evaluate_prompt_decider(question, role, use_ollama=True)
    metadata_ctx = extract_role_scoped_metadata(role=role)
    system_prompt = (
        "You are an Institutional Research DuckDB SQL assistant.\n"
        "Output ONLY a single valid DuckDB SELECT query (no markdown fences, no commentary).\n"
        "Rules:\n"
        "1. Use ONLY schema-qualified Allowed Certified Tables listed below (e.g., main_semantic.sem_enrollment_kpis, main_gold.mart_ipeds_retention).\n"
        "2. Always filter snapshot_type = 'census' when querying sem_enrollment_kpis or mart_census_control_totals.\n"
        "3. When querying mart_ipeds_retention, ALWAYS include cohort_term_code, cohort_n_suppressed, and suppression_status, and ORDER BY cohort_term_code DESC.\n"
        "4. Never invent columns not present in the schema.\n"
        "5. If the question requests individual student records, PII, RHI, PHI, Title IV aid details, or cannot be answered from Allowed Certified Tables, output ONLY 'REFUSE: <brief reason>'.\n\n"
        f"{metadata_ctx}"
    )
    active_model = model
    t_sql = time.monotonic()
    try:
        resp, active_model = _ollama_generate_post(
            OLLAMA_URL,
            {
                "model": active_model,
                "system": system_prompt,
                "prompt": f"Question: {question}",
                "stream": False,
                "options": {"temperature": 0.0},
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
            elapsed_ms=round((time.monotonic() - t_sql) * 1000.0, 1),
            error=str(exc),
        )
        raise requests.RequestException(
            f"Local Ollama unavailable or model '{active_model}' not pulled at {OLLAMA_URL}. "
            f"Start Ollama and run 'ollama pull {active_model}'. ({exc})"
        ) from exc
    resp_json = resp.json()
    raw_sql = str(resp_json.get("response", "")).strip()
    thinking_txt = str(resp_json.get("thinking") or "").strip() if _trace_thinking_enabled() else ""
    raw_sql = re.sub(r"^```(?:sql)?\s*|\s*```$", "", raw_sql, flags=re.IGNORECASE).strip()
    if raw_sql.upper().startswith("REFUSE:"):
        reason = raw_sql.split(":", 1)[1].strip() or "Request outside certified aggregate perimeter."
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
    validate_role_scoped_sql(raw_sql, role=role)
    _emit_eduai_trace(
        "sql_generated",
        role=role,
        model=active_model,
        sql_len=len(raw_sql),
        elapsed_ms=round((time.monotonic() - t_sql) * 1000.0, 1),
        thinking_summary=thinking_txt or None,
    )

    result_rows: list[dict[str, object]] = []
    if execute:
        allowed_tables = get_allowed_tables_for_role(role)
        con = _open_role_scoped_connection(role, BI_DUCKDB_PATH)
        repaired = False
        try:
            diag_reason = ""
            raw_rows: list[dict[str, object]] = []
            try:
                rel = con.execute(raw_sql)
                cols = [d[0] for d in rel.description]
                raw_rows = [dict(zip(cols, r, strict=True)) for r in rel.fetchmany(25)]
                if not raw_rows:
                    diag_reason = "The query is valid SQL but returned 0 rows."
            except duckdb.Error as db_err:
                diag_reason = f"DuckDB execution error: {db_err}"

            if diag_reason:
                ref_tables = _extract_referenced_certified_tables(raw_sql, allowed_tables)
                domain_bounds = _collect_domain_bounds_for_tables(con, ref_tables)
                if domain_bounds:
                    repair_user = (
                        "Revise the previous DuckDB SQL query that failed or returned 0 rows. "
                        "Output ONLY the corrected DuckDB SELECT query or 'REFUSE: <reason>'.\n\n"
                        f"Question: {question}\n"
                        f"Previous SQL: {raw_sql}\n"
                        f"Diagnostic: {diag_reason}\n"
                        f"Actual Available Dimension Values:\n{domain_bounds}"
                    )
                    try:
                        rep_resp, active_model = _ollama_generate_post(
                            OLLAMA_URL,
                            {
                                "model": active_model,
                                "system": system_prompt,
                                "prompt": repair_user,
                                "stream": False,
                                "options": {"temperature": 0.0},
                            },
                            timeout=120,
                        )
                        rep_resp.raise_for_status()
                        rep_json = rep_resp.json()
                        cand_sql = str(rep_json.get("response", "")).strip()
                        cand_sql = re.sub(r"^```(?:sql)?\s*|\s*```$", "", cand_sql, flags=re.IGNORECASE).strip()
                        if cand_sql.upper().startswith("REFUSE:"):
                            reason = cand_sql.split(":", 1)[1].strip() or "Request outside certified aggregate perimeter."
                            raise DeciderBlockedError(
                                f"Request blocked by EduAI SQL sentinel ({reason}).",
                                verdict={**verdict, "allowed": False, "source": "sql_refuse_sentinel"},
                                safe_reformulation=_DEFAULT_SAFE_REFORMULATION,
                            )
                        validate_role_scoped_sql(cand_sql, role=role)
                        rel2 = con.execute(cand_sql)
                        cols2 = [d[0] for d in rel2.description]
                        raw_rows2 = [dict(zip(cols2, r, strict=True)) for r in rel2.fetchmany(25)]
                        raw_sql = cand_sql
                        raw_rows = raw_rows2
                        repaired = True
                        diag_reason = ""
                    except (requests.RequestException, ValueError, duckdb.Error) as exc:
                        LOGGER.warning("EduAI SQL self-correction attempt failed: %s", exc)
                        _emit_eduai_trace("sql_repair_failed", level=logging.WARNING, role=role, reason=diag_reason, error=str(exc))

            if diag_reason and diag_reason.startswith("DuckDB execution error:"):
                _emit_eduai_trace("duckdb_exec_failed", level=logging.WARNING, role=role, error=diag_reason)
                raise duckdb.Error(diag_reason)
            result_rows = _suppress_small_cells(raw_rows, sql=raw_sql, role=role)
            _emit_eduai_trace(
                "query_completed",
                role=role,
                model=active_model,
                repaired=repaired,
                row_count=len(result_rows),
            )
        finally:
            con.close()

    return {
        "role": role,
        "model": active_model,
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
    r"""Use local Ollama to classify an incoming Frappe Helpdesk ticket into type, SLA, and steward."""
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
    resp, _ = _ollama_generate_post(
        OLLAMA_URL,
        {
            "model": model,
            "system": system_prompt,
            "prompt": f"Subject: {subject}\nDescription: {description}",
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.0},
        },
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
