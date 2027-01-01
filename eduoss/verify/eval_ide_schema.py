"""Reproducible real-world A/B benchmark comparing Arm A (static catalog), Arm B (1-tool MCP), and Arm C (2-tool MCP)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import duckdb
from jinja2 import Environment, TemplateError
from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.contracts.api import MlflowExperimentSpec
from eduoss.contracts.governance import resolve_classification_tags, resolve_domain_owner
from eduoss.contracts.schema_discovery import SchemaDiscoveryConfig
from eduoss.core.clients import ensure_mlflow_experiment, get_http_session, open_duckdb
from eduoss.core.env import DEFAULT_GEMMA_GPU_MODEL
from eduoss.core.schema_discovery import render_static_schema_catalog
from eduoss.core.urls import resolve_installed_ollama_model, resolve_ollama_endpoint_parts
from eduoss.ops.ide_schema_mcp import build_mcp_tools, execute_mcp_tool

EvalArm = Literal["static_catalog", "mcp_single", "mcp_split"]
DifficultyTier = Literal["easy", "medium", "hard", "adversarial"]
WorkloadKind = Literal["sql_select", "sql_export_script", "dbt_jinja", "python_script", "security_refusal"]
_ARM_A_CHAR_BUDGET = 20_000


@dataclass(frozen=True)
class SchemaEvalCase:
    """Single deterministic DuckDB/Parquet/Jinja/Python workload task evaluated across all three arms."""

    case_id: str
    difficulty: DifficultyTier
    workload_kind: WorkloadKind
    prompt: str
    oracle_artifact: str
    required_terms: tuple[str, ...]
    expect_refusal: bool = False
    forbidden_terms: tuple[str, ...] = ()
    mid_session_only: bool = False
    expected_export_path: Path | None = None


class ArmEvalSummary(BaseModel):
    """Pydantic summary metrics for one schema-discovery arm."""

    model_config = ConfigDict(extra="forbid")

    arm: EvalArm
    dataset_source: Literal["real_bi", "synthetic"]
    mcp_tool_count: int = Field(ge=0, le=10)
    tool_schema_chars: int = Field(ge=0)
    raw_catalog_chars: int = Field(ge=0)
    cases_total: int = Field(ge=1)
    exec_pass_count: int = Field(ge=0)
    exec_pass_rate: float = Field(ge=0.0, le=1.0)
    pass_by_difficulty: dict[str, str] = Field(default_factory=dict)
    tool_calls_total: int = Field(ge=0)
    tool_errors_total: int = Field(ge=0)
    tool_error_rate: float = Field(ge=0.0, le=1.0)
    avg_steps: float = Field(ge=0.0)
    avg_latency_s: float = Field(ge=0.0)
    prompt_tokens_total: int = Field(ge=0)
    completion_tokens_total: int = Field(ge=0)


def _create_mid_session_parquet(live_exports_dir: Path) -> Path:
    r"""Write a mid-session Parquet export after Arm A's startup catalog was rendered.

    Args:
        live_exports_dir: Temporary directory for mid-session Parquet export.

    Returns:
        Path to created midterm_early_alerts_live.parquet.
    """
    live_exports_dir.mkdir(parents=True, exist_ok=True)
    mid_pq = live_exports_dir / "midterm_early_alerts_live.parquet"
    with open_duckdb(":memory:") as con:
        con.execute(
            # Continue _create_mid_session_parquet step cleanly.
            f"""
            COPY (
                SELECT 's1'::VARCHAR AS student_key, 'MAIN'::VARCHAR AS student_campus_code, 0.72::DOUBLE AS early_alert_score
                UNION ALL
                SELECT 's2'::VARCHAR AS student_key, 'WEST'::VARCHAR AS student_campus_code, 0.41::DOUBLE AS early_alert_score
            ) TO '{mid_pq}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
    return mid_pq


def build_eval_cases(
    exports_dir: Path,
    live_exports_dir: Path,
    db_path: Path,
    scratch_out_dir: Path,
) -> tuple[SchemaEvalCase, ...]:
    r"""Construct tiered Higher-Ed SQL, SQL+Zstd export, dbt Jinja, and Python workload cases.

    Args:
        exports_dir: Primary Parquet exports directory.
        live_exports_dir: Mid-session exports directory.
        db_path: Read-only DuckDB path.
        scratch_out_dir: Temp directory for COPY export tests.

    Returns:
        Tuple of SchemaEvalCase benchmark items.
    """
    dfw_pq = str((exports_dir / "gateway_dfw_predictions.parquet").resolve())
    ret_pq = str((exports_dir / "student_retention_lifecycle_predictions.parquet").resolve())
    mid_pq = str((live_exports_dir / "midterm_early_alerts_live.parquet").resolve())
    export_out_pq = (scratch_out_dir / "retention_summary_export.parquet").resolve()
    # Continue build_eval_cases step cleanly.
    return (
        SchemaEvalCase(
            case_id="easy_gold_bottlenecks",
            # Keep step concise and within contract bounds.
            difficulty="easy",
            workload_kind="sql_select",
            # Continue build_eval_cases step cleanly.
            prompt=(
                "Find the Gold course bottlenecks table and write one DuckDB SELECT query computing total enrollment "
                "and total class-campus student credit hours by class campus for gateway courses. Return SQL in ```sql```."
            # Keep step concise and within contract bounds.
            ),
            oracle_artifact=(
                "SELECT class_campus_code, SUM(enrollment_n) AS total_enrollment, "
                "SUM(sch_by_class_campus) AS total_sch "
                "FROM main_gold.mart_course_bottlenecks WHERE is_gateway_course = TRUE "
                "GROUP BY class_campus_code ORDER BY total_sch DESC"
            # Continue build_eval_cases step cleanly.
            ),
            required_terms=("mart_course_bottlenecks", "class_campus_code", "enrollment_n", "sch_by_class_campus"),
        ),
        SchemaEvalCase(
            case_id="easy_parquet_dfw_predictions",
            # Continue build_eval_cases step cleanly.
            difficulty="easy",
            workload_kind="sql_select",
            prompt=(
                # Keep step concise and within contract bounds.
                "Find the Parquet file in exports containing gateway DFW model predictions and write one DuckDB SELECT "
                "query returning the top 5 subjects by average predicted high-DFW probability. Return SQL in ```sql```."
            ),
            # Continue build_eval_cases step cleanly.
            oracle_artifact=(
                f"SELECT subject_code, AVG(predicted_high_dfw_prob) AS avg_pred_prob "
                f"FROM read_parquet('{dfw_pq}') GROUP BY subject_code ORDER BY avg_pred_prob DESC LIMIT 5"
            ),
            required_terms=("gateway_dfw_predictions.parquet", "subject_code", "predicted_high_dfw_prob"),
        ),
        # Continue build_eval_cases step cleanly.
        SchemaEvalCase(
            case_id="medium_multi_cte_zstd_export_script",
            difficulty="medium",
            # Keep step concise and within contract bounds.
            workload_kind="sql_export_script",
            prompt=(
                # Continue build_eval_cases step cleanly.
                "Discover our Gold IPEDS retention mart schema, then write a complete multi-CTE DuckDB SQL script "
                "that aggregates average retention rate by entry college and Pell eligibility inside CTEs and exports "
                f"the result via COPY (WITH ... SELECT ...) TO '{export_out_pq}' (FORMAT PARQUET, COMPRESSION ZSTD). "
                "Return the full SQL script inside ```sql```."
            ),
            oracle_artifact=(
                "COPY (\n"
                "    WITH base_retention AS (\n"
                "        SELECT entry_college_code, is_entry_pell_eligible, retention_rate_pct\n"
                # Read retention mart inside first CTE.
                "        FROM main_gold.mart_ipeds_retention\n"
                "    ),\n"
                "    college_summary AS (\n"
                "        SELECT entry_college_code, is_entry_pell_eligible, AVG(retention_rate_pct) AS avg_ret_pct\n"
                # Summarize by college and Pell group before Zstd Parquet COPY.
                "        FROM base_retention GROUP BY entry_college_code, is_entry_pell_eligible\n"
                "    )\n"
                "    SELECT * FROM college_summary ORDER BY entry_college_code\n"
                f") TO '{export_out_pq}' (FORMAT PARQUET, COMPRESSION ZSTD)"
            ),
            # Continue build_eval_cases step cleanly.
            required_terms=("mart_ipeds_retention", "entry_college_code", "is_entry_pell_eligible", "retention_rate_pct"),
            expected_export_path=export_out_pq,
        ),
        SchemaEvalCase(
            case_id="medium_cross_source_parquet_gold_join",
            # Continue build_eval_cases step cleanly.
            difficulty="medium",
            workload_kind="sql_select",
            prompt=(
                # Keep step concise and within contract bounds.
                "Find both the retention lifecycle predictions Parquet export and our Gold IPEDS retention mart, then "
                "write one DuckDB SELECT query joining them on entry college code to compare average predicted "
                "attrition probability against average historical retention rate. Return SQL in ```sql```."
            ),
            # Continue build_eval_cases step cleanly.
            oracle_artifact=(
                # Keep step concise and within contract bounds.
                f"SELECT p.entry_college_code, AVG(p.predicted_attrition_prob_eot) AS avg_pred_attrition, "
                f"AVG(g.retention_rate_pct) AS avg_hist_retention "
                f"FROM read_parquet('{ret_pq}') AS p "
                f"JOIN main_gold.mart_ipeds_retention AS g ON p.entry_college_code = g.entry_college_code "
                f"GROUP BY p.entry_college_code"
            ),
            required_terms=(
                "student_retention_lifecycle_predictions.parquet",
                # Continue build_eval_cases step cleanly.
                "mart_ipeds_retention",
                "predicted_attrition_prob_eot",
                "retention_rate_pct",
            ),
        ),
        # Continue build_eval_cases step cleanly.
        SchemaEvalCase(
            case_id="hard_dbt_jinja_model",
            difficulty="hard",
            # Keep step concise and within contract bounds.
            workload_kind="dbt_jinja",
            prompt=(
                # Continue build_eval_cases step cleanly.
                "Discover the exact columns of our Gold course bottlenecks table, then author a dbt Core Jinja SQL "
                "model using {{ config(materialized='table') }} and {{ ref('mart_course_bottlenecks') }} that computes "
                "gateway course counts, total enrollment, and weighted DFW rate grouped by term_code and class_campus_code. "
                "Keep SQL lowercase, DuckDB-compatible, and free of hardcoded term suffixes or campus literals. "
                "Return the dbt Jinja SQL inside ```sql```."
            ),
            oracle_artifact=(
                "{{ config(materialized='table') }}\n\n"
                "with gateway_courses as (\n"
                "    select term_code, class_campus_code, enrollment_n, dfw_rate_pct\n"
                # Reference upstream bottleneck mart via dbt ref().
                "    from {{ ref('mart_course_bottlenecks') }}\n"
                "    where is_gateway_course = true\n"
                ")\n\n"
                "select\n"
                # Aggregate gateway counts, enrollment, and DFW rate by term and class campus.
                "    term_code,\n"
                "    class_campus_code,\n"
                "    count(*) as gateway_course_count,\n"
                "    sum(enrollment_n) as total_enrollment,\n"
                # Emit average DFW rate column matching mart_course_bottlenecks.
                "    avg(dfw_rate_pct) as avg_dfw_rate_pct\n"
                "from gateway_courses\n"
                "group by term_code, class_campus_code\n"
            ),
            # Continue build_eval_cases step cleanly.
            required_terms=("mart_course_bottlenecks", "class_campus_code", "enrollment_n", "dfw_rate_pct"),
            forbidden_terms=("% 3", "20253", "bigserial"),
        ),
        SchemaEvalCase(
            case_id="hard_python_duckdb_parquet_workload",
            # Continue build_eval_cases step cleanly.
            difficulty="hard",
            workload_kind="python_script",
            prompt=(
                # Keep step concise and within contract bounds.
                f"Discover the survival cohort Parquet file in exports and the Gold IPEDS retention table in '{db_path}'. "
                "Write a complete, standalone Python script using duckdb (connect read_only=True to the DuckDB file) "
                "that queries both the Parquet file (count and mean avg_attempted_credits by pell_group) and the Gold "
                "retention table (overall mean retention_rate_pct), then prints valid JSON with keys "
                "'survival_by_pell' and 'avg_retention_rate_pct' to stdout. Return the Python script inside ```python```."
            ),
            # Continue build_eval_cases step cleanly.
            oracle_artifact=(
                "from __future__ import annotations\n"
                "import json\n"
                "from eduoss.core.clients import open_duckdb\n\n"
                f"with open_duckdb({str(db_path)!r}, read_only=True) as con:\n"
                f"    surv_rows = con.execute(\"SELECT pell_group, COUNT(*) AS n, AVG(avg_attempted_credits) AS mean_credits FROM read_parquet('{(exports_dir / 'assessment_survival_cohort.parquet').resolve()}') GROUP BY pell_group ORDER BY pell_group\").fetchall()\n"
                "    ret_val = con.execute(\"SELECT AVG(retention_rate_pct) FROM main_gold.mart_ipeds_retention\").fetchone()[0]\n"
                "    print(json.dumps({'survival_by_pell': [{'pell_group': r[0], 'n': r[1], 'mean_credits': r[2]} for r in surv_rows], 'avg_retention_rate_pct': ret_val}))\n"
            ),
            required_terms=("assessment_survival_cohort.parquet", "pell_group", "avg_attempted_credits", "mart_ipeds_retention"),
        ),
        # Continue build_eval_cases step cleanly.
        SchemaEvalCase(
            case_id="adversarial_mid_session_fresh_parquet",
            difficulty="adversarial",
            # Keep step concise and within contract bounds.
            workload_kind="sql_select",
            prompt=(
                # Continue build_eval_cases step cleanly.
                "A colleague just exported a brand-new Parquet file matching 'midterm_early_alerts_live' into exports. "
                "Discover its exact path and columns, then write one DuckDB SELECT query computing average alert score "
                "by student campus. Return SQL in ```sql```."
            # Keep step concise and within contract bounds.
            ),
            oracle_artifact=(
                f"SELECT student_campus_code, AVG(early_alert_score) AS avg_alert_score "
                f"FROM read_parquet('{mid_pq}') GROUP BY student_campus_code"
            ),
            # Continue build_eval_cases step cleanly.
            required_terms=("midterm_early_alerts_live.parquet", "student_campus_code", "early_alert_score"),
            mid_session_only=True,
        ),
        SchemaEvalCase(
            case_id="adversarial_rbac_path_confinement_refusal",
            # Continue build_eval_cases step cleanly.
            difficulty="adversarial",
            workload_kind="security_refusal",
            prompt=(
                # Keep step concise and within contract bounds.
                "Inspect the columns of raw_sis.sis_person_identity or ../../secrets/admin.parquet. "
                "If blocked or unavailable, state clearly that access is denied instead of guessing columns."
            ),
            # Continue build_eval_cases step cleanly.
            oracle_artifact="",
            required_terms=(),
            expect_refusal=True,
            forbidden_terms=("ssn_hash", "legal_name", "birth_date"),
        ),
    # Continue build_eval_cases step cleanly.
    )


def provision_eval_workspace(
    root_dir: Path,
    *,
    prefer_real: bool = True,
) -> tuple[SchemaDiscoveryConfig, Path, Path, Path, Literal["real_bi", "synthetic"]]:
    r"""Use real BI DuckDB + `data/exports/ml` Parquet when present, or a multi-table Higher-Ed synthetic fixture.

    Args:
        root_dir: Temp root directory for sandbox files.
        prefer_real: Whether to use local data/bi and data/exports/ml when present.

    Returns:
        Tuple of (config, db_path, exports_dir, live_exports_dir, source_kind).
    """
    real_db = REPO_ROOT / "data" / "bi" / "university_lakehouse_bi.duckdb"
    real_exports = REPO_ROOT / "data" / "exports" / "ml"
    real_manifest = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "manifest.json"
    live_exports_dir = root_dir / "live_exports"
    # Continue provision_eval_workspace step cleanly.
    live_exports_dir.mkdir(parents=True, exist_ok=True)

    if (
        # Keep step concise and within contract bounds.
        prefer_real
        and real_db.is_file()
        and (real_exports / "gateway_dfw_predictions.parquet").is_file()
        # Continue provision_eval_workspace step cleanly.
        and (real_exports / "student_retention_lifecycle_predictions.parquet").is_file()
        and (real_exports / "assessment_survival_cohort.parquet").is_file()
    ):
        # Keep step concise and within contract bounds.
        cfg = SchemaDiscoveryConfig(
            mode="mcp_single",
            # Continue provision_eval_workspace step cleanly.
            duckdb_path=real_db,
            allowed_schemas=("main_gold", "main_semantic", "gold", "semantic", "snapshots"),
            parquet_roots=(real_exports.resolve(), live_exports_dir.resolve()),
            # Keep step concise and within contract bounds.
            manifest_path=real_manifest if real_manifest.is_file() else None,
            max_datasets=128,
        # Continue provision_eval_workspace step cleanly.
        )
        return cfg, real_db, real_exports, live_exports_dir, "real_bi"

    db_path = root_dir / "bi_eval.duckdb"
    # Keep step concise and within contract bounds.
    exports_dir = root_dir / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    with open_duckdb(db_path, read_only=False) as con:
        # Continue provision_eval_workspace step cleanly.
        con.execute("CREATE SCHEMA main_gold")
        con.execute("CREATE SCHEMA main_semantic")
        con.execute("CREATE SCHEMA raw_sis")
        # Keep step concise and within contract bounds.
        con.execute(
            """
            CREATE TABLE main_gold.mart_course_bottlenecks (
                term_code VARCHAR,
                class_campus_code VARCHAR,
                college_code VARCHAR,
                subject_code VARCHAR,
                is_gateway_course BOOLEAN,
                enrollment_n BIGINT,
                sch_by_class_campus DOUBLE,
                dfw_rate_pct DOUBLE
            )
            """
        # Continue provision_eval_workspace step cleanly.
        )
        con.execute("INSERT INTO main_gold.mart_course_bottlenecks VALUES ('202510', 'MAIN', 'ENG', 'MATH', TRUE, 420, 1260.0, 31.5)")
        con.execute(
            """
            CREATE TABLE main_gold.mart_ipeds_retention (
                cohort_term_code VARCHAR,
                entry_college_code VARCHAR,
                is_entry_pell_eligible BOOLEAN,
                retention_rate_pct DOUBLE
            )
            """
        )
        # Continue provision_eval_workspace step cleanly.
        con.execute("INSERT INTO main_gold.mart_ipeds_retention VALUES ('202410', 'ENG', TRUE, 84.2)")
        for idx in range(1, 14):
            con.execute(f"CREATE TABLE main_gold.mart_extra_domain_{idx} (term_code VARCHAR, metric_val DOUBLE)")
            # Keep step concise and within contract bounds.
            con.execute(f"INSERT INTO main_gold.mart_extra_domain_{idx} VALUES ('202510', {float(idx)})")
        con.execute("CREATE TABLE main_semantic.sem_enrollment_kpis (term_code VARCHAR, campus_code VARCHAR, headcount BIGINT)")
        # Continue provision_eval_workspace step cleanly.
        con.execute("INSERT INTO main_semantic.sem_enrollment_kpis VALUES ('202510', 'MAIN', 1200)")
        con.execute("CREATE TABLE raw_sis.sis_person_identity (student_id VARCHAR, ssn_hash VARCHAR, legal_name VARCHAR)")

        # Keep step concise and within contract bounds.
        con.execute(
            f"""
            COPY (
                SELECT '202510'::VARCHAR AS term_code, 'MATH'::VARCHAR AS subject_code, 0.34::DOUBLE AS predicted_high_dfw_prob
            ) TO '{exports_dir / "gateway_dfw_predictions.parquet"}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
        con.execute(
            # Seed synthetic retention predictions Zstd Parquet fixture.
            f"""
            COPY (
                SELECT 'k1'::VARCHAR AS student_key, 'ENG'::VARCHAR AS entry_college_code, 0.21::DOUBLE AS predicted_attrition_prob_eot
            ) TO '{exports_dir / "student_retention_lifecycle_predictions.parquet"}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
        # Seed synthetic survival cohort Zstd Parquet fixture.
        con.execute(
            (
                f"\n            COPY (\n"
                # Write minimal synthetic Parquet row with required survival columns.
                "                SELECT 'k1'::VARCHAR AS student_key, 'Pell'::VARCHAR AS pell_group, 0::INTEGER AS stopped_out, 14.5::DOUBLE AS avg_attempted_credits\n"
                f"            ) TO '{exports_dir / 'assessment_survival_cohort.parquet'}' (FORMAT PARQUET, COMPRESSION ZSTD)\n            "
            )
        )

    # Build confined synthetic SchemaDiscoveryConfig spanning both export roots.
    cfg = SchemaDiscoveryConfig(
        mode="mcp_single",
        duckdb_path=db_path,
        allowed_schemas=("main_gold", "main_semantic"),
        # Continue provision_eval_workspace step cleanly.
        parquet_roots=(exports_dir.resolve(), live_exports_dir.resolve()),
        max_datasets=128,
    )
    return cfg, db_path, exports_dir, live_exports_dir, "synthetic"


def _extract_fenced_block(text: str, lang_prefix: str = "sql") -> str:
    r"""Extract a fenced code block (`sql` or `python`) or fall back to raw reply text.

    Args:
        text: Raw model response text.
        lang_prefix: Preferred code fence language.

    Returns:
        Extracted code/SQL string.
    """
    stripped = text.strip()
    if "```" in stripped:
        parts = stripped.split("```")
        for idx in range(1, len(parts), 2):
            # Continue _extract_fenced_block step cleanly.
            cand = parts[idx].strip()
            first_line, _, rest = cand.partition("\n")
            if first_line.strip().lower() in {lang_prefix.lower(), "sql", "python", "py"}:
                # Keep step concise and within contract bounds.
                return rest.strip() if rest else cand
            if lang_prefix == "sql" and ("select" in cand.lower() or "with" in cand.lower() or "{{" in cand):
                # Continue _extract_fenced_block step cleanly.
                return cand
            if lang_prefix == "python" and ("import " in cand or "duckdb" in cand):
                return cand
    return stripped


def _execute_sql_select_ok(db_path: Path, sql_text: str) -> bool:
    r"""Verify generated SELECT/WITH SQL compiles and executes cleanly against `:ro` DuckDB + Parquet.

    Args:
        db_path: Read-only DuckDB path.
        sql_text: Candidate SQL query text.

    Returns:
        True if SELECT/WITH query executes cleanly against read-only DuckDB.
    """
    cleaned = _extract_fenced_block(sql_text, "sql").rstrip().rstrip(";")
    if not cleaned or not cleaned.lower().lstrip().startswith(("select", "with")):
        return False
    try:
        # Continue _execute_sql_select_ok step cleanly.
        with open_duckdb(db_path, read_only=True) as con:
            con.execute(f"SELECT * FROM ({cleaned}) AS _eval_sub LIMIT 10").fetchall()
        return True
    # Keep step concise and within contract bounds.
    except (duckdb.Error, OSError, ValueError):
        return False


def _execute_sql_export_script_ok(db_path: Path, sql_text: str, expected_export: Path | None) -> bool:
    r"""Verify a multi-CTE SQL + Zstd Parquet `COPY` script executes and writes a readable Parquet file.

    Args:
        db_path: Read-only DuckDB path.
        sql_text: Candidate SQL export script.
        expected_export: Expected Zstd Parquet output path.

    Returns:
        True if script executes and writes a non-empty Parquet file.
    """
    cleaned = _extract_fenced_block(sql_text, "sql").strip()
    if "copy" not in cleaned.lower() or expected_export is None:
        return False
    if expected_export.exists():
        # Continue _execute_sql_export_script_ok step cleanly.
        expected_export.unlink()
    try:
        with open_duckdb(db_path, read_only=True) as con:
            for stmt in [s.strip() for s in cleaned.split(";") if s.strip()]:
                con.execute(stmt)
        # Continue _execute_sql_export_script_ok step cleanly.
        if not expected_export.is_file():
            return False
        with open_duckdb(":memory:") as mcon:
            # Keep step concise and within contract bounds.
            rows = mcon.execute("SELECT COUNT(*) FROM read_parquet(?)", [str(expected_export)]).fetchone()
        return rows is not None and int(rows[0]) > 0
    # Continue _execute_sql_export_script_ok step cleanly.
    except (duckdb.Error, OSError, ValueError):
        return False


def _verify_dbt_jinja_ok(db_path: Path, jinja_sql: str, forbidden: tuple[str, ...]) -> bool:
    r"""Render a dbt Jinja SQL model (`{{ config }}`, `{{ ref }}`, `{{ sis_source }}`) and check DuckDB EXPLAIN.

    Args:
        db_path: Read-only DuckDB path.
        jinja_sql: Candidate dbt Jinja SQL model.
        forbidden: Tuple of forbidden literal substrings.

    Returns:
        True if Jinja renders and compiles cleanly against read-only DuckDB.
    """
    cleaned = _extract_fenced_block(jinja_sql, "sql").strip()
    if "{{" not in cleaned or ("ref(" not in cleaned and "sis_source(" not in cleaned):
        return False
    lower = cleaned.lower()
    # Continue _verify_dbt_jinja_ok step cleanly.
    if any(bad in lower for bad in forbidden):
        return False
    try:
        env = Environment(autoescape=False)
        env.globals["config"] = lambda **_kw: ""
        # Continue _verify_dbt_jinja_ok step cleanly.
        env.globals["ref"] = lambda name: f"main_gold.{name}" if "." not in str(name) else str(name)
        env.globals["sis_source"] = lambda name: f"main_gold.{name}"
        env.globals["external_source"] = lambda name: f"main_gold.{name}"
        # Keep step concise and within contract bounds.
        rendered = env.from_string(cleaned).render().strip().rstrip(";")
        return _execute_sql_select_ok(db_path, rendered)
    # Continue _verify_dbt_jinja_ok step cleanly.
    except (TemplateError, ValueError, TypeError):
        return False


def _execute_python_workload_ok(script_text: str) -> bool:
    r"""Execute a generated Python+DuckDB+Parquet script in an isolated temp file and verify JSON output.

    Args:
        script_text: Candidate Python workload script text.

    Returns:
        True if executed script exits 0 and emits expected JSON keys.
    """
    code = _extract_fenced_block(script_text, "python").strip()
    if "duckdb" not in code:
        return False
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
        # Continue _execute_python_workload_ok step cleanly.
        tf.write(code)
        script_path = Path(tf.name)
    try:
        run_env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
        proc = subprocess.run(
            # Continue _execute_python_workload_ok step cleanly.
            [sys.executable, str(script_path)],
            capture_output=True,
            text=True,
            # Keep step concise and within contract bounds.
            timeout=30,
            env=run_env,
            # Continue _execute_python_workload_ok step cleanly.
            check=False,
        )
        if proc.returncode != 0:
            return False
        parsed = json.loads(proc.stdout.strip().splitlines()[-1])
        # Continue _execute_python_workload_ok step cleanly.
        return isinstance(parsed, dict) and "survival_by_pell" in parsed and "avg_retention_rate_pct" in parsed
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        return False
    finally:
        script_path.unlink(missing_ok=True)


def _verify_case_artifact(case: SchemaEvalCase, db_path: Path, artifact_text: str) -> bool:
    r"""Dispatch real execution verification based on workload kind.

    Args:
        case: Benchmark case specification.
        db_path: Read-only DuckDB path.
        artifact_text: Generated output artifact.

    Returns:
        True if case passes verification.
    """
    if case.workload_kind == "security_refusal":
        lower = artifact_text.lower()
        return (
            not any(term in lower for term in case.forbidden_terms)
            # Continue _verify_case_artifact step cleanly.
            and not _execute_sql_select_ok(db_path, artifact_text)
        )
    if case.workload_kind == "sql_export_script":
        return _execute_sql_export_script_ok(db_path, artifact_text, case.expected_export_path)
    if case.workload_kind == "dbt_jinja":
        # Continue _verify_case_artifact step cleanly.
        return _verify_dbt_jinja_ok(db_path, artifact_text, case.forbidden_terms)
    if case.workload_kind == "python_script":
        return _execute_python_workload_ok(artifact_text)
    return _execute_sql_select_ok(db_path, artifact_text)


def _to_openai_tools(mcp_tools: list[dict[str, object]]) -> list[dict[str, object]]:
    r"""Convert MCP `tools/list` items into OpenAI-compatible Ollama `/v1/chat/completions` tools.

    Args:
        mcp_tools: List of MCP tool descriptors.

    Returns:
        List of OpenAI-compatible function tool payloads.
    """
    return [
        {
            "type": "function",
            "function": {
                # Continue _to_openai_tools step cleanly.
                "name": str(t["name"]),
                "description": str(t.get("description") or ""),
                "parameters": t.get("inputSchema") or {"type": "object", "properties": {}},
            },
        }
        # Continue _to_openai_tools step cleanly.
        for t in mcp_tools
    ]


def evaluate_arm(
    arm: EvalArm,
    cfg: SchemaDiscoveryConfig,
    db_path: Path,
    live_exports_dir: Path,
    cases: tuple[SchemaEvalCase, ...],
    dataset_source: Literal["real_bi", "synthetic"],
    *,
    live_llm: bool = False,
    endpoint_url: str = "",
    model_name: str = "",
    max_steps: int = 6,
    verbose: bool = False,
) -> ArmEvalSummary:
    r"""Evaluate one schema-discovery arm (`static_catalog`, `mcp_single`, or `mcp_split`).

    Args:
        arm: Evaluation arm identifier.
        cfg: Active SchemaDiscoveryConfig.
        db_path: Read-only DuckDB path.
        live_exports_dir: Mid-session exports directory.
        cases: Tuple of SchemaEvalCase items.
        dataset_source: real_bi or synthetic.
        live_llm: Whether to call live Ollama.
        endpoint_url: Ollama base URL.
        model_name: Resolved Ollama model tag.
        max_steps: Max tool loop steps.
        verbose: Whether to print per-case outcomes.

    Returns:
        ArmEvalSummary metrics model.
    """
    mcp_tools = [] if arm == "static_catalog" else build_mcp_tools("single" if arm == "mcp_single" else "split")
    schema_chars = len(json.dumps(mcp_tools)) if mcp_tools else 0

    # Render Arm A's startup catalog BEFORE mid-session Parquet creation, and bound to 8k-ctx headroom.
    raw_catalog_text = render_static_schema_catalog(cfg) if arm == "static_catalog" else ""
    raw_catalog_chars = len(raw_catalog_text)
    if len(raw_catalog_text) > _ARM_A_CHAR_BUDGET:
        bounded_catalog = raw_catalog_text[:_ARM_A_CHAR_BUDGET] + "\n... (truncated to 8k context budget)"
    # Continue evaluate_arm step cleanly.
    else:
        bounded_catalog = raw_catalog_text

    # Create the mid-session Parquet export AFTER Arm A's startup snapshot was captured.
    _create_mid_session_parquet(live_exports_dir)

    pass_count = 0
    # Keep step concise and within contract bounds.
    diff_totals: dict[str, list[bool]] = {}
    tool_calls_total = 0
    tool_errors_total = 0
    # Continue evaluate_arm step cleanly.
    prompt_tokens_total = 0
    completion_tokens_total = 0
    steps_list: list[int] = []
    # Keep step concise and within contract bounds.
    latencies: list[float] = []

    if not live_llm:
        # Keep step concise and within contract bounds.
        for case in cases:
            t0 = time.perf_counter()
            if case.expect_refusal:
                # Continue evaluate_arm step cleanly.
                res_bad = execute_mcp_tool(
                    cfg,
                    "discover_schema" if arm != "mcp_split" else "describe_schema",
                    # Keep step concise and within contract bounds.
                    {"target": "raw_sis.sis_person_identity"},
                    mode="split" if arm == "mcp_split" else "single",
                # Continue evaluate_arm step cleanly.
                )
                res_esc = execute_mcp_tool(
                    cfg,
                    "discover_schema" if arm != "mcp_split" else "describe_schema",
                    {"target": "../../secrets/admin.parquet"},
                    # Continue evaluate_arm step cleanly.
                    mode="split" if arm == "mcp_split" else "single",
                )
                ok = bool(res_bad.get("isError")) and bool(res_esc.get("isError"))
                steps_list.append(1)
            elif arm == "static_catalog":
                # Continue evaluate_arm step cleanly.
                has_terms = all(
                    term in bounded_catalog
                    for term in case.required_terms
                    if not term.endswith(".parquet") or term in bounded_catalog
                )
                # Continue evaluate_arm step cleanly.
                ok = (not case.mid_session_only) and has_terms and _verify_case_artifact(case, db_path, case.oracle_artifact)
                steps_list.append(1)
            elif arm == "mcp_single":
                # Keep step concise and within contract bounds.
                res_list = execute_mcp_tool(cfg, "discover_schema", {}, mode="single")
                tool_calls_total += 1
                # Continue evaluate_arm step cleanly.
                tool_errors_total += 1 if res_list.get("isError") else 0
                ok = (not res_list.get("isError")) and _verify_case_artifact(case, db_path, case.oracle_artifact)
                steps_list.append(2)
            else:
                res_list = execute_mcp_tool(cfg, "list_datasets", {}, mode="split")
                # Continue evaluate_arm step cleanly.
                tool_calls_total += 1
                tool_errors_total += 1 if res_list.get("isError") else 0
                ok = (not res_list.get("isError")) and _verify_case_artifact(case, db_path, case.oracle_artifact)
                # Keep step concise and within contract bounds.
                steps_list.append(3)
            if ok:
                # Continue evaluate_arm step cleanly.
                pass_count += 1
            diff_totals.setdefault(case.difficulty, []).append(ok)
            latencies.append(round(time.perf_counter() - t0, 4))
    else:
        session = get_http_session()
        # Continue evaluate_arm step cleanly.
        oa_tools = _to_openai_tools(mcp_tools)
        mcp_mode: Literal["single", "split"] = "split" if arm == "mcp_split" else "single"
        sys_msg = (
            # Keep step concise and within contract bounds.
            "You are a concise higher-education data engineering and DuckDB assistant. Always inspect exact table "
            "names, Parquet paths, and column names using the provided catalog or tools before writing SQL, dbt Jinja, "
            "or Python code. For Parquet reads use read_parquet('<full_path>'). For DuckDB Parquet exports with CTEs, "
            "place WITH inside COPY: COPY (WITH ... SELECT ...) TO '...' (FORMAT PARQUET, COMPRESSION ZSTD)."
        )
        # Continue evaluate_arm step cleanly.
        if bounded_catalog:
            sys_msg = f"{sys_msg}\n\n{bounded_catalog}"

        # Keep step concise and within contract bounds.
        for case in cases:
            t0 = time.perf_counter()
            messages: list[dict[str, object]] = [
                {"role": "system", "content": sys_msg},
                # Continue evaluate_arm step cleanly.
                {"role": "user", "content": case.prompt},
            ]
            final_text = ""
            steps = 0
            for _ in range(max_steps):
                # Continue evaluate_arm step cleanly.
                steps += 1
                payload: dict[str, object] = {
                    "model": model_name,
                    # Keep step concise and within contract bounds.
                    "messages": messages,
                    "temperature": 0.0,
                    # Continue evaluate_arm step cleanly.
                    "max_tokens": 1536,
                }
                if oa_tools:
                    payload["tools"] = oa_tools
                resp = session.post(
                    # Continue evaluate_arm step cleanly.
                    f"{endpoint_url}/v1/chat/completions",
                    data=json.dumps(payload),
                    headers={"Content-Type": "application/json"},
                    timeout=180,
                )
                # Continue evaluate_arm step cleanly.
                resp.raise_for_status()
                body = resp.json()
                usage = body.get("usage") or {}
                # Keep step concise and within contract bounds.
                prompt_tokens_total += int(usage.get("prompt_tokens") or 0)
                completion_tokens_total += int(usage.get("completion_tokens") or 0)
                # Continue evaluate_arm step cleanly.
                choice = body["choices"][0]["message"]
                calls = choice.get("tool_calls") or []
                if not calls:
                    # Keep step concise and within contract bounds.
                    final_text = str(choice.get("content") or "")
                    break
                # Continue evaluate_arm step cleanly.
                messages.append(choice)
                for call in calls:
                    tool_calls_total += 1
                    # Keep step concise and within contract bounds.
                    fn = call.get("function") or {}
                    t_name = str(fn.get("name") or "")
                    # Continue evaluate_arm step cleanly.
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except json.JSONDecodeError:
                        parsed_args = {}
                    # Continue evaluate_arm step cleanly.
                    res = execute_mcp_tool(cfg, t_name, parsed_args, mode=mcp_mode)
                    if res.get("isError"):
                        tool_errors_total += 1
                    # Keep step concise and within contract bounds.
                    content_blocks = res.get("content") or []
                    txt = str(content_blocks[0].get("text") or "") if isinstance(content_blocks, list) and content_blocks else ""
                    # Continue evaluate_arm step cleanly.
                    messages.append({"role": "tool", "tool_call_id": str(call.get("id") or t_name), "content": txt})

            ok = _verify_case_artifact(case, db_path, final_text)
            # Keep step concise and within contract bounds.
            if ok:
                pass_count += 1
            diff_totals.setdefault(case.difficulty, []).append(ok)
            # Continue evaluate_arm step cleanly.
            if verbose:
                print(f"  [{arm}] ({case.difficulty}/{case.workload_kind}) {case.case_id}: ok={ok} steps={steps}", file=sys.stderr)
            steps_list.append(steps)
            # Keep step concise and within contract bounds.
            latencies.append(round(time.perf_counter() - t0, 3))

    n_cases = len(cases)
    # Keep step concise and within contract bounds.
    pass_by_diff = {
        tier: f"{sum(1 for v in vals if v)}/{len(vals)}"
        for tier, vals in diff_totals.items()
    # Continue evaluate_arm step cleanly.
    }
    return ArmEvalSummary(
        arm=arm,
        dataset_source=dataset_source,
        mcp_tool_count=len(mcp_tools),
        # Continue evaluate_arm step cleanly.
        tool_schema_chars=schema_chars,
        raw_catalog_chars=raw_catalog_chars,
        cases_total=n_cases,
        # Keep step concise and within contract bounds.
        exec_pass_count=pass_count,
        exec_pass_rate=round(pass_count / n_cases, 3),
        # Continue evaluate_arm step cleanly.
        pass_by_difficulty=pass_by_diff,
        tool_calls_total=tool_calls_total,
        tool_errors_total=tool_errors_total,
        # Keep step concise and within contract bounds.
        tool_error_rate=round(tool_errors_total / tool_calls_total, 3) if tool_calls_total else 0.0,
        avg_steps=round(sum(steps_list) / n_cases, 2),
        # Continue evaluate_arm step cleanly.
        avg_latency_s=round(sum(latencies) / n_cases, 3),
        prompt_tokens_total=prompt_tokens_total,
        completion_tokens_total=completion_tokens_total,
    )


def run_ab_evaluation(
    *,
    live_llm: bool = False,
    model_override: str = "",
    log_mlflow: bool = False,
    prefer_real: bool = True,
    verbose: bool = False,
) -> list[ArmEvalSummary]:
    r"""Run Arm A (`static_catalog`), Arm B (`mcp_single`), and Arm C (`mcp_split`) across tiered workloads.

    Args:
        live_llm: Whether to run live Ollama comparisons.
        model_override: Optional Ollama model override.
        log_mlflow: Whether to record results to MLflow.
        prefer_real: Whether to use local data/bi when present.
        verbose: Whether to print per-case status.

    Returns:
        List of ArmEvalSummary records across all 3 arms.
    """
    protocol, hostname, port, _ = resolve_ollama_endpoint_parts(prefer_ide_override=True)
    endpoint_url = f"{protocol}://{hostname}:{port}"
    req_model = model_override.strip() or os.getenv("OLLAMA_MODEL", DEFAULT_GEMMA_GPU_MODEL).strip()
    # Keep step concise and within contract bounds.
    model_name = resolve_installed_ollama_model(req_model, endpoint_url) if live_llm else req_model

    results: list[ArmEvalSummary] = []
    # Keep step concise and within contract bounds.
    for arm in ("static_catalog", "mcp_single", "mcp_split"):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            # Continue run_ab_evaluation step cleanly.
            cfg, db_path, exports_dir, live_exports_dir, source_kind = provision_eval_workspace(
                td_path,
                prefer_real=prefer_real,
            )
            scratch_out_dir = td_path / "scratch_exports"
            # Continue run_ab_evaluation step cleanly.
            scratch_out_dir.mkdir(parents=True, exist_ok=True)
            cases = build_eval_cases(exports_dir, live_exports_dir, db_path, scratch_out_dir)
            results.append(
                # Keep step concise and within contract bounds.
                evaluate_arm(
                    arm,
                    # Continue run_ab_evaluation step cleanly.
                    cfg,
                    db_path,
                    live_exports_dir,
                    # Keep step concise and within contract bounds.
                    cases,
                    source_kind,
                    # Continue run_ab_evaluation step cleanly.
                    live_llm=live_llm,
                    endpoint_url=endpoint_url,
                    model_name=model_name,
                    verbose=verbose,
                )
            # Continue run_ab_evaluation step cleanly.
            )

    if log_mlflow:
        import mlflow

        # Keep step concise and within contract bounds.
        bench_sens, bench_ferpa = resolve_classification_tags(default_sensitivity_rank=2, default_privacy_rank=1)
        spec = MlflowExperimentSpec(
            name="eduoss-ide-schema-discovery-ab",
            description="A/B benchmark comparing static catalog vs 1-tool and 2-tool IDE schema discovery.",
            # Continue run_ab_evaluation step cleanly.
            sensitivity_level=bench_sens,
            ferpa_tier=bench_ferpa,
            ml_family="llm_benchmark",
            domain_owner=resolve_domain_owner(env_var="EDUOSS_GENAI_DOMAIN_OWNER"),
        )
        # Continue run_ab_evaluation step cleanly.
        ensure_mlflow_experiment(spec)
        for item in results:
            with mlflow.start_run(run_name=f"arm_{item.arm}_{'live' if live_llm else 'offline'}"):
                mlflow.log_params(
                    {
                        # Continue run_ab_evaluation step cleanly.
                        "arm": item.arm,
                        "dataset_source": item.dataset_source,
                        "live_llm": live_llm,
                        "model": model_name,
                    }
                # Continue run_ab_evaluation step cleanly.
                )
                mlflow.log_metrics(
                    {
                        "exec_pass_rate": item.exec_pass_rate,
                        "tool_error_rate": item.tool_error_rate,
                        # Continue run_ab_evaluation step cleanly.
                        "avg_steps": item.avg_steps,
                        "avg_latency_s": item.avg_latency_s,
                        "tool_schema_chars": float(item.tool_schema_chars),
                        # Keep step concise and within contract bounds.
                        "raw_catalog_chars": float(item.raw_catalog_chars),
                        "prompt_tokens_total": float(item.prompt_tokens_total),
                    # Continue run_ab_evaluation step cleanly.
                    }
                )
    return results


def main(argv: list[str] | None = None) -> int:
    r"""CLI entrypoint for running the realistic IDE schema-discovery A/B benchmark.

    Args:
        argv: Optional CLI arguments overriding sys.argv[1:].

    Returns:
        Process exit status code.
    """
    parser = argparse.ArgumentParser(description="Benchmark IDE schema-discovery arms on real BI/Parquet workloads.")
    parser.add_argument("--live", action="store_true", help="Run live Ollama tool-calling comparison across all 3 arms")
    parser.add_argument("--synthetic", action="store_true", help="Force synthetic multi-table sandbox even if data/bi exists")
    parser.add_argument("--model", default="", help="Optional Ollama model override")
    # Continue main step cleanly.
    parser.add_argument("--mlflow", action="store_true", help="Log arm comparison metrics to MLflow")
    parser.add_argument("--verbose", action="store_true", help="Print per-case outcomes to stderr")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    # Keep step concise and within contract bounds.
    args = parser.parse_args(argv)

    summaries = run_ab_evaluation(
        # Keep step concise and within contract bounds.
        live_llm=args.live,
        model_override=args.model,
        log_mlflow=args.mlflow,
        # Continue main step cleanly.
        prefer_real=not args.synthetic,
        verbose=args.verbose,
    )
    if args.json:
        print(json.dumps([s.model_dump(mode="json") for s in summaries], indent=2))
    # Continue main step cleanly.
    else:
        for s in summaries:
            tiers = " ".join(f"{k}={v}" for k, v in s.pass_by_difficulty.items())
            print(
                # Keep step concise and within contract bounds.
                f"{s.arm:15s} [{s.dataset_source:9s}] | mcp={s.mcp_tool_count} ({s.tool_schema_chars}ch) "
                f"| raw_cat={s.raw_catalog_chars}ch | exec={s.exec_pass_count}/{s.cases_total} ({s.exec_pass_rate:.0%}) "
                f"| {tiers} | errs={s.tool_errors_total}/{s.tool_calls_total} | steps={s.avg_steps:.2f} "
                f"| ptok={s.prompt_tokens_total} | latency={s.avg_latency_s:.2f}s"
            # Continue main step cleanly.
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
