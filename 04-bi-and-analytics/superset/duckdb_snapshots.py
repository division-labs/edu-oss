"""Read-only v1.4.0 DuckDB BI and IR Analyst snapshot builders backed by `eduoss/contracts/governance.py`."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from eduoss.core.clients import connect_duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.contracts.governance import (
    DEFAULT_COLUMN_CATALOG_REL,
    load_classification_taxonomy,
    load_governance_manifest,
)
from eduoss.core.env import resolve_blueprint_path

SRC_DUCKDB = REPO_ROOT / "data" / "university_lakehouse.duckdb"
BI_DUCKDB = REPO_ROOT / "data" / "bi" / "university_lakehouse_bi.duckdb"
ANALYST_DUCKDB = REPO_ROOT / "data" / "analyst" / "university_lakehouse_analyst.duckdb"
DBT_ANALYTICS_DIR = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
DBT_MANIFEST = DBT_ANALYTICS_DIR / "target" / "manifest.json"
COLUMN_GOVERNANCE_CATALOG_PATH = resolve_blueprint_path(DEFAULT_COLUMN_CATALOG_REL, REPO_ROOT)

BI_SCHEMAS: tuple[str, ...] = ("main_gold", "main_semantic")
_FORBIDDEN_PLAINTEXT_SSN_COLS = frozenset({"ssn", "plaintext_ssn", "social_security_number", "raw_ssn"})
_NAME_CONTACT_COLS = frozenset({"legal_first_name", "legal_last_name", "first_name", "last_name", "email", "email_address"})
_DOB_COLS = frozenset({"birth_date", "date_of_birth", "dob"})
_SSN_HASH_COLS = frozenset({"ssn_hash"})


def _env_flag(key: str, default: bool) -> bool:
    raw = os.getenv(key, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def resolve_analyst_access_policy(env_overrides: dict[str, bool] | None = None) -> dict[str, bool]:
    """Resolve declarative IR Analyst unit-record data perimeter flags (Portal Settings UI ready)."""
    policy: dict[str, bool] = {
        "enable_superset_analyst_db": _env_flag("EDUOSS_ANALYST_ENABLE_SUPERSET_DB", True),
        "include_snapshots_schema": _env_flag("EDUOSS_ANALYST_INCLUDE_SNAPSHOTS", True),
        "include_silver_schema": _env_flag("EDUOSS_ANALYST_INCLUDE_SILVER", True),
        "allow_student_names_and_contact": _env_flag("EDUOSS_ANALYST_ALLOW_NAMES_CONTACT", True),
        "allow_birth_date": _env_flag("EDUOSS_ANALYST_ALLOW_DOB", True),
        "allow_ssn_hash_join_key": _env_flag("EDUOSS_ANALYST_ALLOW_SSN_HASH", True),
        "allow_l4_restricted_tables": _env_flag("EDUOSS_ANALYST_ALLOW_L4", False),
        "allow_analyst_csv_export": _env_flag("EDUOSS_ANALYST_ALLOW_CSV", True),
    }
    if env_overrides:
        policy.update(env_overrides)
    return policy


def load_column_governance_descriptions(
    catalog_path: Path = COLUMN_GOVERNANCE_CATALOG_PATH,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
) -> dict[str, str]:
    """Load canonical column descriptions from the unified governance manifest for Superset UI tooltips."""
    gov = load_governance_manifest(
        repo_root=REPO_ROOT,
        analytics_dir=analytics_dir,
        catalog_path=catalog_path,
        prefer_manifest=False,
    )
    out: dict[str, str] = {}
    for mspec in gov.models.values():
        for cname, cspec in mspec.columns.items():
            if cspec.description and cname not in out:
                out[cname] = cspec.description
    out.update(gov.column_descriptions)
    return out


def get_bi_eligible_models(
    manifest_path: Path = DBT_MANIFEST,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
) -> set[tuple[str, str]]:
    """Return `(schema, table_name)` pairs permitted for BI self-service per active ClassificationTaxonomy."""
    gov = load_governance_manifest(
        repo_root=REPO_ROOT,
        manifest_path=manifest_path,
        analytics_dir=analytics_dir,
    )
    allowed = load_classification_taxonomy(repo_root=REPO_ROOT).bi_allowed_sensitivity_tags()
    eligible: set[tuple[str, str]] = {
        (spec.schema, spec.name)
        for spec in gov.filter_models(
            schemas=BI_SCHEMAS,
            sensitivities=allowed,
            resource_types=frozenset({"model"}),
        ).values()
    }
    if not eligible:
        raise RuntimeError("No BI-eligible Gold or Semantic models found for BI export.")
    return eligible


def build_bi_duckdb_snapshot(
    src_duckdb: Path = SRC_DUCKDB,
    bi_duckdb: Path = BI_DUCKDB,
    manifest_path: Path = DBT_MANIFEST,
) -> list[str]:
    """Export strictly `L1_Public`/`L2_Internal` Gold & Semantic models into a v1.4.0 DuckDB file."""
    if not src_duckdb.exists():
        raise FileNotFoundError(f"Source warehouse not found: {src_duckdb}")

    eligible = get_bi_eligible_models(manifest_path=manifest_path)
    bi_duckdb.parent.mkdir(parents=True, exist_ok=True)
    tmp_duckdb = bi_duckdb.with_name(f"{bi_duckdb.name}.tmp")
    if tmp_duckdb.exists():
        tmp_duckdb.unlink()

    exported: list[str] = []
    conn = connect_duckdb(":memory:")
    try:
        conn.execute(f"ATTACH '{src_duckdb}' AS src (READ_ONLY)")
        conn.execute(f"ATTACH '{tmp_duckdb}' AS bi (STORAGE_VERSION 'v1.4.0')")
        for schema in BI_SCHEMAS:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS bi.{schema}")
            tables = conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_catalog = 'src' AND table_schema = ? "
                "ORDER BY table_name",
                [schema],
            ).fetchall()
            for (table_name,) in tables:
                if (schema, str(table_name)) not in eligible:
                    continue
                conn.execute(
                    f"CREATE OR REPLACE TABLE bi.{schema}.{table_name} "
                    f"AS SELECT * FROM src.{schema}.{table_name}"
                )
                exported.append(f"{schema}.{table_name}")
    finally:
        conn.close()

    os.replace(tmp_duckdb, bi_duckdb)
    return exported


def get_analyst_eligible_models(
    manifest_path: Path = DBT_MANIFEST,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
    allow_l4: bool = False,
) -> dict[str, set[str]]:
    """Resolve policy-eligible unit-record Silver & Snapshot models for the IR Analyst DuckDB snapshot."""
    gov = load_governance_manifest(
        repo_root=REPO_ROOT,
        manifest_path=manifest_path,
        analytics_dir=analytics_dir,
    )
    allowed_sens = load_classification_taxonomy(repo_root=REPO_ROOT).analyst_allowed_sensitivity_tags(
        include_highest=allow_l4
    )
    eligible: dict[str, set[str]] = {"main_snapshots": set(), "main_silver": set()}

    for spec in gov.models.values():
        if spec.resource_type == "snapshot" or spec.schema in {"snapshots", "main_snapshots"}:
            if spec.name == "snp_financial_aid_snapshots" and not allow_l4:
                continue
            if not spec.sensitivity_level or spec.sensitivity_level in allowed_sens:
                eligible["main_snapshots"].add(spec.name)
        elif spec.schema in {"main_silver", "main_silver_staging"} and spec.sensitivity_level in allowed_sens:
            eligible["main_silver"].add(spec.name)

    if not gov.manifest_loaded:
        eligible["main_snapshots"].add("snp_student_term_snapshots")
        if allow_l4:
            eligible["main_snapshots"].add("snp_financial_aid_snapshots")

    return eligible


def _analyst_excluded_columns(policy: dict[str, bool]) -> set[str]:
    """Compute column names excluded from Analyst unit-record tables under the active policy."""
    excluded = set(_FORBIDDEN_PLAINTEXT_SSN_COLS)
    if not policy.get("allow_student_names_and_contact", True):
        excluded.update(_NAME_CONTACT_COLS)
    if not policy.get("allow_birth_date", True):
        excluded.update(_DOB_COLS)
    if not policy.get("allow_ssn_hash_join_key", True):
        excluded.update(_SSN_HASH_COLS)
    return excluded


def _redaction_reason_for_column(col_name: str) -> tuple[str, str]:
    """Return `(policy_flag, human_reason)` explaining why `col_name` was excluded from Analyst snapshots."""
    low = col_name.strip().lower()
    if low in _FORBIDDEN_PLAINTEXT_SSN_COLS:
        return (
            "unconditional_plaintext_ssn_block",
            "Plaintext SSN is unconditionally excluded from interactive SQL/BI snapshots; use Dagster statutory exporters.",
        )
    if low in _NAME_CONTACT_COLS:
        return (
            "allow_student_names_and_contact",
            "Excluded by active AnalystAccessPolicy / Role identity_columns setting (surrogate_keys_only).",
        )
    if low in _DOB_COLS:
        return (
            "allow_birth_date",
            "Excluded by active AnalystAccessPolicy (allow_birth_date=false); use birth_year surrogate instead.",
        )
    if low in _SSN_HASH_COLS:
        return (
            "allow_ssn_hash_join_key",
            "Excluded by active AnalystAccessPolicy (allow_ssn_hash_join_key=false).",
        )
    return ("data_perimeter_policy", "Excluded by active EduOSS Data & Privacy Perimeter policy.")


def build_analyst_duckdb_snapshot(
    src_duckdb: Path = SRC_DUCKDB,
    analyst_duckdb: Path = ANALYST_DUCKDB,
    manifest_path: Path = DBT_MANIFEST,
    policy: dict[str, bool] | None = None,
) -> list[str]:
    """Export policy-scoped Silver & Snapshot unit-record tables into a read-only v1.4.0 DuckDB file."""
    pol = resolve_analyst_access_policy(policy)
    if not pol.get("enable_superset_analyst_db", True) or not src_duckdb.exists():
        return []

    eligible = get_analyst_eligible_models(
        manifest_path=manifest_path,
        allow_l4=bool(pol.get("allow_l4_restricted_tables", False)),
    )
    excluded_cols = _analyst_excluded_columns(pol)
    analyst_duckdb.parent.mkdir(parents=True, exist_ok=True)
    tmp_duckdb = analyst_duckdb.with_name(f"{analyst_duckdb.name}.tmp")
    if tmp_duckdb.exists():
        tmp_duckdb.unlink()

    exported: list[str] = []
    redacted_records: list[tuple[str, str, str, str, str]] = []
    conn = connect_duckdb(":memory:")
    try:
        conn.execute(f"ATTACH '{src_duckdb}' AS src (READ_ONLY)")
        conn.execute(f"ATTACH '{tmp_duckdb}' AS anl (STORAGE_VERSION 'v1.4.0')")

        def _copy_filtered_table(src_schema: str, dst_schema: str, tbl: str) -> None:
            cols_rows = conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_catalog = 'src' AND table_schema = ? AND table_name = ? "
                "ORDER BY ordinal_position",
                [src_schema, tbl],
            ).fetchall()
            kept_cols: list[str] = []
            for (raw_col,) in cols_rows:
                col_str = str(raw_col)
                if col_str.strip().lower() in excluded_cols:
                    flag_name, reason = _redaction_reason_for_column(col_str)
                    redacted_records.append((dst_schema, tbl, col_str, flag_name, reason))
                else:
                    kept_cols.append(f'"{col_str}"')
            if not kept_cols:
                return
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS anl.{dst_schema}")
            col_sql = ", ".join(kept_cols)
            conn.execute(
                f'CREATE OR REPLACE TABLE anl.{dst_schema}."{tbl}" '
                f'AS SELECT {col_sql} FROM src.{src_schema}."{tbl}"'
            )
            exported.append(f"{dst_schema}.{tbl}")

        # 1. Frozen Milestone Unit-Record Snapshots (census / midterm / eot)
        if pol.get("include_snapshots_schema", True):
            for snap_schema in ("snapshots", "main_snapshots"):
                snap_tables = conn.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_catalog = 'src' AND table_schema = ? ORDER BY table_name",
                    [snap_schema],
                ).fetchall()
                for (tbl_name,) in snap_tables:
                    t_str = str(tbl_name)
                    if t_str in eligible["main_snapshots"]:
                        _copy_filtered_table(snap_schema, "main_snapshots", t_str)

            has_cal = conn.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_catalog = 'src' AND table_schema = 'main_gold' AND table_name = 'dim_academic_calendar'"
            ).fetchone()
            if has_cal and has_cal[0] > 0:
                _copy_filtered_table("main_gold", "main_snapshots", "dim_academic_calendar")

            if "main_snapshots.snp_student_term_snapshots" in exported and "main_snapshots.dim_academic_calendar" in exported:
                conn.execute(
                    """
                    CREATE OR REPLACE VIEW anl.main_snapshots.v_student_term_milestones AS
                    WITH term_cal AS (
                        SELECT
                            term_code,
                            MAX(academic_year) AS academic_year,
                            MIN(CASE WHEN is_census_day THEN calendar_date END) AS census_date,
                            MIN(CASE WHEN is_midterm_day THEN calendar_date END) AS midterm_date,
                            MAX(CASE WHEN is_eot_day THEN calendar_date END) AS eot_date
                        FROM anl.main_snapshots.dim_academic_calendar
                        GROUP BY term_code
                    )
                    SELECT
                        s.*,
                        c.academic_year,
                        c.census_date,
                        c.midterm_date,
                        c.eot_date,
                        CASE
                            WHEN s.is_frozen THEN 'census'
                            WHEN s.dbt_valid_to IS NULL THEN 'eot'
                            ELSE 'midterm'
                        END AS snapshot_type
                    FROM anl.main_snapshots.snp_student_term_snapshots AS s
                    LEFT JOIN term_cal AS c
                        ON s.term_code = c.term_code
                    """
                )
                exported.append("main_snapshots.v_student_term_milestones")

        # 2. Overnight Current-State Operational Silver Unit Records (03:30 AM ET + Add/Drop deltas)
        if pol.get("include_silver_schema", True):
            for silver_src_schema in ("main_silver", "main_silver_staging"):
                silver_tables = conn.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_catalog = 'src' AND table_schema = ? ORDER BY table_name",
                    [silver_src_schema],
                ).fetchall()
                for (tbl_name,) in silver_tables:
                    t_str = str(tbl_name)
                    if t_str in eligible["main_silver"]:
                        _copy_filtered_table(silver_src_schema, "main_silver", t_str)

        # 3. Self-documenting PII exclusion catalog (`main_snapshots.v_policy_redacted_columns`)
        conn.execute("CREATE SCHEMA IF NOT EXISTS anl.main_snapshots")
        conn.execute(
            """
            CREATE OR REPLACE TABLE anl.main_snapshots._policy_redacted_columns_src (
                schema_name VARCHAR,
                table_name VARCHAR,
                column_name VARCHAR,
                policy_flag VARCHAR,
                exclusion_reason VARCHAR
            )
            """
        )
        if redacted_records:
            conn.executemany(
                "INSERT INTO anl.main_snapshots._policy_redacted_columns_src VALUES (?, ?, ?, ?, ?)",
                redacted_records,
            )
        conn.execute(
            """
            CREATE OR REPLACE VIEW anl.main_snapshots.v_policy_redacted_columns AS
            SELECT schema_name, table_name, column_name, policy_flag, exclusion_reason
            FROM anl.main_snapshots._policy_redacted_columns_src
            ORDER BY schema_name, table_name, column_name
            """
        )
        exported.append("main_snapshots.v_policy_redacted_columns")
    finally:
        conn.close()

    os.replace(tmp_duckdb, analyst_duckdb)
    return exported


DEFAULT_ML_EXPORTS_DIR = REPO_ROOT / "data" / "exports" / "ml"
DEFAULT_WORKSPACE_SQL_DIR = REPO_ROOT / "workspace" / "sql"
_EXPORT_TARGET_RE = re.compile(r"TO\s+'/exports/ml/([^']+\.parquet)'", re.IGNORECASE)


def discover_workspace_parquet_sql(
    *,
    sql_dir: Path = DEFAULT_WORKSPACE_SQL_DIR,
    schema_prefix: str = "main_silver.",
) -> tuple[Path, ...]:
    """Discover `workspace/sql/*_to_parquet.sql` scripts targeting a given DuckDB schema layer."""
    if not sql_dir.is_dir():
        return ()
    matched: list[Path] = []
    for candidate in sorted(sql_dir.glob("*_to_parquet.sql")):
        text = candidate.read_text(encoding="utf-8")
        if _EXPORT_TARGET_RE.search(text) and schema_prefix.lower() in text.lower():
            matched.append(candidate)
    return tuple(matched)


def materialize_workspace_sql_exports(
    *,
    sql_paths: Sequence[Path] | None = None,
    source_duckdb: Path = ANALYST_DUCKDB,
    exports_dir: Path = DEFAULT_ML_EXPORTS_DIR,
    schema_prefix: str = "main_silver.",
) -> list[Path]:
    """Execute canonical `workspace/sql/*_to_parquet.sql` scripts against a read-only DuckDB snapshot."""
    if not source_duckdb.is_file():
        return []
    scripts = (
        tuple(sql_paths)
        if sql_paths is not None
        else discover_workspace_parquet_sql(schema_prefix=schema_prefix)
    )
    if not scripts:
        return []
    exports_dir.mkdir(parents=True, exist_ok=True)
    export_prefix = f"{exports_dir.resolve().as_posix()}/"
    exported: list[Path] = []
    con = connect_duckdb(source_duckdb, read_only=True)
    try:
        for script_path in scripts:
            if not script_path.is_file():
                continue
            raw_sql = script_path.read_text(encoding="utf-8")
            targets = _EXPORT_TARGET_RE.findall(raw_sql)
            rewritten_sql = raw_sql.replace("/exports/ml/", export_prefix)
            con.execute(rewritten_sql)
            for rel_name in targets:
                out_file = exports_dir / rel_name
                if out_file.is_file() and out_file not in exported:
                    exported.append(out_file)
    finally:
        con.close()
    return sorted(exported)
