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
    """Parse a boolean environment variable flag with fallback to ``default``.

    Args:
        key: Environment variable name to inspect.
        default: Boolean value returned when ``key`` is unset or blank.

    Returns:
        Parsed boolean flag value.
    """
    raw = os.getenv(key, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def resolve_analyst_access_policy(env_overrides: dict[str, bool] | None = None) -> dict[str, bool]:
    """Resolve declarative IR Analyst unit-record data perimeter flags.

    Args:
        env_overrides: Optional explicit boolean overrides merged atop env defaults.

    Returns:
        Dictionary of resolved boolean perimeter policy flags for the Analyst role.
    """
    policy: dict[str, bool] = {
        # Control Superset Analyst database registration and eligible Medallion schemas.
        "enable_superset_analyst_db": _env_flag("EDUOSS_ANALYST_ENABLE_SUPERSET_DB", True),
        "include_snapshots_schema": _env_flag("EDUOSS_ANALYST_INCLUDE_SNAPSHOTS", True),
        "include_silver_schema": _env_flag("EDUOSS_ANALYST_INCLUDE_SILVER", True),
        "allow_student_names_and_contact": _env_flag("EDUOSS_ANALYST_ALLOW_NAMES_CONTACT", True),
        # Configure DOB, pseudonymous SSN hash, opt-in L4 tables, and CSV export rights.
        "allow_birth_date": _env_flag("EDUOSS_ANALYST_ALLOW_DOB", True),
        "allow_ssn_hash_join_key": _env_flag("EDUOSS_ANALYST_ALLOW_SSN_HASH", True),
        "allow_l4_restricted_tables": _env_flag("EDUOSS_ANALYST_ALLOW_L4", False),
        "allow_analyst_csv_export": _env_flag("EDUOSS_ANALYST_ALLOW_CSV", True),
    }
    # Apply explicit caller overrides on top of environment defaults.
    if env_overrides:
        policy.update(env_overrides)
    return policy


def load_column_governance_descriptions(
    catalog_path: Path = COLUMN_GOVERNANCE_CATALOG_PATH,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
) -> dict[str, str]:
    """Load canonical column descriptions from the governance manifest for Superset tooltips.

    Args:
        catalog_path: Path to the centralized YAML column governance catalog.
        analytics_dir: Path to the dbt ``university_analytics`` project directory.

    Returns:
        Mapping from column name to its canonical human-readable description.
    """
    gov = load_governance_manifest(
        repo_root=REPO_ROOT,
        analytics_dir=analytics_dir,
        # Force YAML-only resolution so tooltip sync works before dbt compile.
        catalog_path=catalog_path,
        prefer_manifest=False,
    )
    # Seed descriptions from dbt model columns first, then overlay centralized catalog entries.
    out: dict[str, str] = {}
    for mspec in gov.models.values():
        for cname, cspec in mspec.columns.items():
            # Preserve the first non-empty dbt column description encountered.
            if cspec.description and cname not in out:
                out[cname] = cspec.description
    # Overlay canonical column catalog descriptions so shared columns stay uniform.
    out.update(gov.column_descriptions)
    return out


def get_bi_eligible_models(
    manifest_path: Path = DBT_MANIFEST,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
) -> set[tuple[str, str]]:
    """Return ``(schema, table_name)`` pairs permitted for BI self-service.

    Args:
        manifest_path: Path to the compiled dbt ``manifest.json`` file.
        analytics_dir: Path to the dbt ``university_analytics`` project directory.

    Returns:
        Non-empty set of ``(schema, model_name)`` pairs allowed in the BI snapshot.
    """
    # Load unified governance metadata to determine model sensitivity classifications.
    gov = load_governance_manifest(
        repo_root=REPO_ROOT,
        manifest_path=manifest_path,
        analytics_dir=analytics_dir,
    )
    # Retrieve sensitivity tags permitted for BI consumption from taxonomy.
    allowed = load_classification_taxonomy(repo_root=REPO_ROOT).bi_allowed_sensitivity_tags()
    eligible: set[tuple[str, str]] = {
        (spec.schema, spec.name)
        # Restrict export candidates strictly to certified Gold and Semantic models.
        for spec in gov.filter_models(
            # Filter strictly to Gold/Semantic schemas and BI-safe sensitivity tiers.
            schemas=BI_SCHEMAS,
            sensitivities=allowed,
            resource_types=frozenset({"model"}),
        ).values()
    }
    # Fail closed if misconfigured metadata produces an empty BI allowlist.
    if not eligible:
        raise RuntimeError("No BI-eligible Gold or Semantic models found for BI export.")
    return eligible


def build_bi_duckdb_snapshot(
    src_duckdb: Path = SRC_DUCKDB,
    bi_duckdb: Path = BI_DUCKDB,
    manifest_path: Path = DBT_MANIFEST,
) -> list[str]:
    """Export strictly L1/L2 Gold and Semantic models into a v1.4.0 DuckDB file.

    Args:
        src_duckdb: Path to the full Dagster-managed source DuckDB warehouse.
        bi_duckdb: Destination path for the read-only BI DuckDB snapshot.
        manifest_path: Path to the compiled dbt ``manifest.json`` file.

    Returns:
        List of ``schema.table`` names materialized in the BI snapshot.
    """
    if not src_duckdb.exists():
        raise FileNotFoundError(f"Source warehouse not found: {src_duckdb}")

    # Resolve certified L1/L2 allowlist and prepare clean staging path for atomic swap.
    eligible = get_bi_eligible_models(manifest_path=manifest_path)
    bi_duckdb.parent.mkdir(parents=True, exist_ok=True)
    tmp_duckdb = bi_duckdb.with_name(f"{bi_duckdb.name}.tmp")
    # Remove any leftover staging file from an interrupted prior snapshot build.
    if tmp_duckdb.exists():
        tmp_duckdb.unlink()

    # Copy only allowlisted BI tables into a v1.4.0 DuckDB file readable by Superset.
    exported: list[str] = []
    conn = connect_duckdb(":memory:")
    try:
        # Attach source warehouse read-only and target staging DB with v1.4.0 format.
        conn.execute(f"ATTACH '{src_duckdb}' AS src (READ_ONLY)")
        conn.execute(f"ATTACH '{tmp_duckdb}' AS bi (STORAGE_VERSION 'v1.4.0')")
        for schema in BI_SCHEMAS:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS bi.{schema}")
            # Enumerate tables in the source BI schema in deterministic alphabetical order.
            tables = conn.execute(
                # Query DuckDB catalog tables inside the attached read-only source warehouse.
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_catalog = 'src' AND table_schema = ? "
                # Sort alphabetically so BI snapshot creation order stays deterministic.
                "ORDER BY table_name",
                [schema],
            ).fetchall()
            # Copy each allowlisted table verbatim while skipping restricted models.
            for (table_name,) in tables:
                if (schema, str(table_name)) not in eligible:
                    continue
                # Materialize certified table directly into the staging BI DuckDB file.
                conn.execute(
                    f"CREATE OR REPLACE TABLE bi.{schema}.{table_name} "
                    f"AS SELECT * FROM src.{schema}.{table_name}"
                )
                exported.append(f"{schema}.{table_name}")
    finally:
        # Always close DuckDB handle before replacing the destination snapshot file.
        conn.close()

    # Atomically promote the completed v1.4.0 staging file to the live BI snapshot path.
    os.replace(tmp_duckdb, bi_duckdb)
    return exported


def get_analyst_eligible_models(
    manifest_path: Path = DBT_MANIFEST,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
    allow_l4: bool = False,
) -> dict[str, set[str]]:
    """Resolve policy-eligible Silver and Snapshot models for the IR Analyst DuckDB.

    Args:
        manifest_path: Path to the compiled dbt ``manifest.json`` file.
        analytics_dir: Path to the dbt ``university_analytics`` project directory.
        allow_l4: Whether restricted L4 financial aid tables are permitted.

    Returns:
        Dictionary mapping ``main_snapshots`` and ``main_silver`` to eligible model sets.
    """
    # Load unified model governance metadata from manifest or YAML fallbacks.
    gov = load_governance_manifest(
        repo_root=REPO_ROOT,
        manifest_path=manifest_path,
        analytics_dir=analytics_dir,
    )
    # Resolve maximum sensitivity tier allowed for the Analyst snapshot.
    allowed_sens = load_classification_taxonomy(repo_root=REPO_ROOT).analyst_allowed_sensitivity_tags(
        include_highest=allow_l4
    )
    eligible: dict[str, set[str]] = {"main_snapshots": set(), "main_silver": set()}

    # Partition eligible unit-record tables into frozen snapshots vs. operational silver.
    for spec in gov.models.values():
        if spec.resource_type == "snapshot" or spec.schema in {"snapshots", "main_snapshots"}:
            # Exclude L4 financial aid snapshots unless explicitly opted in by policy.
            if spec.name == "snp_financial_aid_snapshots" and not allow_l4:
                continue
            # Admit snapshots whose sensitivity is unset or within the active tier allowlist.
            if not spec.sensitivity_level or spec.sensitivity_level in allowed_sens:
                eligible["main_snapshots"].add(spec.name)
        elif spec.schema in {"main_silver", "main_silver_staging"} and spec.sensitivity_level in allowed_sens:
            # Include conformed Silver unit-record tables within allowed sensitivity tiers.
            eligible["main_silver"].add(spec.name)

    # Seed baseline snapshot names when compiled manifest.json is not yet present.
    if not gov.manifest_loaded:
        eligible["main_snapshots"].add("snp_student_term_snapshots")
        if allow_l4:
            eligible["main_snapshots"].add("snp_financial_aid_snapshots")

    # Return schema-grouped eligible model sets for Analyst DuckDB projection.
    return eligible


def _analyst_excluded_columns(policy: dict[str, bool]) -> set[str]:
    """Compute column names excluded from Analyst unit-record tables under policy.

    Args:
        policy: Resolved Analyst perimeter boolean policy flags.

    Returns:
        Lowercase set of column names to strip from Analyst table projections.
    """
    excluded = set(_FORBIDDEN_PLAINTEXT_SSN_COLS)
    if not policy.get("allow_student_names_and_contact", True):
        excluded.update(_NAME_CONTACT_COLS)
    # Optionally strip birth dates when disallowed by the institutional access policy.
    if not policy.get("allow_birth_date", True):
        excluded.update(_DOB_COLS)
    # Optionally strip pseudonymous SSN join keys when disabled by policy.
    if not policy.get("allow_ssn_hash_join_key", True):
        excluded.update(_SSN_HASH_COLS)
    return excluded


def _redaction_reason_for_column(col_name: str) -> tuple[str, str]:
    """Return policy flag and human explanation for excluding ``col_name``.

    Args:
        col_name: Candidate column name removed by the Analyst perimeter policy.

    Returns:
        Tuple of ``(policy_flag, human_reason)`` recorded in the redaction catalog.
    """
    low = col_name.strip().lower()
    if low in _FORBIDDEN_PLAINTEXT_SSN_COLS:
        # Unconditionally block plaintext SSN regardless of any operator policy toggle.
        return (
            "unconditional_plaintext_ssn_block",
            "Plaintext SSN is unconditionally excluded from interactive SQL/BI snapshots; use Dagster statutory exporters.",
        )
    # Explain direct student name/contact redaction under surrogate-key-only policy.
    if low in _NAME_CONTACT_COLS:
        return (
            "allow_student_names_and_contact",
            "Excluded by active AnalystAccessPolicy / Role identity_columns setting (surrogate_keys_only).",
        )
    # Explain birth date redaction and point analysts toward the birth_year surrogate.
    if low in _DOB_COLS:
        return (
            "allow_birth_date",
            "Excluded by active AnalystAccessPolicy (allow_birth_date=false); use birth_year surrogate instead.",
        )
    # Explain pseudonymous SSN hash join-key redaction when disabled by policy.
    if low in _SSN_HASH_COLS:
        return (
            "allow_ssn_hash_join_key",
            "Excluded by active AnalystAccessPolicy (allow_ssn_hash_join_key=false).",
        )
    # Fall back to a generic perimeter attribution for any other excluded column.
    return ("data_perimeter_policy", "Excluded by active EduOSS Data & Privacy Perimeter policy.")


def build_analyst_duckdb_snapshot(
    src_duckdb: Path = SRC_DUCKDB,
    analyst_duckdb: Path = ANALYST_DUCKDB,
    manifest_path: Path = DBT_MANIFEST,
    policy: dict[str, bool] | None = None,
) -> list[str]:
    """Export policy-scoped Silver and Snapshot tables into a v1.4.0 DuckDB file.

    Args:
        src_duckdb: Path to the full Dagster-managed source DuckDB warehouse.
        analyst_duckdb: Destination path for the read-only Analyst DuckDB snapshot.
        manifest_path: Path to the compiled dbt ``manifest.json`` file.
        policy: Optional perimeter policy overrides; defaults to env resolution.

    Returns:
        List of ``schema.table`` and view names materialized in the snapshot.
    """
    pol = resolve_analyst_access_policy(policy)
    if not pol.get("enable_superset_analyst_db", True) or not src_duckdb.exists():
        return []

    # Resolve eligible tables, stripped PII columns, and temporary staging file path.
    eligible = get_analyst_eligible_models(
        manifest_path=manifest_path,
        allow_l4=bool(pol.get("allow_l4_restricted_tables", False)),
    )
    excluded_cols = _analyst_excluded_columns(pol)
    # Ensure destination parent exists and clear any stale partial staging file.
    analyst_duckdb.parent.mkdir(parents=True, exist_ok=True)
    tmp_duckdb = analyst_duckdb.with_name(f"{analyst_duckdb.name}.tmp")
    if tmp_duckdb.exists():
        tmp_duckdb.unlink()

    # Open in-memory DuckDB coordinator to copy filtered tables and log redactions.
    exported: list[str] = []
    redacted_records: list[tuple[str, str, str, str, str]] = []
    conn = connect_duckdb(":memory:")
    try:
        # Attach unified source warehouse read-only and v1.4.0 Analyst staging file.
        conn.execute(f"ATTACH '{src_duckdb}' AS src (READ_ONLY)")
        conn.execute(f"ATTACH '{tmp_duckdb}' AS anl (STORAGE_VERSION 'v1.4.0')")

        def _copy_filtered_table(src_schema: str, dst_schema: str, tbl: str) -> None:
            """Copy a source table into the Analyst snapshot with policy-excluded PII columns stripped.

            Args:
                src_schema: Source schema name in the attached warehouse database.
                dst_schema: Destination schema name in the Analyst snapshot.
                tbl: Table name to project and copy.
            """
            # Enumerate source columns in physical ordinal order from DuckDB metadata.
            cols_rows = conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_catalog = 'src' AND table_schema = ? AND table_name = ? "
                # Preserve exact column order from the source warehouse table.
                "ORDER BY ordinal_position",
                [src_schema, tbl],
            ).fetchall()
            # Partition columns into retained projections vs. audited policy redactions.
            kept_cols: list[str] = []
            for (raw_col,) in cols_rows:
                col_str = str(raw_col)
                if col_str.strip().lower() in excluded_cols:
                    # Record exact policy flag and rationale for the redaction catalog view.
                    flag_name, reason = _redaction_reason_for_column(col_str)
                    redacted_records.append((dst_schema, tbl, col_str, flag_name, reason))
                else:
                    kept_cols.append(f'"{col_str}"')
            # Skip table materialization if every column was stripped by policy.
            if not kept_cols:
                return
            # Create destination schema and materialize projected table into staging snapshot.
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS anl.{dst_schema}")
            col_sql = ", ".join(kept_cols)
            # Materialize filtered column projection into the Analyst DuckDB file.
            conn.execute(
                f'CREATE OR REPLACE TABLE anl.{dst_schema}."{tbl}" '
                f'AS SELECT {col_sql} FROM src.{src_schema}."{tbl}"'
            )
            exported.append(f"{dst_schema}.{tbl}")

        # 1. Frozen Milestone Unit-Record Snapshots (census / midterm / eot)
        if pol.get("include_snapshots_schema", True):
            for snap_schema in ("snapshots", "main_snapshots"):
                # Discover physical snapshot tables under either dbt snapshot schema name.
                snap_tables = conn.execute(
                    # Filter source catalog tables to the active dbt snapshot schema.
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_catalog = 'src' AND table_schema = ? ORDER BY table_name",
                    [snap_schema],
                ).fetchall()
                # Copy allowlisted snapshot tables with PII column exclusions applied.
                for (tbl_name,) in snap_tables:
                    t_str = str(tbl_name)
                    if t_str in eligible["main_snapshots"]:
                        _copy_filtered_table(snap_schema, "main_snapshots", t_str)

            # Copy dim_academic_calendar to derive census/midterm/eot milestone dates.
            has_cal = conn.execute(
                # Verify `dim_academic_calendar` exists before projecting it into snapshots.
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_catalog = 'src' AND table_schema = 'main_gold' AND table_name = 'dim_academic_calendar'"
            ).fetchone()
            # Copy the academic calendar spine when present in the source warehouse.
            if has_cal and has_cal[0] > 0:
                _copy_filtered_table("main_gold", "main_snapshots", "dim_academic_calendar")

            # Materialize convenience view joining student snapshots to academic calendar dates.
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
                # Record the synthesized milestone view in the exported object manifest.
                exported.append("main_snapshots.v_student_term_milestones")

        # 2. Overnight Current-State Operational Silver Unit Records (03:30 AM ET + Add/Drop deltas)
        if pol.get("include_silver_schema", True):
            for silver_src_schema in ("main_silver", "main_silver_staging"):
                # Discover conformed Silver unit-record tables in alphabetical order.
                silver_tables = conn.execute(
                    # Inspect the attached source catalog for conformed Silver tables.
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_catalog = 'src' AND table_schema = ? ORDER BY table_name",
                    [silver_src_schema],
                ).fetchall()
                # Copy allowlisted Silver tables with policy-enforced column stripping.
                for (tbl_name,) in silver_tables:
                    t_str = str(tbl_name)
                    if t_str in eligible["main_silver"]:
                        _copy_filtered_table(silver_src_schema, "main_silver", t_str)

        # 3. Self-documenting PII exclusion catalog (`main_snapshots.v_policy_redacted_columns`)
        conn.execute("CREATE SCHEMA IF NOT EXISTS anl.main_snapshots")
        # Create backing table storing every policy-redacted column and rationale.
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
        # Populate the redaction catalog when one or more columns were stripped.
        if redacted_records:
            conn.executemany(
                "INSERT INTO anl.main_snapshots._policy_redacted_columns_src VALUES (?, ?, ?, ?, ?)",
                redacted_records,
            )
        # Expose a deterministically ordered public view for analyst self-service discovery.
        conn.execute(
            """
            CREATE OR REPLACE VIEW anl.main_snapshots.v_policy_redacted_columns AS
            SELECT schema_name, table_name, column_name, policy_flag, exclusion_reason
            FROM anl.main_snapshots._policy_redacted_columns_src
            ORDER BY schema_name, table_name, column_name
            """
        )
        # Register the redaction catalog view in the returned exported object list.
        exported.append("main_snapshots.v_policy_redacted_columns")
    finally:
        # Always close DuckDB coordinator connection before atomic file replacement.
        conn.close()

    # Atomically replace live Analyst DuckDB snapshot once all tables are written.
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
    """Discover ``workspace/sql/*_to_parquet.sql`` scripts for a DuckDB schema layer.

    Args:
        sql_dir: Directory containing workspace DuckDB-to-Parquet SQL scripts.
        schema_prefix: Required schema prefix filter matched in SQL script text.

    Returns:
        Sorted tuple of matching ``*_to_parquet.sql`` file paths.
    """
    if not sql_dir.is_dir():
        return ()
    # Collect SQL scripts that define a Parquet export target and reference schema_prefix.
    matched: list[Path] = []
    for candidate in sorted(sql_dir.glob("*_to_parquet.sql")):
        # Read script text to verify both export destination and schema filter match.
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
    """Execute ``workspace/sql/*_to_parquet.sql`` scripts against a read-only DuckDB.

    Args:
        sql_paths: Optional explicit SQL export scripts; discovered when omitted.
        source_duckdb: Path to the read-only source DuckDB snapshot.
        exports_dir: Host directory substituted for container ``/exports/ml/`` paths.
        schema_prefix: Schema prefix filter used during automatic script discovery.

    Returns:
        Sorted list of materialized Parquet output file paths.
    """
    if not source_duckdb.is_file():
        return []
    # Resolve explicit script list or auto-discover matching workspace Parquet scripts.
    scripts = (
        tuple(sql_paths)
        if sql_paths is not None
        else discover_workspace_parquet_sql(schema_prefix=schema_prefix)
    )
    # Exit early when no matching workspace Parquet SQL recipes exist.
    if not scripts:
        return []
    # Prepare destination directory and connect read-only to the source DuckDB snapshot.
    exports_dir.mkdir(parents=True, exist_ok=True)
    export_prefix = f"{exports_dir.resolve().as_posix()}/"
    exported: list[Path] = []
    # Open read-only DuckDB connection and execute each discovered export script.
    con = connect_duckdb(source_duckdb, read_only=True)
    try:
        for script_path in scripts:
            # Skip missing paths while rewriting container export paths to host directory.
            if not script_path.is_file():
                continue
            # Read SQL text and capture relative Parquet output filenames.
            raw_sql = script_path.read_text(encoding="utf-8")
            targets = _EXPORT_TARGET_RE.findall(raw_sql)
            rewritten_sql = raw_sql.replace("/exports/ml/", export_prefix)
            # Execute export COPY query and track every verified output Parquet file.
            con.execute(rewritten_sql)
            for rel_name in targets:
                # Append newly materialized Parquet file paths once verified on disk.
                out_file = exports_dir / rel_name
                if out_file.is_file() and out_file not in exported:
                    exported.append(out_file)
    finally:
        # Ensure read-only DuckDB connection closes cleanly even on query errors.
        con.close()
    return sorted(exported)
