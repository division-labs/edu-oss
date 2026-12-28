"""Read-only v1.4.0 DuckDB BI and IR Analyst snapshot builders backed by `scripts/governance_manifest.py`."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.governance_manifest import (
    ANALYST_ALLOWED_SENSITIVITY,
    BI_ALLOWED_SENSITIVITY,
    DEFAULT_COLUMN_CATALOG_REL,
    load_governance_manifest,
)
from scripts.runtime_env import resolve_blueprint_path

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
    """Parse a boolean environment variable with a caller-supplied default.

    Args:
        key: Environment variable name to inspect.
        default: Boolean fallback used when the variable is unset or empty.

    Returns:
        ``True`` if the value matches a truthy token, otherwise ``False``.
    """
    # Normalize whitespace/case and return the default when the variable is blank.
    raw = os.getenv(key, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def resolve_analyst_access_policy(env_overrides: dict[str, bool] | None = None) -> dict[str, bool]:
    """Resolve declarative IR Analyst unit-record data perimeter flags.

    Args:
        env_overrides: Optional dictionary of explicit policy flag overrides for
            tests or caller-controlled runs.

    Returns:
        Dictionary mapping IR Analyst policy keys to effective boolean values.
    """
    # Read baseline Superset analyst DB, schema, PII column, and CSV export toggles.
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
    """Load canonical column descriptions for Superset dataset UI tooltips.

    Args:
        catalog_path: Path to ``column_governance_catalog.yml``.
        analytics_dir: Path to the dbt ``university_analytics`` project directory.

    Returns:
        Mapping of lowercase column names to steward descriptions.
    """
    # Load unified governance manifest from dbt YAML contracts and column catalog.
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
    """Return ``(schema, table_name)`` pairs strictly in ``L1_Public`` or ``L2_Internal``.

    Args:
        manifest_path: Path to compiled dbt ``manifest.json``.
        analytics_dir: Path to the dbt ``university_analytics`` project directory.

    Returns:
        Non-empty set of ``(schema, table_name)`` tuples eligible for BI export.

    Raises:
        RuntimeError: If no ``L1_Public`` or ``L2_Internal`` BI models are discovered.
    """
    # Load governance manifest preferring compiled dbt manifest metadata when present.
    gov = load_governance_manifest(
        repo_root=REPO_ROOT,
        manifest_path=manifest_path,
        analytics_dir=analytics_dir,
    )
    # Filter exclusively to certified BI schemas and L1_Public/L2_Internal models.
    eligible: set[tuple[str, str]] = {
        (spec.schema, spec.name)
        # Restrict export candidates strictly to certified Gold and Semantic models.
        for spec in gov.filter_models(
            schemas=BI_SCHEMAS,
            sensitivities=BI_ALLOWED_SENSITIVITY,
            # Exclude snapshots and sources so only certified BI tables enter Superset.
            resource_types=frozenset({"model"}),
        ).values()
    }
    # Fail closed if misconfigured metadata produces an empty BI allowlist.
    if not eligible:
        raise RuntimeError("No L1_Public/L2_Internal Gold or Semantic models found for BI export.")
    return eligible


def build_bi_duckdb_snapshot(
    src_duckdb: Path = SRC_DUCKDB,
    bi_duckdb: Path = BI_DUCKDB,
    manifest_path: Path = DBT_MANIFEST,
) -> list[str]:
    """Export strictly ``L1_Public``/``L2_Internal`` Gold and Semantic models to DuckDB.

    Writes to a temporary v1.4.0 storage file and atomically swaps it into place so
    Superset and EduAI never observe a partially written database.

    Args:
        src_duckdb: Path to the source unified DuckDB warehouse file.
        bi_duckdb: Destination path for the read-only BI DuckDB snapshot.
        manifest_path: Path to compiled dbt ``manifest.json``.

    Returns:
        List of exported ``schema.table`` names written into ``bi_duckdb``.

    Raises:
        FileNotFoundError: If ``src_duckdb`` does not exist on disk.
    """
    # Abort early if the upstream unified warehouse has not been materialized yet.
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
    conn = duckdb.connect(":memory:")
    try:
        # Attach source warehouse read-only and target staging DB with v1.4.0 format.
        conn.execute(f"ATTACH '{src_duckdb}' AS src (READ_ONLY)")
        conn.execute(f"ATTACH '{tmp_duckdb}' AS bi (STORAGE_VERSION 'v1.4.0')")
        for schema in BI_SCHEMAS:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS bi.{schema}")
            # Enumerate tables in the source BI schema in deterministic alphabetical order.
            tables = conn.execute(
                "SELECT table_name FROM information_schema.tables "
                # Filter catalog query to the attached source warehouse and current BI schema.
                "WHERE table_catalog = 'src' AND table_schema = ? "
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
    """Resolve policy-eligible unit-record Silver and Snapshot models for IR Analysts.

    Args:
        manifest_path: Path to compiled dbt ``manifest.json``.
        analytics_dir: Path to the dbt ``university_analytics`` project directory.
        allow_l4: Whether ``L4_Restricted`` models and financial aid snapshots are included.

    Returns:
        Dictionary with ``main_snapshots`` and ``main_silver`` sets of eligible table names.
    """
    # Load unified governance manifest and compute effective sensitivity allowlist.
    gov = load_governance_manifest(
        repo_root=REPO_ROOT,
        manifest_path=manifest_path,
        analytics_dir=analytics_dir,
    )
    # Expand allowed sensitivities to include L4_Restricted only when opted in.
    allowed_sens = ANALYST_ALLOWED_SENSITIVITY | {"L4_Restricted"} if allow_l4 else ANALYST_ALLOWED_SENSITIVITY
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
    """Compute column names stripped from Analyst unit-record tables under policy.

    Args:
        policy: Effective IR Analyst access policy dictionary.

    Returns:
        Set of lowercase column names excluded during Analyst snapshot projection.
    """
    # Always strip plaintext SSN columns regardless of operator toggle settings.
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
    """Return ``(policy_flag, human_reason)`` explaining why ``col_name`` was excluded.

    Args:
        col_name: Physical column name redacted during Analyst snapshot projection.

    Returns:
        Two-tuple of ``(policy_flag, human_reason)`` recorded in the redaction view.
    """
    # Normalize column identifier for case-insensitive matching against PII categories.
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
    """Export policy-scoped L1-L3 Silver and Snapshot unit-record tables to DuckDB.

    Args:
        src_duckdb: Path to the source unified DuckDB warehouse file.
        analyst_duckdb: Destination path for the read-only IR Analyst DuckDB snapshot.
        manifest_path: Path to compiled dbt ``manifest.json``.
        policy: Optional policy overrides passed to ``resolve_analyst_access_policy``.

    Returns:
        List of exported ``schema.table`` and view identifiers in ``analyst_duckdb``.
    """
    # Return early when Analyst DB export is disabled or source warehouse is absent.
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
    conn = duckdb.connect(":memory:")
    try:
        # Attach unified source warehouse read-only and v1.4.0 Analyst staging file.
        conn.execute(f"ATTACH '{src_duckdb}' AS src (READ_ONLY)")
        conn.execute(f"ATTACH '{tmp_duckdb}' AS anl (STORAGE_VERSION 'v1.4.0')")

        def _copy_filtered_table(src_schema: str, dst_schema: str, tbl: str) -> None:
            """Project a single source table into the Analyst snapshot without excluded columns.

            Args:
                src_schema: Source schema name in the unified warehouse.
                dst_schema: Destination schema name in the Analyst snapshot.
                tbl: Physical table name to project and copy.
            """
            # Inspect source column catalog in ordinal order to enforce column-level masking.
            cols_rows = conn.execute(
                "SELECT column_name FROM information_schema.columns "
                # Filter column metadata to the current source schema and table.
                "WHERE table_catalog = 'src' AND table_schema = ? AND table_name = ? "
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
                    "SELECT table_name FROM information_schema.tables "
                    # Query snapshot tables in alphabetical order for deterministic output.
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
                "SELECT COUNT(*) FROM information_schema.tables "
                # Check whether Gold academic calendar exists in the source warehouse.
                "WHERE table_catalog = 'src' AND table_schema = 'main_gold' AND table_name = 'dim_academic_calendar'"
            ).fetchone()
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
                    "SELECT table_name FROM information_schema.tables "
                    # Restrict catalog scan to the active source Silver schema.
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
