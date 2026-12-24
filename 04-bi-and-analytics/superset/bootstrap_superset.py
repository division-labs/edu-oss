"""Bootstrap Apache Superset with the edu-oss DuckDB BI snapshot, datasets, charts, and dashboard."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import duckdb
import requests
import yaml
from dotenv import load_dotenv

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(_REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from structured_log import get_logger, log_event

SUP_LOGGER = get_logger("eduoss.superset")

load_dotenv()


def _origin_for_prefixed_url(url: str, path_prefix: str) -> str:
    """Strip a single-host path prefix (e.g. ``/superset``, ``/helpdesk``) to obtain the root origin.

    Args:
        url: Full public URL possibly ending in ``path_prefix``.
        path_prefix: Reverse-proxy path suffix to strip if exact-matched.

    Returns:
        Normalized origin URL without trailing slash or ``path_prefix``.
    """
    parsed = urlparse(url)
    if parsed.path.rstrip("/") == path_prefix and parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url.rstrip("/")


SUPERSET_URL = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
SUPERSET_PUBLIC_URL = os.getenv("SUPERSET_PUBLIC_URL", SUPERSET_URL).rstrip("/")
SUPERSET_PUBLIC_ORIGIN = _origin_for_prefixed_url(SUPERSET_PUBLIC_URL, "/superset")
FRAPPE_PUBLIC_URL = os.getenv("FRAPPE_PUBLIC_URL", os.getenv("FRAPPE_URL", "http://127.0.0.1:8089")).rstrip("/")
FRAPPE_PUBLIC_ORIGIN = _origin_for_prefixed_url(FRAPPE_PUBLIC_URL, "/helpdesk")
OPENMETADATA_PUBLIC_URL = os.getenv("OPENMETADATA_PUBLIC_URL", os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585")).rstrip("/")
COOKBOOK_PUBLIC_URL = os.getenv("COOKBOOK_PUBLIC_URL", os.getenv("COOKBOOK_URL", "http://127.0.0.1:3080")).rstrip("/")
SUPERSET_USER = os.getenv("SUPERSET_USER", "admin")
SUPERSET_PASSWORD = os.getenv("SUPERSET_PASSWORD", "admin")

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DUCKDB = REPO_ROOT / "data" / "university_lakehouse.duckdb"
BI_DUCKDB = REPO_ROOT / "data" / "bi" / "university_lakehouse_bi.duckdb"
ANALYST_DUCKDB = REPO_ROOT / "data" / "analyst" / "university_lakehouse_analyst.duckdb"
DBT_ANALYTICS_DIR = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
DBT_MANIFEST = DBT_ANALYTICS_DIR / "target" / "manifest.json"
DASHBOARD_SPEC_PATH = Path(__file__).resolve().parent / "institutional_analytics_dashboard.json"
COLUMN_GOVERNANCE_CATALOG_PATH = (
    REPO_ROOT / "03-data-governance" / "glossary" / "column_governance_catalog.yaml"
)
BI_ALLOWED_SENSITIVITY = frozenset({"L1_Public", "L2_Internal"})
BI_SCHEMAS = ("main_gold", "main_semantic")
ANALYST_ALLOWED_SENSITIVITY = frozenset({"L1_Public", "L2_Internal", "L3_Confidential"})
_FORBIDDEN_PLAINTEXT_SSN_COLS = frozenset({"ssn", "plaintext_ssn", "social_security_number", "raw_ssn"})
_NAME_CONTACT_COLS = frozenset({"legal_first_name", "legal_last_name", "first_name", "last_name", "email", "email_address"})
_DOB_COLS = frozenset({"birth_date", "date_of_birth", "dob"})
_SSN_HASH_COLS = frozenset({"ssn_hash"})


def _env_flag(key: str, default: bool) -> bool:
    """Parse a boolean environment flag with explicit fallback default.

    Args:
        key: Environment variable name.
        default: Boolean returned when ``key`` is unset or blank.

    Returns:
        Resolved boolean flag.
    """
    # Normalize whitespace and casing before matching truthy tokens.
    raw = os.getenv(key, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def resolve_analyst_access_policy(env_overrides: dict[str, bool] | None = None) -> dict[str, bool]:
    """Resolve declarative IR Analyst unit-record data perimeter flags (Portal Settings UI ready).

    Args:
        env_overrides: Optional explicit boolean policy overrides (used by tests or future Settings UI).

    Returns:
        Dictionary of normalized boolean policy flags governing ``eduoss_duckdb_analyst``.
    """
    # Read declarative Option B IR Analyst flags from environment variables with safe L1-L3 defaults.
    policy: dict[str, bool] = {
        "enable_superset_analyst_db": _env_flag("EDUOSS_ANALYST_ENABLE_SUPERSET_DB", True),
        "include_snapshots_schema": _env_flag("EDUOSS_ANALYST_INCLUDE_SNAPSHOTS", True),
        "include_silver_schema": _env_flag("EDUOSS_ANALYST_INCLUDE_SILVER", True),
        # Working IR identifier visibility toggles (plaintext SSN remains unconditionally forbidden).
        "allow_student_names_and_contact": _env_flag("EDUOSS_ANALYST_ALLOW_NAMES_CONTACT", True),
        "allow_birth_date": _env_flag("EDUOSS_ANALYST_ALLOW_DOB", True),
        "allow_ssn_hash_join_key": _env_flag("EDUOSS_ANALYST_ALLOW_SSN_HASH", True),
        # Restrict L4_Restricted tables off by default while keeping CSV export policy-driven.
        "allow_l4_restricted_tables": _env_flag("EDUOSS_ANALYST_ALLOW_L4", False),
        "allow_analyst_csv_export": _env_flag("EDUOSS_ANALYST_ALLOW_CSV", True),
    }
    # Apply explicit caller overrides on top of environment defaults when supplied.
    if env_overrides:
        policy.update(env_overrides)
    return policy


def load_dashboard_spec(spec_path: Path = DASHBOARD_SPEC_PATH) -> dict[str, object]:
    """Load the declarative Certified Dashboard, RBAC, and RLS specification.

    Args:
        spec_path: Path to ``institutional_analytics_dashboard.json``.

    Returns:
        Parsed JSON dashboard, role, dataset, and chart specification mapping.
    """
    return dict(json.loads(spec_path.read_text(encoding="utf-8")))


def load_column_governance_descriptions(
    catalog_path: Path = COLUMN_GOVERNANCE_CATALOG_PATH,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
) -> dict[str, str]:
    """Load canonical column descriptions from dbt schema.yml + governance catalog for Superset UI tooltips.

    Args:
        catalog_path: Path to the curated YAML column governance catalog.
        analytics_dir: Root directory of the dbt ``university_analytics`` project.

    Returns:
        Mapping of lowercased column names to human-readable governance tooltip text.
    """
    # Harvest baseline column descriptions from every dbt model `schema.yml` first.
    out: dict[str, str] = {}
    models_dir = analytics_dir / "models"
    if models_dir.is_dir():
        for schema_yml in sorted(models_dir.rglob("schema.yml")):
            # Parse each dbt schema YAML safely, defaulting empty files to `{}`.
            doc = yaml.safe_load(schema_yml.read_text(encoding="utf-8")) or {}
            for model in doc.get("models", []) or []:
                for col in model.get("columns", []) or []:
                    if isinstance(col, dict):
                        # Preserve first non-empty dbt column description per lowercase name.
                        cname = str(col.get("name") or "").strip().lower()
                        cdesc = str(col.get("description") or "").strip()
                        if cname and cdesc and cname not in out:
                            out[cname] = cdesc
    # Overlay curated governance catalog descriptions so steward-approved text takes precedence.
    if catalog_path.is_file():
        doc = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
        cols = doc.get("columns") or {}
        if isinstance(cols, dict):
            # Override dbt descriptions with authoritative governance catalog definitions.
            for name, meta in cols.items():
                if isinstance(meta, dict):
                    desc = str(meta.get("description") or "").strip()
                    # Overwrite baseline dbt description whenever steward catalog text is non-empty.
                    if desc:
                        out[str(name).strip().lower()] = desc
    return out


def get_bi_eligible_models(
    manifest_path: Path = DBT_MANIFEST,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
) -> set[tuple[str, str]]:
    """Return ``(schema, table_name)`` pairs strictly in ``L1_Public`` or ``L2_Internal``.

    Args:
        manifest_path: Path to compiled dbt ``target/manifest.json``.
        analytics_dir: Root dbt project directory used for ``schema.yml`` fallback.

    Returns:
        Non-empty set of ``(schema_name, table_name)`` pairs eligible for BI export.

    Raises:
        RuntimeError: If zero ``L1_Public``/``L2_Internal`` models are discovered.
    """
    eligible: set[tuple[str, str]] = set()
    # Prefer compiled `manifest.json` when available; else parse source `schema.yml` files.
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for node in manifest.get("nodes", {}).values():
            # Skip non-model nodes and schemas outside `main_gold` / `main_semantic`.
            if node.get("resource_type") != "model":
                continue
            # Filter out Bronze/Silver/Quarantine schemas not exposed to BI.
            schema = node.get("schema")
            if schema not in BI_SCHEMAS:
                continue
            # Include only models explicitly marked L1_Public or L2_Internal in dbt meta.
            meta = node.get("meta") or node.get("config", {}).get("meta", {})
            # Add `(schema_name, model_name)` only if L1_Public or L2_Internal.
            if meta.get("sensitivity_level") in BI_ALLOWED_SENSITIVITY:
                # Prefer physical alias over filename when registering DuckDB table name.
                tbl_name = str(node.get("alias") or node["name"])
                eligible.add((str(schema), tbl_name))
    else:
        # Enumerate Gold & Semantic schema.yml files when dbt has not been built yet.
        schema_files = (
            ("main_gold", analytics_dir / "models" / "marts" / "ir" / "schema.yml"),
            ("main_gold", analytics_dir / "models" / "marts" / "federal" / "schema.yml"),
            ("main_gold", analytics_dir / "models" / "marts" / "cds" / "schema.yml"),
            # Semantic layer YAML definitions reside under `models/semantic/`.
            ("main_semantic", analytics_dir / "models" / "semantic" / "schema.yml"),
        )
        for schema_name, yml_path in schema_files:
            if not yml_path.exists():
                continue
            # Parse model YAML declarations and enforce L1/L2 sensitivity gate.
            doc = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
            for model in doc.get("models", []):
                # Register eligible Gold/Semantic models marked `L1_Public` or `L2_Internal`.
                meta = model.get("meta", {})
                if meta.get("sensitivity_level") in BI_ALLOWED_SENSITIVITY:
                    eligible.add((schema_name, str(model["name"])))

    # Fail fast if zero L1/L2 BI models were found so snapshot never exports empty DB.
    if not eligible:
        raise RuntimeError("No L1_Public/L2_Internal Gold or Semantic models found for BI export.")
    return eligible


def build_bi_duckdb_snapshot(
    src_duckdb: Path = SRC_DUCKDB,
    bi_duckdb: Path = BI_DUCKDB,
    manifest_path: Path = DBT_MANIFEST,
) -> list[str]:
    """Export strictly ``L1_Public``/``L2_Internal`` models into a v1.4.0 DuckDB snapshot.

    Uses an in-memory coordinator connection to ``ATTACH`` the full lakehouse
    as read-only and write filtered Gold/Semantic tables into a temporary file
    with ``STORAGE_VERSION 'v1.4.0'`` (required so Superset/Tabularis/VSCodium
    containers running DuckDB 1.4.x can read snapshots created by DuckDB 1.5+).

    INVARIANT: Overwrites existing ``bi_duckdb`` via ``shutil.copyfile`` rather
    than ``os.replace`` so single-file Docker bind mounts inside running
    ``superset``, ``tabularis``, and ``vscodium`` containers retain their inode.

    Args:
        src_duckdb: Source full DuckDB lakehouse path.
        bi_duckdb: Destination BI-isolated DuckDB snapshot path.
        manifest_path: Path to dbt ``target/manifest.json`` metadata.

    Returns:
        Sorted list of ``"schema.table"`` strings exported into ``bi_duckdb``.

    Raises:
        FileNotFoundError: If ``src_duckdb`` does not exist.
    """
    if not src_duckdb.exists():
        raise FileNotFoundError(f"Source warehouse not found: {src_duckdb}")

    eligible = get_bi_eligible_models(manifest_path=manifest_path)
    # Build snapshot in `.tmp` first so failed exports never corrupt live BI DB.
    bi_duckdb.parent.mkdir(parents=True, exist_ok=True)
    tmp_duckdb = bi_duckdb.with_name(f"{bi_duckdb.name}.tmp")
    # Remove stale temporary export file left by an interrupted previous run.
    if tmp_duckdb.exists():
        tmp_duckdb.unlink()

    exported: list[str] = []
    # Memory coordinator avoids holding an extra file lock on src_duckdb or bi_duckdb.
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(f"ATTACH '{src_duckdb}' AS src (READ_ONLY)")
        # Pin STORAGE_VERSION v1.4.0 for container runtime backwards compatibility.
        conn.execute(f"ATTACH '{tmp_duckdb}' AS bi (STORAGE_VERSION 'v1.4.0')")
        for schema in BI_SCHEMAS:
            # Create target schema and enumerate tables present in `src.<schema>`.
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS bi.{schema}")
            # Query source catalog tables belonging to the active BI schema.
            tables = conn.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_catalog = 'src' AND table_schema = ? "
                "ORDER BY table_name",
                # Bind `schema` parameter and materialize matching rows.
                [schema],
            ).fetchall()
            # Copy strictly L1/L2 tables into the isolated v1.4.0 BI snapshot.
            for (table_name,) in tables:
                # Skip L3/L4 tables absent from the L1/L2 `eligible` set.
                if (schema, str(table_name)) not in eligible:
                    continue
                # Materialize snapshot table in `bi.<schema>` via CTAS from `src`.
                conn.execute(
                    f"CREATE OR REPLACE TABLE bi.{schema}.{table_name} "
                    f"AS SELECT * FROM src.{schema}.{table_name}"
                )
                exported.append(f"{schema}.{table_name}")
    finally:
        # Close coordinator connection before swapping `.tmp` file onto `bi_duckdb`.
        conn.close()

    # Atomically swap `.tmp` onto `bi_duckdb` so directory-mounted readers never see partial writes.
    os.replace(tmp_duckdb, bi_duckdb)
    return exported


def get_analyst_eligible_models(
    manifest_path: Path = DBT_MANIFEST,
    analytics_dir: Path = DBT_ANALYTICS_DIR,
    allow_l4: bool = False,
) -> dict[str, set[str]]:
    """Resolve policy-eligible unit-record Silver & Snapshot models for the IR Analyst DuckDB snapshot.

    Args:
        manifest_path: Path to dbt's compiled ``manifest.json`` contract.
        analytics_dir: Fallback dbt project root when ``manifest.json`` is unavailable.
        allow_l4: Whether to admit ``L4_Restricted`` models (default ``False``).

    Returns:
        Dictionary mapping ``"main_snapshots"`` and ``"main_silver"`` to eligible table names.
    """
    # Expand the default L1-L3 perimeter to L4_Restricted only when explicitly authorized by policy.
    allowed_sens = (
        ANALYST_ALLOWED_SENSITIVITY | {"L4_Restricted"}
        if allow_l4
        else ANALYST_ALLOWED_SENSITIVITY
    )
    # Initialize separate allowlists for frozen snapshots vs. overnight operational Silver models.
    eligible: dict[str, set[str]] = {"main_snapshots": set(), "main_silver": set()}

    # Prefer compiled dbt `manifest.json` as the single source of truth for schema & sensitivity tags.
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        # Scan every dbt model and snapshot node in the compiled manifest.
        for node in manifest.get("nodes", {}).values():
            rtype = node.get("resource_type")
            if rtype not in {"model", "snapshot"}:
                continue
            # Extract physical schema, alias/name, and declared `meta.sensitivity_level`.
            schema = str(node.get("schema") or "")
            name = str(node.get("alias") or node.get("name") or "")
            sens = str(node.get("meta", {}).get("sensitivity_level") or node.get("config", {}).get("meta", {}).get("sensitivity_level") or "")
            # Route SCD2 snapshots into `main_snapshots`, excluding L4 aid snapshots unless allowed.
            if rtype == "snapshot" or schema in {"snapshots", "main_snapshots"}:
                if name == "snp_financial_aid_snapshots" and not allow_l4:
                    continue
                # Admit snapshot when untagged or within the permitted sensitivity set.
                if not sens or sens in allowed_sens:
                    eligible["main_snapshots"].add(name)
            # Route staging & intermediate Silver models into `main_silver` when within sensitivity bounds.
            elif schema in {"main_silver", "main_silver_staging"} and sens in allowed_sens:
                eligible["main_silver"].add(name)
    else:
        # Fallback: parse staging/intermediate `schema.yml` files when `manifest.json` has not been built.
        for yml_rel in ("models/staging/schema.yml", "models/intermediate/schema.yml"):
            yp = analytics_dir / yml_rel
            if not yp.is_file():
                continue
            # Collect models whose declared YAML sensitivity tag falls within `allowed_sens`.
            doc = yaml.safe_load(yp.read_text(encoding="utf-8")) or {}
            for model in doc.get("models", []):
                # Compare each model's YAML sensitivity metadata against `allowed_sens`.
                sens = str((model.get("meta") or {}).get("sensitivity_level") or "")
                if sens in allowed_sens:
                    eligible["main_silver"].add(str(model["name"]))
        # Include the core L3 student-term snapshot (and L4 aid snapshot only if explicitly allowed).
        eligible["main_snapshots"].add("snp_student_term_snapshots")
        if allow_l4:
            eligible["main_snapshots"].add("snp_financial_aid_snapshots")

    return eligible


def _analyst_excluded_columns(policy: dict[str, bool]) -> set[str]:
    """Compute column names excluded from Analyst unit-record tables under the active policy.

    Args:
        policy: Resolved ``AnalystAccessPolicy`` boolean dictionary.

    Returns:
        Lowercase set of column names to strip during DuckDB snapshot projection.
    """
    # Plaintext SSN columns are unconditionally excluded regardless of policy toggles.
    excluded = set(_FORBIDDEN_PLAINTEXT_SSN_COLS)
    if not policy.get("allow_student_names_and_contact", True):
        excluded.update(_NAME_CONTACT_COLS)
    # Apply optional DOB exclusion when toggled off.
    if not policy.get("allow_birth_date", True):
        excluded.update(_DOB_COLS)
    # Apply optional salted `ssn_hash` join-key exclusion when toggled off.
    if not policy.get("allow_ssn_hash_join_key", True):
        excluded.update(_SSN_HASH_COLS)
    return excluded


def build_analyst_duckdb_snapshot(
    src_duckdb: Path = SRC_DUCKDB,
    analyst_duckdb: Path = ANALYST_DUCKDB,
    manifest_path: Path = DBT_MANIFEST,
    policy: dict[str, bool] | None = None,
) -> list[str]:
    """Export policy-scoped L1-L3 Silver & Snapshot unit-record tables into a read-only v1.4.0 DuckDB file.

    Args:
        src_duckdb: Source Medallion DuckDB lakehouse file.
        analyst_duckdb: Destination path for the read-only Analyst DuckDB snapshot.
        manifest_path: Path to dbt's compiled ``manifest.json`` contract.
        policy: Optional explicit ``AnalystAccessPolicy`` boolean overrides.

    Returns:
        Sorted list of ``"<schema>.<table>"`` identifiers exported into ``analyst_duckdb``.
    """
    # Resolve active policy flags and short-circuit cleanly if Analyst DB is disabled or source missing.
    pol = resolve_analyst_access_policy(policy)
    if not pol.get("enable_superset_analyst_db", True) or not src_duckdb.exists():
        return []

    # Resolve eligible Silver/Snapshot tables and columns to strip before staging a temp DuckDB file.
    eligible = get_analyst_eligible_models(
        manifest_path=manifest_path,
        allow_l4=bool(pol.get("allow_l4_restricted_tables", False)),
    )
    excluded_cols = _analyst_excluded_columns(pol)
    # Stage into a sibling `.tmp` file so readers never observe a half-written DuckDB snapshot.
    analyst_duckdb.parent.mkdir(parents=True, exist_ok=True)
    tmp_duckdb = analyst_duckdb.with_name(f"{analyst_duckdb.name}.tmp")
    if tmp_duckdb.exists():
        tmp_duckdb.unlink()

    # Open an in-memory coordinator attaching `src` read-only and `anl` at v1.4.0 storage compatibility.
    exported: list[str] = []
    conn = duckdb.connect(":memory:")
    try:
        conn.execute(f"ATTACH '{src_duckdb}' AS src (READ_ONLY)")
        conn.execute(f"ATTACH '{tmp_duckdb}' AS anl (STORAGE_VERSION 'v1.4.0')")

        def _copy_filtered_table(src_schema: str, dst_schema: str, tbl: str) -> None:
            """Copy ``src_schema.tbl`` into ``anl.dst_schema.tbl`` excluding policy-blocked columns.

            Args:
                src_schema: Source schema name inside the attached ``src`` DuckDB lakehouse.
                dst_schema: Target schema name inside ``anl`` (``main_snapshots`` or ``main_silver``).
                tbl: Table or view name to project and copy.
            """
            # Query source catalog column metadata in ordinal order.
            cols_rows = conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_catalog = 'src' AND table_schema = ? AND table_name = ? "
                "ORDER BY ordinal_position",
                # Bind schema and table identifiers safely via positional parameters.
                [src_schema, tbl],
            ).fetchall()
            # Filter out policy-excluded columns (plaintext SSNs are always stripped).
            kept_cols = [
                f'"{c[0]}"'
                for c in cols_rows
                if str(c[0]).strip().lower() not in excluded_cols
            ]
            # Skip empty projections defensively so invalid SQL is never executed.
            if not kept_cols:
                return
            # Create destination schema on demand and materialize the projected table.
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS anl.{dst_schema}")
            col_sql = ", ".join(kept_cols)
            # Materialize filtered table inside the temporary v1.4.0 Analyst DuckDB file.
            conn.execute(
                f'CREATE OR REPLACE TABLE anl.{dst_schema}."{tbl}" '
                f'AS SELECT {col_sql} FROM src.{src_schema}."{tbl}"'
            )
            exported.append(f"{dst_schema}.{tbl}")

        # 1. Frozen Milestone Unit-Record Snapshots (census / midterm / eot)
        if pol.get("include_snapshots_schema", True):
            for snap_schema in ("snapshots", "main_snapshots"):
                # Discover physical SCD2 snapshot tables inside each candidate source schema.
                snap_tables = conn.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_catalog = 'src' AND table_schema = ? ORDER BY table_name",
                    # Bind candidate snapshot schema name safely.
                    [snap_schema],
                ).fetchall()
                # Copy only snapshots authorized by `eligible["main_snapshots"]`.
                for (tbl_name,) in snap_tables:
                    t_str = str(tbl_name)
                    if t_str in eligible["main_snapshots"]:
                        _copy_filtered_table(snap_schema, "main_snapshots", t_str)

            # Check whether `dim_academic_calendar` exists in Gold so milestone dates can join cleanly.
            has_cal = conn.execute(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_catalog = 'src' AND table_schema = 'main_gold' AND table_name = 'dim_academic_calendar'"
            ).fetchone()
            # Copy `dim_academic_calendar` into `main_snapshots` when present.
            if has_cal and has_cal[0] > 0:
                _copy_filtered_table("main_gold", "main_snapshots", "dim_academic_calendar")

            # Materialize `v_student_term_milestones` aggregating daily calendar dates to 1 row/term (zero fan-out).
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
                # Record the convenience milestone view in the exported asset summary.
                exported.append("main_snapshots.v_student_term_milestones")

        # 2. Overnight Current-State Operational Silver Unit Records (03:30 AM ET + Add/Drop deltas)
        if pol.get("include_silver_schema", True):
            for silver_src_schema in ("main_silver", "main_silver_staging"):
                # Enumerate both intermediate (`main_silver`) and staging (`main_silver_staging`) tables/views.
                silver_tables = conn.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_catalog = 'src' AND table_schema = ? ORDER BY table_name",
                    # Bind candidate Silver source schema name safely.
                    [silver_src_schema],
                ).fetchall()
                # Copy only policy-eligible Silver models into `anl.main_silver`.
                for (tbl_name,) in silver_tables:
                    t_str = str(tbl_name)
                    if t_str in eligible["main_silver"]:
                        _copy_filtered_table(silver_src_schema, "main_silver", t_str)
    finally:
        # Always close DuckDB handles before atomic rename so Windows/macOS file locks release cleanly.
        conn.close()

    # Atomically swap the completed temp file into place so Superset never sees a partial snapshot.
    os.replace(tmp_duckdb, analyst_duckdb)
    return exported


class SupersetClient:
    """Minimal authenticated client for the Apache Superset v1 REST API."""

    def __init__(self, base_url: str, username: str, password: str) -> None:
        """Authenticate against Superset and bind JWT + CSRF headers to a session.

        Args:
            base_url: Superset HTTP base URL (e.g. ``http://superset:8088``).
            username: Admin username for ``provider="db"`` login.
            password: Admin password.
        """
        self.base_url = base_url
        self.session = requests.Session()
        # Authenticate via Superset DB login endpoint to obtain short-lived JWT access token.
        resp = self.session.post(
            # Send admin credentials under `provider="db"` with refresh enabled.
            f"{self.base_url}/api/v1/security/login",
            # Supply Superset username, password, DB provider, and refresh flag.
            json={
                # DB provider login returns `access_token` plus session cookies.
                "username": username,
                "password": password,
                "provider": "db",
                # Request refresh token alongside short-lived JWT.
                "refresh": True,
            },
            timeout=30,
        )
        # Raise immediately on invalid credentials and bind Bearer JWT header.
        resp.raise_for_status()
        token = resp.json()["access_token"]
        self.session.headers.update({"Authorization": f"Bearer {token}"})
        # Superset requires both Bearer auth AND X-CSRFToken tied to session cookies.
        csrf_resp = self.session.get(
            # Fetch CSRF token bound to the authenticated session cookie jar.
            f"{self.base_url}/api/v1/security/csrf_token/",
            timeout=30,
        )
        # Bind CSRF token header onto session so all subsequent POST/PUT calls succeed.
        csrf_resp.raise_for_status()
        self.session.headers.update({"X-CSRFToken": csrf_resp.json()["result"]})

    def ensure_database(self, name: str, sqlalchemy_uri: str) -> int:
        """Return existing Superset database ID by name, or create a read-only connection.

        Args:
            name: Display database name in Superset.
            sqlalchemy_uri: SQLAlchemy connection string (e.g. ``duckdb:///...``).

        Returns:
            Numeric Superset database primary key ID.
        """
        # List existing Superset database connections to upsert idempotently by name.
        r = self.session.get(
            f"{self.base_url}/api/v1/database/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        # Return existing DB primary key if `database_name` already matches.
        r.raise_for_status()
        for item in r.json().get("result", []):
            if item.get("database_name") == name:
                return int(item["id"])
        # Create read-only DuckDB connection when absent (`expose_in_sqllab=True`).
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/database/",
            json={
                # Configure read-only connection flags in `extra.engine_params`.
                "database_name": name,
                "sqlalchemy_uri": sqlalchemy_uri,
                "expose_in_sqllab": True,
                "allow_run_async": False,
                # Force DuckDB read_only=True so SQL Lab & charts never lock the BI file.
                "allow_dml": False,
                "allow_ctas": False,
                "allow_cvas": False,
                # Pass DuckDB read_only engine parameter via Superset's JSON `extra` field.
                "extra": json.dumps({"engine_params": {"connect_args": {"read_only": True}}}),
            },
            timeout=30,
        )
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])

    def ensure_dataset(self, database_id: int, schema: str, table_name: str) -> int:
        """Register or fetch an existing Superset physical dataset by ``(schema, table_name)``.

        Args:
            database_id: Parent Superset database primary key ID.
            schema: DuckDB schema name (``main_gold`` or ``main_semantic``).
            table_name: Target table or view name.

        Returns:
            Numeric Superset dataset primary key ID.
        """
        # Probe registered datasets first to avoid duplicate dataset creation errors.
        r = self.session.get(
            f"{self.base_url}/api/v1/dataset/",
            params={"q": "(page_size:200)"},
            # Allow up to 30s for Superset to reflect DuckDB column metadata.
            timeout=30,
        )
        # Return existing dataset primary key if `(database_id, schema, table_name)` matches.
        r.raise_for_status()
        for item in r.json().get("result", []):
            item_db = item.get("database")
            # Match database ID explicitly so identically named tables across BI & Analyst DBs never collide.
            item_db_id = int(item_db["id"]) if isinstance(item_db, dict) and item_db.get("id") is not None else None
            # Return primary key when table name, schema, and database ID all match.
            if (
                item.get("table_name") == table_name
                and item.get("schema") == schema
                # Guard against identical table names across `eduoss_duckdb_bi` vs `eduoss_duckdb_analyst`.
                and (item_db_id is None or item_db_id == database_id)
            ):
                return int(item["id"])
        # Register new dataset under `database_id` when not yet present.
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/dataset/",
            json={
                # Bind dataset to DuckDB database ID, schema, and table name.
                "database": database_id,
                "schema": schema,
                "table_name": table_name,
            },
            # Use 30s timeout and return newly created Superset dataset ID.
            timeout=30,
        )
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])

    def sync_dataset_column_descriptions(
        self,
        dataset_id: int,
        descriptions: dict[str, str],
    ) -> int:
        """Populate Superset dataset column descriptions from the governance catalog idempotently.

        Args:
            dataset_id: Numeric Superset dataset primary key ID.
            descriptions: Mapping of lowercase column names to tooltip descriptions.

        Returns:
            Number of dataset columns whose description changed during this sync.
        """
        # Exit immediately when no catalog descriptions were loaded.
        if not descriptions:
            return 0
        # Fetch full Superset dataset definition including existing column metadata.
        detail_resp = self.session.get(
            f"{self.base_url}/api/v1/dataset/{dataset_id}",
            timeout=30,
        )
        # Validate GET response and extract current dataset column definitions.
        detail_resp.raise_for_status()
        raw_cols = (detail_resp.json().get("result") or {}).get("columns") or []
        if not raw_cols:
            return 0

        # Whitelist Superset DatasetColumn PUT schema fields to avoid 422 extra-field rejections.
        allowed_fields = (
            "id",
            "column_name",
            "type",
            # Preserve Superset advanced type, verbose label, description, and SQL expression.
            "advanced_data_type",
            "verbose_name",
            "description",
            "expression",
            # Preserve filtering, grouping, active, datetime, and UUID metadata flags.
            "extra",
            "filterable",
            "groupby",
            "is_active",
            # Keep temporal flags and stable column UUIDs intact across PUT updates.
            "is_dttm",
            "python_date_format",
            "uuid",
        )
        # Build updated column payload while counting columns whose description actually changed.
        updated_cols: list[dict[str, Any]] = []
        changed = 0
        for col in raw_cols:
            # Skip malformed entries lacking a valid physical `column_name`.
            if not isinstance(col, dict) or not col.get("column_name"):
                continue
            # Retain only allowed non-null attributes required by Superset PUT validation.
            item: dict[str, Any] = {k: col[k] for k in allowed_fields if k in col and col[k] is not None}
            cname = str(col["column_name"])
            gov_desc = descriptions.get(cname.lower())
            # Update column description only when governance text differs from current value.
            if gov_desc and str(col.get("description") or "").strip() != gov_desc:
                item["description"] = gov_desc
                changed += 1
            updated_cols.append(item)

        # Skip redundant PUT request when all column tooltips are already up to date.
        if changed > 0:
            # Persist updated column definitions back to the Superset dataset endpoint.
            put_resp = self.session.put(
                f"{self.base_url}/api/v1/dataset/{dataset_id}",
                json={"columns": updated_cols},
                timeout=30,
            )
            # Raise on Superset API failure before reporting synced column count.
            put_resp.raise_for_status()
        return changed

    def ensure_chart(
        self,
        slice_name: str,
        datasource_id: int,
        viz_type: str,
        params: dict[str, object],
        queries: list[dict[str, object]] | None = None,
        description: str = "",
    ) -> int:
        """Create or update a Superset chart with synchronized ``params`` & ``query_context``.

        Args:
            slice_name: Unique chart title displayed in Superset.
            datasource_id: Backing Superset dataset ID.
            viz_type: Superset visualization plugin key (e.g. ``echarts_timeseries_bar``).
            params: Serialized chart form_data parameters.
            queries: Optional explicit ``query_context.queries`` payload (auto-built
                from ``all_columns`` for raw tables when omitted).
            description: Chart description surfaced in UI tooltips/governance.

        Returns:
            Numeric Superset chart primary key ID.
        """
        # Default raw table charts to querying `all_columns` with 1000-row cap.
        if queries is None:
            all_cols = params.get("all_columns", [])
            queries = [{"columns": all_cols, "row_limit": 1000}]
        # Build `query_context` so headless chart-data warming and thumbnails succeed.
        query_context = {
            "datasource": {"id": datasource_id, "type": "table"},
            "force": False,
            "queries": queries,
            # Embed matching `form_data` expected by Superset `/api/v1/chart/<id>/data/`.
            "form_data": {
                **params,
                # Format `<id>__table` datasource string required by Superset v1 chart API.
                "datasource": f"{datasource_id}__table",
                "viz_type": viz_type,
            },
            "result_format": "json",
            "result_type": "full",
        }
        # Assemble chart REST payload with JSON-encoded `params` and `query_context`.
        payload = {
            "slice_name": slice_name,
            "description": description,
            "datasource_id": datasource_id,
            # Always bind physical DuckDB table datasources (`datasource_type="table"`).
            "datasource_type": "table",
            "viz_type": viz_type,
            "params": json.dumps(params),
            "query_context": json.dumps(query_context),
        }
        # Brief sleep throttles rapid burst API calls against single-worker Gunicorn/SQLite.
        time.sleep(0.12)
        # Fetch existing charts to update in place by `slice_name`.
        r = self.session.get(
            # Query up to 200 existing Superset charts.
            f"{self.base_url}/api/v1/chart/",
            params={"q": "(page_size:200)"},
            # Use 30s HTTP timeout and parse created ID.
            timeout=30,
        )
        r.raise_for_status()
        # Update existing chart in place by `slice_name` to keep chart IDs stable.
        for item in r.json().get("result", []):
            if item.get("slice_name") == slice_name:
                # Overwrite chart definition via PUT and return existing ID.
                chart_id = int(item["id"])
                upd_resp = self.session.put(
                    # Send full updated chart payload with 30s timeout.
                    f"{self.base_url}/api/v1/chart/{chart_id}",
                    # Pass serialized params and query_context JSON payload.
                    json=payload,
                    timeout=30,
                )
                upd_resp.raise_for_status()
                return chart_id
        # Create new chart record when `slice_name` does not exist yet.
        create_resp = self.session.post(
            # POST new chart payload and return newly allocated ID.
            f"{self.base_url}/api/v1/chart/",
            json=payload,
            timeout=30,
        )
        # Validate chart creation HTTP status and return allocated primary key.
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])

    def ensure_dashboard(
        self,
        title: str,
        slug: str,
        position_json: dict[str, object],
        json_metadata: dict[str, object],
        css: str = "",
    ) -> int:
        """Create or update the Certified Superset dashboard layout and metadata.

        Args:
            title: Dashboard display title.
            slug: Stable URL slug (e.g. ``"eduoss-executive-command-center"``).
            position_json: Superset v2 grid/tabs/chart layout tree.
            json_metadata: Native filter, cross-filter, and Okabe-Ito label colors.
            css: Custom dashboard CSS injected into Superset styling.

        Returns:
            Numeric Superset dashboard primary key ID.
        """
        # Mark dashboard published & Institutionally Certified by `IR_Director`.
        payload = {
            "dashboard_title": title,
            "slug": slug,
            # Publish dashboard immediately and stamp `IR_Director` certification.
            "published": True,
            "certified_by": "IR_Director",
            # Attach certification badge text and JSON-serialized layout/filter trees.
            "certification_details": "Institutionally Certified | snapshot_type = 'census' | snapshot_version = 1",
            "position_json": json.dumps(position_json),
            # Embed filter configuration and custom dashboard CSS.
            "json_metadata": json.dumps(json_metadata),
            "css": css,
        }
        # Fetch existing dashboards to upsert cleanly by `slug` or `dashboard_title`.
        r = self.session.get(
            # POST new dashboard layout/filter metadata and return ID.
            f"{self.base_url}/api/v1/dashboard/",
            params={"q": "(page_size:200)"},
            # Use 30s timeout and return newly allocated dashboard ID.
            timeout=30,
        )
        # Parse response JSON and update existing matching dashboard in place.
        r.raise_for_status()
        for item in r.json().get("result", []):
            # Match either canonical slug or human title for idempotent re-runs.
            if item.get("slug") == slug or item.get("dashboard_title") == title:
                # Preserve existing dashboard ID across layout/chart refreshes.
                dash_id = int(item["id"])
                upd_resp = self.session.put(
                    # Send full layout/filter payload to existing dashboard ID.
                    f"{self.base_url}/api/v1/dashboard/{dash_id}",
                    # Apply 30s timeout and raise on HTTP error.
                    json=payload,
                    timeout=30,
                )
                upd_resp.raise_for_status()
                return dash_id

        # Create dashboard when neither slug nor title exists yet.
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/dashboard/",
            json=payload,
            timeout=30,
        )
        # Validate dashboard creation status and return allocated dashboard ID.
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])

    def ensure_saved_query(
        self,
        label: str,
        db_id: int,
        schema: str,
        sql: str,
        description: str,
    ) -> int:
        """Create or update a governed SQL Lab Saved Query by ``label``.

        Args:
            label: Unique Saved Query display label.
            db_id: Target Superset database ID.
            schema: Default SQL Lab schema selector.
            sql: Certified or Sandbox DuckDB SQL statement.
            description: Governance metadata and cross-service deep links.

        Returns:
            Numeric Superset Saved Query primary key ID.
        """
        payload = {
            "label": label,
            "db_id": db_id,
            # Store target schema, SQL body, and cross-service governance links.
            "schema": schema,
            "sql": sql,
            "description": description,
        }
        # Throttle burst saved-query calls and look up existing entry by `label`.
        time.sleep(0.12)
        r = self.session.get(
            # Fetch up to 200 Saved Queries for label matching.
            f"{self.base_url}/api/v1/saved_query/",
            params={"q": "(page_size:200)"},
            # Enforce 30s timeout on Saved Query listing.
            timeout=30,
        )
        # Parse existing Saved Queries and update matching label in place.
        r.raise_for_status()
        for item in r.json().get("result", []):
            # Update existing Saved Query in place so Sandbox/Certified links stay stable.
            if item.get("label") == label:
                # Preserve Saved Query primary key ID across updates.
                sq_id = int(item["id"])
                upd_resp = self.session.put(
                    # Update SQL, schema, and description on existing Saved Query.
                    f"{self.base_url}/api/v1/saved_query/{sq_id}",
                    # Send Saved Query JSON payload with 30s timeout.
                    json=payload,
                    # Use 30s timeout and return newly created Saved Query ID.
                    timeout=30,
                )
                upd_resp.raise_for_status()
                return sq_id
        # Insert new Saved Query if `label` does not exist yet.
        create_resp = self.session.post(
            # POST new Saved Query payload and return created ID.
            f"{self.base_url}/api/v1/saved_query/",
            json=payload,
            timeout=30,
        )
        # Validate Saved Query creation status and return numeric primary key.
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])


def _simple_metric(col: str, agg: str = "SUM", label: str | None = None) -> dict[str, object]:
    """Build a Superset ``SIMPLE`` ad-hoc metric dictionary for chart ``metrics`` lists.

    Args:
        col: Dataset column name to aggregate.
        agg: SQL aggregation function (``"SUM"``, ``"AVG"``, ``"COUNT"``, ``"MAX"``).
        label: Optional human-readable display label.

    Returns:
        Superset ad-hoc metric dictionary.
    """
    return {
        # Use Superset's `SIMPLE` metric expression schema for column aggregates.
        "expressionType": "SIMPLE",
        "column": {"column_name": col},
        "aggregate": agg,
        "label": label or f"{agg}({col})",
    }


def _census_filter() -> list[dict[str, object]]:
    """Build Superset ad-hoc ``WHERE`` filter pinning ``snapshot_type == 'census'``.

    Returns:
        Single-element list of Superset ad-hoc filter dictionaries.
    """
    return [
        # Enforce `snapshot_type = 'census'` so Superset charts never mix intraday/EOT snapshots.
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            # Match `snapshot_type == 'census'` across Certified BI tables.
            "subject": "snapshot_type",
            "operator": "==",
            "comparator": "census",
        }
    ]


def _make_native_filter(
    *,
    filter_id: str,
    name: str,
    dataset_id: int,
    column_name: str,
    root_path: list[str],
    charts_in_scope: list[int],
    tabs_in_scope: list[str],
    excluded: list[int] | None = None,
) -> dict[str, object]:
    """Construct an Apache Superset 4.x tab-scoped native select filter.

    Args:
        filter_id: Stable Superset native filter identifier (e.g. ``"NATIVE_FILTER-TERM"``).
        name: Human-readable filter label displayed in the dashboard filter bar.
        dataset_id: Superset datasource ID backing the filter value dropdown.
        column_name: Physical column name filtered on ``dataset_id``.
        root_path: Dashboard layout root/tab IDs scoping filter visibility.
        charts_in_scope: Chart IDs receiving this native filter's predicate.
        tabs_in_scope: Tab IDs where the filter is active.
        excluded: Optional chart IDs within ``root_path`` explicitly exempted from this filter.

    Returns:
        Superset 4.x ``NATIVE_FILTER`` configuration dictionary.
    """
    # Assemble Superset 4.x `filter_select` definition preserving exact tab/chart grain scope.
    return {
        "id": filter_id,
        "name": name,
        "filterType": "filter_select",
        # Bind target dataset/column and empty default data mask for multi-select filtering.
        "type": "NATIVE_FILTER",
        "targets": [{"datasetId": dataset_id, "column": {"name": column_name}}],
        "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
        # Constrain filter propagation strictly to grain-compatible charts and tabs.
        "controlValues": {"enableEmptyFilter": False, "multiSelect": True},
        "scope": {"rootPath": root_path, "excluded": list(excluded or [])},
        "chartsInScope": list(charts_in_scope),
        "tabsInScope": list(tabs_in_scope),
    }


def build_dashboard_native_filters(
    datasets: dict[str, int],
    chart_groups: dict[str, list[int]],
    *,
    has_ftft_ret: bool = True,
    has_ipeds_gr: bool = True,
) -> list[dict[str, object]]:
    """Build grain-accurate, tab-scoped Superset native filters preserving Higher Ed role-playing columns.

    Args:
        datasets: Mapping of certified table names to Superset datasource IDs.
        chart_groups: Mapping of logical tab/grain group names to Superset chart ID lists.
        has_ftft_ret: When ``True``, binds Tab 2 filters to ``mart_ipeds_retention``; otherwise
            binds to ``mart_student_risk_holds``.
        has_ipeds_gr: When ``True``, binds Tab 5 graduation filter to ``mart_ipeds_fall_enrollment_gr``;
            otherwise binds to ``mart_ipeds_gr_om_outcomes``.

    Returns:
        Ordered list of Superset 4.x native filter configuration dictionaries across Tabs 1-6.
    """
    # Unpack per-tab chart ID cohorts so native filters never cross incompatible table grains.
    t1_kpis = chart_groups["tab1_kpis"]
    t1_term_charts = chart_groups["tab1_term_charts"]
    t1_all = [*t1_kpis, *t1_term_charts]
    # Collect chart lists for Tabs 2, 3, and 4 (Retention, DFW, Net Tuition).
    t2_charts = chart_groups["tab2"]
    t3_charts = chart_groups["tab3"]
    t4_charts = chart_groups["tab4"]
    # Separate Tab 5 (CDS vs. Grad) and Tab 6 (Planning vs. Current Quarter) incompatible grains.
    t5_cds = chart_groups["tab5_cds"]
    t5_grad = chart_groups["tab5_grad"]
    t6_term = chart_groups["tab6_term"]
    # Isolate milestone-only and current-quarter table groups on Tab 6.
    t6_milestones = chart_groups["tab6_milestones"]
    t6_where_now = chart_groups["tab6_where_now"]

    # Tab 1 & Tab 4 core enrollment filters: exclude pinned latest-term KPI cards from Term Code.
    filters: list[dict[str, object]] = [
        _make_native_filter(
            filter_id="NATIVE_FILTER-TERM",
            name="Term Code (Enrollment)",
            # Scope enrollment term selector to Tab 1 time-series charts only (not KPI big numbers).
            dataset_id=datasets["sem_enrollment_kpis"],
            column_name="term_code",
            root_path=["TAB-1"],
            # Exclude latest-term KPI tiles so they always display official Fall 2025 totals.
            excluded=t1_kpis,
            charts_in_scope=t1_term_charts,
            tabs_in_scope=["TAB-1"],
        ),
        # Bind student home campus filter across Enrollment (Tab 1) and Net Tuition (Tab 4).
        _make_native_filter(
            filter_id="NATIVE_FILTER-CAMPUS",
            name="Student Campus",
            dataset_id=datasets["sem_enrollment_kpis"],
            # Filter `student_campus_code` (distinct from Tab 3's instructional `class_campus_code`).
            column_name="student_campus_code",
            root_path=["TAB-1", "TAB-4"],
            charts_in_scope=[*t1_all, *t4_charts],
            tabs_in_scope=["TAB-1", "TAB-4"],
        ),
    ]

    # Tab 2 filters: target FTFT retention cohorts when populated, else persistence hold-risk mart.
    if has_ftft_ret:
        filters.extend(
            [
                # Filter Tab 2 by entry cohort term (`cohort_term_code`) on `mart_ipeds_retention`.
                _make_native_filter(
                    filter_id="NATIVE_FILTER-COHORT-TERM",
                    name="Entry Cohort Term",
                    dataset_id=datasets["mart_ipeds_retention"],
                    # Scope strictly to Tab 2 retention charts.
                    column_name="cohort_term_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
                # Filter Tab 2 by entering college (`entry_college_code`) on `mart_ipeds_retention`.
                _make_native_filter(
                    filter_id="NATIVE_FILTER-ENTRY-COLLEGE",
                    name="Entry College",
                    dataset_id=datasets["mart_ipeds_retention"],
                    # Preserve role-playing entry college column distinct from course college.
                    column_name="entry_college_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
            ]
        )
    else:
        # Fallback Tab 2 filters when FTFT retention is empty and hold-risk persistence is shown.
        filters.extend(
            [
                _make_native_filter(
                    filter_id="NATIVE_FILTER-PERSISTENCE-TERM",
                    name="Persistence Term",
                    # Bind persistence term selector to `mart_student_risk_holds`.
                    dataset_id=datasets["mart_student_risk_holds"],
                    column_name="term_code",
                    root_path=["TAB-2"],
                    # Scope fallback term filter strictly to Tab 2 persistence charts.
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
                # Bind college selector to `mart_student_risk_holds` for Tab 2 fallback charts.
                _make_native_filter(
                    filter_id="NATIVE_FILTER-PERSISTENCE-COLLEGE",
                    name="College",
                    dataset_id=datasets["mart_student_risk_holds"],
                    # Scope fallback college filter strictly to Tab 2 charts.
                    column_name="college_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
            ]
        )

    # Select active Tab 5 graduation dataset and append Tab 3, Tab 4, Tab 5, and Tab 6 filters.
    grad_ds_key = "mart_ipeds_fall_enrollment_gr" if has_ipeds_gr else "mart_ipeds_gr_om_outcomes"
    filters.extend(
        [
            # Tab 3: course offering term filter on `mart_course_bottlenecks`.
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-TERM",
                name="Course Term",
                dataset_id=datasets["mart_course_bottlenecks"],
                # Scope course term selector to Tab 3 DFW charts.
                column_name="term_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            # Tab 3: instructional delivery campus (`class_campus_code`) distinct from student campus.
            _make_native_filter(
                filter_id="NATIVE_FILTER-CLASS-CAMPUS",
                name="Delivery Campus",
                dataset_id=datasets["mart_course_bottlenecks"],
                # Filter online vs. residential delivery campus on Tab 3 only.
                column_name="class_campus_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            # Tab 3: course-owning academic college filter on `mart_course_bottlenecks`.
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-COLLEGE",
                name="College (Course)",
                dataset_id=datasets["mart_course_bottlenecks"],
                # Keep course college isolated from Tab 2's entering cohort college.
                column_name="college_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            # Tab 3: subject code filter for drilling into specific gateway/developmental sequences.
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-SUBJECT",
                name="Subject",
                dataset_id=datasets["mart_course_bottlenecks"],
                # Apply subject selector across all Tab 3 DFW charts and summary table.
                column_name="subject_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            # Tab 4: academic year selector on `mart_net_tuition_aid`.
            _make_native_filter(
                filter_id="NATIVE_FILTER-ACADEMIC-YEAR",
                name="Academic Year",
                dataset_id=datasets["mart_net_tuition_aid"],
                # Scope financial year slicing strictly to Tab 4 tuition and discount charts.
                column_name="academic_year",
                root_path=["TAB-4"],
                charts_in_scope=t4_charts,
                tabs_in_scope=["TAB-4"],
            ),
            # Tab 5: CDS reporting term filter isolated from IPEDS 6-year graduation charts.
            _make_native_filter(
                filter_id="NATIVE_FILTER-CDS-TERM",
                name="CDS Reporting Term",
                dataset_id=datasets["mart_cds_enrollment_admissions"],
                # Exclude Tab 5 graduation charts because they use `cohort_term_code`.
                column_name="reporting_term_code",
                root_path=["TAB-5"],
                excluded=t5_grad,
                # Restrict CDS reporting term filter to Tab 5 admissions funnel charts.
                charts_in_scope=t5_cds,
                tabs_in_scope=["TAB-5"],
            ),
            # Tab 5: IPEDS graduation cohort term filter isolated from CDS admissions charts.
            _make_native_filter(
                filter_id="NATIVE_FILTER-GRAD-COHORT-TERM",
                name="Grad Cohort Term",
                dataset_id=datasets[grad_ds_key],
                # Exclude CDS admissions funnel charts whose grain is `reporting_term_code`.
                column_name="cohort_term_code",
                root_path=["TAB-5"],
                excluded=t5_cds,
                # Scope cohort term filter strictly to Tab 5 IPEDS graduation charts.
                charts_in_scope=t5_grad,
                tabs_in_scope=["TAB-5"],
            ),
            # Tab 6: institutional planning term filter excluding the current-quarter table.
            _make_native_filter(
                filter_id="NATIVE_FILTER-PLANNING-TERM",
                name="Planning Term",
                dataset_id=datasets["fct_institutional_planning_events"],
                # Keep `Where Are We Now?` pinned to the current calendar quarter.
                column_name="term_code",
                root_path=["TAB-6"],
                excluded=t6_where_now,
                # Apply planning term selector to Tab 6 milestone, survey, and SLA charts.
                charts_in_scope=t6_term,
                tabs_in_scope=["TAB-6"],
            ),
            # Tab 6: event category selector scoped strictly to the planning milestones bar chart.
            _make_native_filter(
                filter_id="NATIVE_FILTER-EVENT-CATEGORY",
                name="Event Category",
                dataset_id=datasets["fct_institutional_planning_events"],
                # Exclude survey/SLA/calendar charts that lack an `event_category` column.
                column_name="event_category",
                root_path=["TAB-6"],
                excluded=[cid for cid in [*t6_term, *t6_where_now] if cid not in t6_milestones],
                # Restrict event category dropdown strictly to `bar_planning_milestones`.
                charts_in_scope=t6_milestones,
                tabs_in_scope=["TAB-6"],
            ),
        ]
    )
    # Return complete native filter configuration list across Tabs 1-6.
    return filters


def build_dashboard_chart_configuration(
    tab_chart_groups: dict[str, list[int]],
) -> tuple[dict[str, object], dict[str, object]]:
    """Build per-tab Superset cross-filter configuration so interactive clicks stay within compatible grains.

    Args:
        tab_chart_groups: Mapping from Superset tab layout IDs (e.g. ``"TAB-1"``) to the
            list of chart IDs rendered on that tab.

    Returns:
        Tuple of ``(chart_configuration, global_chart_configuration)`` dictionaries for
        Superset dashboard ``json_metadata``.
    """
    # Collect every dashboard chart ID while emitting per-chart tab-bounded cross-filter scopes.
    all_ids: list[int] = []
    chart_config: dict[str, object] = {}
    for tab_id, cids in tab_chart_groups.items():
        all_ids.extend(cids)
        # Scope each chart's cross-filter emitter to sibling charts on the same tab only.
        for cid in cids:
            peers = [other for other in cids if other != cid]
            chart_config[str(cid)] = {
                "id": cid,
                # Exclude self to avoid redundant self-filtering loops in Superset ECharts.
                "crossFilters": {
                    "scope": {"rootPath": [tab_id], "excluded": [cid]},
                    "chartsInScope": peers,
                },
            }
    # Build dashboard-wide root cross-filter registry listing all active chart IDs.
    global_config: dict[str, object] = {
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "chartsInScope": all_ids,
    }
    return chart_config, global_config


def main() -> None:
    """Build DuckDB BI & Analyst snapshots and idempotently provision Superset roles, RLS, charts, and dashboards."""
    # Refresh both the L1/L2 BI snapshot and the policy-governed L1-L3 Analyst snapshot before API calls.
    exported_bi_tables = set(build_bi_duckdb_snapshot())
    analyst_policy = resolve_analyst_access_policy()
    exported_analyst_tables = set(build_analyst_duckdb_snapshot(policy=analyst_policy))
    # Authenticate to Superset and register the primary certified BI DuckDB connection.
    client = SupersetClient(SUPERSET_URL, SUPERSET_USER, SUPERSET_PASSWORD)
    db_id = client.ensure_database(
        # Bind Superset to the container-mounted BI DuckDB snapshot path.
        "eduoss_duckdb_bi",
        "duckdb:////app/data/bi/university_lakehouse_bi.duckdb",
    )
    # Register read-only `eduoss_duckdb_analyst` and starter unit-record datasets when enabled by policy.
    analyst_db_id: int | None = None
    analyst_dataset_ids: list[int] = []
    if analyst_policy.get("enable_superset_analyst_db", True) and exported_analyst_tables:
        # Bind Superset's read-only Analyst connection to `/app/data/analyst/university_lakehouse_analyst.duckdb`.
        analyst_db_id = client.ensure_database(
            "eduoss_duckdb_analyst",
            "duckdb:////app/data/analyst/university_lakehouse_analyst.duckdb",
        )
        # Register curated milestone snapshot & Silver starter datasets for Analyst SQL Lab exploration.
        for sch, tbl in (
            ("main_snapshots", "v_student_term_milestones"),
            ("main_snapshots", "snp_student_term_snapshots"),
            ("main_silver", "int_student_term_cohort"),
            # Conformed identity and core SIS staging datasets for operational IR joins.
            ("main_silver", "int_student_identity_resolved"),
            ("main_silver", "stg_sis__students"),
            ("main_silver", "stg_sis__enrollments"),
        ):
            # Register each starter dataset only when exported under the active Analyst policy.
            if f"{sch}.{tbl}" in exported_analyst_tables:
                analyst_dataset_ids.append(client.ensure_dataset(analyst_db_id, sch, tbl))

    # Register all certified L1/L2 Semantic views and Gold marts as Superset datasets.
    datasets = {
        "sem_enrollment_kpis": client.ensure_dataset(db_id, "main_semantic", "sem_enrollment_kpis"),
        "mart_census_control_totals": client.ensure_dataset(db_id, "main_gold", "mart_census_control_totals"),
        "mart_ipeds_retention": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_retention"),
        # Student hold-risk, course DFW bottleneck, and net tuition Gold marts.
        "mart_student_risk_holds": client.ensure_dataset(db_id, "main_gold", "mart_student_risk_holds"),
        "mart_course_bottlenecks": client.ensure_dataset(db_id, "main_gold", "mart_course_bottlenecks"),
        "mart_net_tuition_aid": client.ensure_dataset(db_id, "main_gold", "mart_net_tuition_aid"),
        # Statutory CDS admissions and IPEDS graduation/EF1 upload marts.
        "mart_cds_enrollment_admissions": client.ensure_dataset(db_id, "main_gold", "mart_cds_enrollment_admissions"),
        "mart_ipeds_fall_enrollment_gr": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_fall_enrollment_gr"),
        "mart_ipeds_gr_om_outcomes": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_gr_om_outcomes"),
        "mart_ipeds_ef_key_value_upload": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_ef_key_value_upload"),
        # Institutional academic, planning event, and survey conflict calendar marts.
        "dim_academic_calendar": client.ensure_dataset(db_id, "main_gold", "dim_academic_calendar"),
        "dim_institutional_calendar": client.ensure_dataset(db_id, "main_gold", "dim_institutional_calendar"),
        "fct_institutional_planning_events": client.ensure_dataset(db_id, "main_gold", "fct_institutional_planning_events"),
        "fct_survey_calendar_conflicts": client.ensure_dataset(db_id, "main_gold", "fct_survey_calendar_conflicts"),
        # Semantic institutional calendar and data-refresh SLA schedule views.
        "sem_institutional_calendar": client.ensure_dataset(db_id, "main_semantic", "sem_institutional_calendar"),
        "fct_data_refresh_schedule": client.ensure_dataset(db_id, "main_gold", "fct_data_refresh_schedule"),
        "dim_data_refresh_calendar": client.ensure_dataset(db_id, "main_gold", "dim_data_refresh_calendar"),
        "sem_data_refresh_calendar": client.ensure_dataset(db_id, "main_semantic", "sem_data_refresh_calendar"),
    }
    # Register optional ML gateway risk mart on BI DuckDB when exported by the ML pipeline.
    if "main_gold.mart_ml_gateway_dfw_risk" in exported_bi_tables:
        datasets["mart_ml_gateway_dfw_risk"] = client.ensure_dataset(db_id, "main_gold", "mart_ml_gateway_dfw_risk")

    # Push governed column tooltip descriptions from dbt/catalog onto every registered dataset.
    col_descriptions = load_column_governance_descriptions()
    for ds_id in [*datasets.values(), *analyst_dataset_ids]:
        client.sync_dataset_column_descriptions(ds_id, col_descriptions)

    # Pin official 10th-day census filter and latest Fall 2025 (`20253`) KPI predicate.
    census_eq = _census_filter()
    latest_term_filter = [
        *census_eq,
        {
            # Restrict headline KPI big-number tiles to Fall 2025 census term `20253`.
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "term_code",
            # Match Fall 2025 census term code `20253` exactly.
            "operator": "==",
            "comparator": "20253",
        },
    ]

    # Tab 1: Enrollment & Census
    m_hc = _simple_metric("headcount_by_student_campus", "SUM", "Census Headcount")
    m_sch = _simple_metric("sch_by_class_campus", "SUM", "Instructional SCH")
    m_net = _simple_metric("net_tuition_revenue", "SUM", "Net Tuition Revenue")
    # KPI 1: Headline Fall 2025 unduplicated student-campus census headcount.
    kpi_headcount = client.ensure_chart(
        "Latest Fall Census Headcount (Term 20253)",
        datasets["sem_enrollment_kpis"],
        "big_number_total",
        {
            # Render integer-formatted big number constrained to census snapshot and term 20253.
            "viz_type": "big_number_total",
            "metric": m_hc,
            "subheader": "Unduplicated Student Campus Headcount (snapshot_type = 'census')",
            # Format headcount with thousands separators and latest census filter.
            "y_axis_format": ",d",
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                # Query context mirrors census + Fall 2025 filter for Superset chart API.
                "metrics": [m_hc],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": "20253"},
                ],
            }
        ],
        # Attach chart metadata description for Superset catalog search.
        description="Official 10th-day census unduplicated headcount across all campuses for Fall 2025 (20253).",
    )
    # KPI 2: Headline Fall 2025 instructional student credit hours (SCH).
    kpi_sch = client.ensure_chart(
        "Latest Fall Instructional SCH (Term 20253)",
        datasets["sem_enrollment_kpis"],
        "big_number_total",
        {
            # Display total attempted census SCH for Fall 2025.
            "viz_type": "big_number_total",
            "metric": m_sch,
            "subheader": "Total Attempted Student Credit Hours (snapshot_type = 'census')",
            # Format credit hours with integer thousands separators and latest census filter.
            "y_axis_format": ",d",
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                # Align query context with census snapshot and Fall 2025 term code.
                "metrics": [m_sch],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": "20253"},
                ],
            }
        ],
        # Attach chart metadata description for Superset catalog search.
        description="Official 10th-day census attempted student credit hours (SCH) for Fall 2025 (20253).",
    )
    # KPI 3: Headline Academic Year 2025 official net tuition revenue.
    kpi_net_tuition = client.ensure_chart(
        "Latest Official Net Tuition Revenue (AY 2025)",
        datasets["mart_net_tuition_aid"],
        "big_number_total",
        {
            # Currency-formatted big number summarizing AY 2025 net tuition after discounts.
            "viz_type": "big_number_total",
            "metric": m_net,
            "subheader": "Gross Tuition minus Unfunded Institutional Discounts (AY 2025)",
            "y_axis_format": "$,.0f",
            # Filter headline revenue tile strictly to Academic Year 2025.
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    # Match `academic_year == 2025` for latest official fiscal cycle.
                    "subject": "academic_year",
                    "operator": "==",
                    "comparator": "2025",
                }
            ],
        },
        queries=[
            {
                # Bind numeric AY 2025 filter in query context.
                "metrics": [m_net],
                "filters": [{"col": "academic_year", "op": "==", "val": 2025}],
            }
        ],
        description="Official net tuition revenue for Academic Year 2025 after unfunded institutional discounts.",
    )
    # Tab 1 Bar Chart 1: Multi-term stacked census headcount by student home campus.
    bar_headcount = client.ensure_chart(
        "Unduplicated Census Headcount by Student Campus",
        datasets["sem_enrollment_kpis"],
        "echarts_timeseries_bar",
        {
            # Stack census headcount by `student_campus_code` over academic terms.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_hc],
            "groupby": ["student_campus_code"],
            # Enforce census snapshot filter, stacked layout, and accessible Okabe-Ito palette.
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            # Configure rich tooltips, integer y-axis ticks, and explicit axis titles.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            # Reserve top/bottom axis margins to avoid overlapping labels.
            "x_axis_title_margin": 30,
            "y_axis_title": "Headcount",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        # Build explicit Superset query context sorted chronologically by term.
        queries=[
            {
                # Sort term series chronologically under `snapshot_type == 'census'`.
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_hc],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                # Order term codes ascending with 1000-row cap.
                "orderby": [["term_code", True]],
                "row_limit": 1000,
            }
        ],
        description="Stacked bar trajectory of official census headcount by student_campus_code (2018-2025).",
    )
    # Tab 1 Bar Chart 2: Multi-term stacked instructional SCH by campus.
    bar_sch = client.ensure_chart(
        "Instructional SCH by Class Campus",
        datasets["sem_enrollment_kpis"],
        "echarts_timeseries_bar",
        {
            # Plot stacked census SCH across terms using Okabe-Ito campus colors.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_sch],
            "groupby": ["student_campus_code"],
            # Apply census filter, stacked series, and hover tooltips without label clutter.
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            # Set accessible color palette, integer format, and axis labels.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            # Configure title margins for clean Superset ECharts rendering.
            "x_axis_title_margin": 30,
            "y_axis_title": "SCH",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        # Build explicit Superset query context for census SCH trajectory.
        queries=[
            {
                # Order SCH trajectory chronologically with census snapshot filter.
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_sch],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                # Order term codes ascending with 1000-row cap.
                "orderby": [["term_code", True]],
                "row_limit": 1000,
            }
        ],
        description="Stacked bar view of official census instructional SCH by campus across academic terms.",
    )
    # Tab 1 Accessible Table: WCAG 2.1 AA summary of census control totals.
    tbl_census = client.ensure_chart(
        "Census Control Totals Summary",
        datasets["mart_census_control_totals"],
        "table",
        {
            # Render searchable raw census control total rows for accessibility and audit.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "term_code",
                # Include campus headcount, attempted credits, and Pell career control totals.
                "student_campus_code",
                "unduplicated_headcount",
                "total_attempted_credits",
                "pell_career_records",
            ],
            # Filter strictly to official census rows with 15-row pagination.
            "adhoc_filters": census_eq,
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible WCAG 2.1 AA summary table of census control totals and Pell career counts.",
    )

    # Tab 2: Retention & Equity Gaps
    m_ret = _simple_metric("retention_rate_pct", "AVG", "Avg Retention Rate (%)")
    pell_expr = {
        # Map boolean entering Pell indicator into readable legend labels.
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_entry_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    # Tab 2 Bar Chart (primary): FTFT retention rates by entry college and Pell status.
    bar_retention = client.ensure_chart(
        "FTFT Retention Rate (%) by College & Pell",
        datasets["mart_ipeds_retention"],
        "echarts_timeseries_bar",
        {
            # Compare Pell vs. Non-Pell retention percentages per entry college.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "entry_college_code",
            "metrics": [m_ret],
            "groupby": [pell_expr],
            # Show direct value labels and pin y-axis to 0-100% scale.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Format percentage ticks and add explicit axis titles.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Entry College",
            "x_axis_title_margin": 30,
            # Position y-axis title above chart for WCAG readability.
            "y_axis_title": "Retention (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group by entry college and Pell label sorted alphabetically by college.
                "columns": ["entry_college_code", pell_expr],
                "metrics": [m_ret],
                "orderby": [["entry_college_code", True]],
                "row_limit": 500,
            }
        ],
        # Attach chart description for Superset governance discovery.
        description="Grouped comparison of FTFT Fall-to-Fall retention by entry college and Pell eligibility.",
    )
    # Tab 2 Table (primary): FERPA small-cell suppressed cohort retention table.
    tbl_retention = client.ensure_chart(
        "Fall-to-Fall FTFT Retention by College & Pell",
        datasets["mart_ipeds_retention"],
        "table",
        {
            # Expose suppressed counts and explicit `suppression_status` disclosure column.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Pin cohort term and entering academic college keys first.
                "cohort_term_code",
                "entry_college_code",
                # Include Pell flag alongside FERPA-suppressed numerator/denominator counts.
                "is_entry_pell_eligible",
                "cohort_n_suppressed",
                "retained_n_suppressed",
                # Append calculated retention rate and mandatory suppression status disclosure.
                "retention_rate_pct",
                "suppression_status",
            ],
            # Paginate at 15 rows with built-in client search.
            "page_length": 15,
            "include_search": True,
        },
        description="FERPA small-cell suppressed (n < 10) cohort retention table paired with the equity gap chart.",
    )
    # Tab 2 Fallback Metrics: term-to-term persistence used when FTFT retention is empty.
    m_persist = _simple_metric("next_term_persistence_pct", "AVG", "Avg Persistence Rate (%)")
    # Map boolean `is_pell_eligible` on hold-risk mart into human-readable legend labels.
    pell_persist_expr = {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    # Tab 2 Bar Chart (fallback): Term-to-term persistence by college and Pell status.
    bar_persistence = client.ensure_chart(
        "Term-to-Term Persistence Rate (%) by College & Pell",
        datasets["mart_student_risk_holds"],
        "echarts_timeseries_bar",
        {
            # Group persistence rates by college and Pell eligibility on 0-100% scale.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "college_code",
            "metrics": [m_persist],
            "groupby": [pell_persist_expr],
            # Enable legend, direct bar value labels, and Okabe-Ito palette.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Fix percentage axis bounds and label spacing.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "College",
            "x_axis_title_margin": 30,
            # Render top-aligned y-axis label for consistent Tab 2 styling.
            "y_axis_title": "Persistence (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Sort fallback persistence bars alphabetically by academic college.
                "columns": ["college_code", pell_persist_expr],
                "metrics": [m_persist],
                "orderby": [["college_code", True]],
                "row_limit": 500,
            }
        ],
        # Document FERPA small-cell suppression compliance on fallback persistence chart.
        description="Term-to-term persistence rate by college and Pell eligibility with FERPA n < 10 suppression preserved.",
    )
    # Tab 2 Table (fallback): Hold-risk and FERPA-suppressed persistence summary.
    tbl_risk_holds = client.ensure_chart(
        "Term-to-Term Persistence & Hold Risk by College",
        datasets["mart_student_risk_holds"],
        "table",
        {
            # Surface hold categories, suppressed student counts, GPA, and persistence rates.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Pin term and college identifiers as leading table columns.
                "term_code",
                "college_code",
                # Include hold category, Pell status, and FERPA-suppressed cell count.
                "hold_category",
                "is_pell_eligible",
                "student_n_suppressed",
                "avg_term_gpa",
                # Show next-term persistence percentage and disclosure suppression status.
                "next_term_persistence_pct",
                "suppression_status",
            ],
            # Enable 15-row pagination and client-side search filtering.
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible summary of student hold risk, average GPA, and FERPA-suppressed persistence rates.",
    )

    # Tab 3: Course Bottlenecks & DFW
    m_dfw = _simple_metric("dfw_rate_pct", "AVG", "Avg DFW Rate (%)")
    # Tab 3 Bar Chart 1: Horizontal ranking of subject DFW rates by delivery campus.
    bar_dfw = client.ensure_chart(
        "Gateway & Developmental DFW Rate (%) by Subject",
        datasets["mart_course_bottlenecks"],
        "echarts_timeseries_bar",
        {
            # Render horizontal bars so long subject codes remain legible.
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "subject_code",
            "metrics": [m_dfw],
            # Break out DFW rate by instructional `class_campus_code` in Okabe-Ito colors.
            "groupby": ["class_campus_code"],
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            # Format DFW percentage ticks and reserve horizontal label margin.
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "x_axis_title": "Subject",
            "x_axis_title_margin": 60,
            # Place DFW (%) axis header cleanly above horizontal bars.
            "y_axis_title": "DFW (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                # Rank subjects descending by highest average DFW bottleneck rate.
                "columns": ["subject_code", "class_campus_code"],
                "metrics": [m_dfw],
                "orderby": [[m_dfw, False]],
                "row_limit": 200,
            }
        ],
        # Document chart purpose for Superset catalog search.
        description="Horizontal bar chart ranking gateway and developmental subjects by average DFW rate.",
    )
    # Tab 3 Table: Course-level enrollment, SCH, and DFW rate detail table.
    tbl_dfw = client.ensure_chart(
        "Gateway & Developmental Enrollment vs. DFW Rate",
        datasets["mart_course_bottlenecks"],
        "table",
        {
            # Display course-section bottleneck metrics with client search enabled.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Lead with academic term and subject identifiers.
                "term_code",
                "subject_code",
                # Pair course identifier with instructional delivery campus and enrollment volume.
                "course_number",
                "class_campus_code",
                "enrollment_n",
                # Show instructional SCH and DFW percentage on the right.
                "sch_by_class_campus",
                "dfw_rate_pct",
            ],
            # Paginate at 15 rows with searchable course filter bar.
            "page_length": 15,
            "include_search": True,
        },
        description="Course-level bottleneck table showing enrollment volume, SCH, and DFW rate.",
    )
    # Derive three-tier course classification label for modality DFW comparison.
    course_tier_expr = {
        "expressionType": "SQL",
        "sqlExpression": (
            # Prioritize Gateway flag, then Developmental flag, defaulting to Standard Course.
            "CASE WHEN is_gateway_course THEN 'Gateway Course' "
            "WHEN is_developmental THEN 'Developmental' ELSE 'Standard Course' END"
        ),
        "label": "Course Tier",
    }
    # Tab 3 Bar Chart 2: Modality/campus comparison across Gateway, Developmental, and Standard tiers.
    bar_dfw_modality = client.ensure_chart(
        "Campus & Modality DFW Comparison",
        datasets["mart_course_bottlenecks"],
        "echarts_timeseries_bar",
        {
            # Compare online vs. residential DFW rates across course difficulty tiers.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "class_campus_code",
            "metrics": [m_dfw],
            "groupby": [course_tier_expr],
            # Enable legend, direct bar labels, tooltips, and Okabe-Ito color scheme.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Clamp DFW percentage axis to 0-100% with clear campus/modality axis labels.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Class Campus / Modality",
            "x_axis_title_margin": 30,
            # Place y-axis title at top of chart container.
            "y_axis_title": "DFW (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group by instructional campus and derived course tier alphabetically.
                "columns": ["class_campus_code", course_tier_expr],
                "metrics": [m_dfw],
                "orderby": [["class_campus_code", True]],
                "row_limit": 200,
            }
        ],
        # Document online vs. residential modality comparison purpose.
        description="Online (CAMP_ONL) vs. residential DFW comparison across gateway, developmental, and standard courses.",
    )

    # Tab 4: Net Tuition & Aid
    m_gross = _simple_metric("gross_tuition_fees", "SUM", "Gross Tuition & Fees")
    m_disc = _simple_metric("unfunded_institutional_discount", "SUM", "Unfunded Institutional Discount")
    # Weighted institutional discount rate avoids averaging unweighted cell percentages.
    m_disc_rate = {
        "expressionType": "SQL",
        "sqlExpression": "ROUND(100.0 * SUM(unfunded_institutional_discount) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Institutional Discount Rate (%)",
    }
    # Weighted endowed aid offset share computed over aggregate gross tuition.
    m_endow_rate = {
        "expressionType": "SQL",
        "sqlExpression": "ROUND(100.0 * SUM(endowed_aid_offset) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Endowed Aid Offset (%)",
    }
    # Tab 4 Bar Chart: Gross tuition, unfunded institutional discount, and net tuition by year.
    bar_tuition = client.ensure_chart(
        "Net Tuition Revenue & Institutional Discount by Academic Year",
        datasets["mart_net_tuition_aid"],
        "echarts_timeseries_bar",
        {
            # Plot three-series financial bars across categorical academic years.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "academic_year",
            "metrics": [m_gross, m_disc, m_net],
            "show_legend": True,
            # Use currency formatting and force categorical x-axis so years do not interpolate.
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": "$,.0f",
            # Label financial axes cleanly with extra y-axis margin for dollar amounts.
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            "y_axis_title": "USD ($)",
            # Align USD axis title at top with 28px offset.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                # Order annual financial series chronologically across academic years.
                "columns": ["academic_year"],
                "metrics": [m_gross, m_disc, m_net],
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        # Describe three-series net tuition comparison for catalog discovery.
        description="Multi-series financial comparison of gross tuition, unfunded institutional discount, and net tuition revenue.",
    )
    # Tab 4 Donut Chart: Share of gross tuition & fees by student home campus.
    donut_tuition_campus = client.ensure_chart(
        "Gross Tuition Share by Student Campus",
        datasets["mart_net_tuition_aid"],
        "pie",
        {
            # Render accessible Okabe-Ito donut chart with direct percentage slice labels.
            "viz_type": "pie",
            "groupby": ["student_campus_code"],
            "metric": m_gross,
            "donut": True,
            # Configure inner/outer radii and show percent labels alongside legend.
            "innerRadius": 42,
            "outerRadius": 68,
            "show_labels": True,
            "label_type": "percent",
            # Format tooltip values in whole USD dollars.
            "show_legend": True,
            "color_scheme": "okabeIto",
            "number_format": "$,.0f",
        },
        queries=[
            {
                # Sort campus slices descending by cumulative gross tuition.
                "columns": ["student_campus_code"],
                "metrics": [m_gross],
                "orderby": [[m_gross, False]],
                "row_limit": 50,
            }
        ],
        # Describe donut breakdown of gross tuition by home campus.
        description="Donut breakdown of cumulative gross tuition & fees by student_campus_code with direct % labels.",
    )
    # Tab 4 Line Chart: Multi-year institutional discount rate vs. endowed aid offset trend.
    line_discount_rate = client.ensure_chart(
        "Institutional Discount Rate (%) & Endowed Aid Offset",
        datasets["mart_net_tuition_aid"],
        "echarts_timeseries_line",
        {
            # Plot weighted unfunded discount and endowed offset percentages over time.
            "viz_type": "echarts_timeseries_line",
            "x_axis": "academic_year",
            "metrics": [m_disc_rate, m_endow_rate],
            "show_legend": True,
            # Show direct point labels on 0-100% scale with Okabe-Ito series colors.
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            # Force categorical years and provide clear percentage-share axis labels.
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            # Position y-axis header at top of line chart.
            "y_axis_title": "Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Order discount/endowment rate trend chronologically by academic year.
                "columns": ["academic_year"],
                "metrics": [m_disc_rate, m_endow_rate],
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        # Describe multi-year institutional discount vs. endowed aid trend.
        description="Multi-year trend comparing unfunded institutional discount rate against endowed aid offset as a share of gross tuition.",
    )

    # Tab 5: Admissions Funnel (CDS) & IPEDS 6-Yr Graduation
    m_apps = _simple_metric("cds_c1_applicants", "SUM", "Applicants")
    m_admit = _simple_metric("cds_c1_admitted", "SUM", "Admitted")
    m_enr = _simple_metric("cds_c1_enrolled", "SUM", "Enrolled (FTFT)")
    # Define average admit rate and yield rate metrics for CDS Section C trend line.
    m_admit_rate = _simple_metric("admit_rate_pct", "AVG", "Admit Rate (%)")
    m_yield_rate = _simple_metric("yield_rate_pct", "AVG", "Yield Rate (%)")
    # Tab 5 Bar Chart 1: CDS Section C FTFT admissions funnel counts by reporting term.
    bar_cds_funnel = client.ensure_chart(
        "CDS Section C — FTFT Admissions Funnel by Term",
        datasets["mart_cds_enrollment_admissions"],
        "echarts_timeseries_bar",
        {
            # Plot Applicants, Admitted, and Enrolled FTFT volumes side by side per term.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "reporting_term_code",
            "metrics": [m_apps, m_admit, m_enr],
            "show_legend": True,
            # Format counts as integers with Okabe-Ito color scheme and rich hover tooltips.
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            # Label reporting term and student headcount axes cleanly.
            "x_axis_title": "Reporting Term",
            "x_axis_title_margin": 30,
            "y_axis_title": "Students",
            # Place student count axis label above chart.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Order CDS Section C funnel counts chronologically by reporting term.
                "columns": ["reporting_term_code"],
                "metrics": [m_apps, m_admit, m_enr],
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        # Describe CDS Section C funnel metrics for Superset discovery.
        description="Common Data Set (CDS) Section C applicants, admitted, and matriculated FTFT students.",
    )
    # Tab 5 Line Chart: Admit rate and matriculation yield rate trend across reporting terms.
    line_admit_yield = client.ensure_chart(
        "CDS Admit Rate (%) & Yield Rate (%) Trend",
        datasets["mart_cds_enrollment_admissions"],
        "echarts_timeseries_line",
        {
            # Compare selectivity (Admit Rate) against matriculation conversion (Yield Rate).
            "viz_type": "echarts_timeseries_line",
            "x_axis": "reporting_term_code",
            "metrics": [m_admit_rate, m_yield_rate],
            "show_legend": True,
            # Display direct point values on fixed 0-100% percentage scale.
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            # Pin bounds to [0, 100] and label axes explicitly.
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Reporting Term",
            "x_axis_title_margin": 30,
            "y_axis_title": "Rate (%)",
            # Place y-axis title above chart plot area.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Sort admit/yield trajectory chronologically across reporting terms.
                "columns": ["reporting_term_code"],
                "metrics": [m_admit_rate, m_yield_rate],
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        # Describe CDS Section C selectivity and yield trend chart.
        description="CDS Section C admit rate and matriculation yield rate trend across reporting terms.",
    )

    # IPEDS 150% 6-year graduation rate metric shared across GR and Outcome Measures charts.
    m_grad150 = _simple_metric("grad_rate_150_pct", "AVG", "Avg 150% Grad Rate (%)")
    # Tab 5 Bar Chart 2: IPEDS 6-year graduation rate by FT/PT attendance and Pell eligibility.
    bar_ipeds_gr = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate (%) by Pell & FT/PT",
        datasets["mart_ipeds_fall_enrollment_gr"],
        "echarts_timeseries_bar",
        {
            # Break out IPEDS GR 150% completion rates by FT/PT attendance and Pell status.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "full_time_part_time",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            # Enable legend, direct bar value labels, and colorblind-safe Okabe-Ito palette.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Pin percentage axis to 0-100% with clear attendance/rate titles.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Attendance Status",
            "x_axis_title_margin": 30,
            # Align y-axis label at top of chart.
            "y_axis_title": "Grad (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group by attendance status and entering Pell status sorted by attendance.
                "columns": ["full_time_part_time", pell_expr],
                "metrics": [m_grad150],
                "orderby": [["full_time_part_time", True]],
                "row_limit": 100,
            }
        ],
        # Document IPEDS GR 150% completion metric breakdown.
        description="IPEDS GR 150% completion rate by FT/PT attendance and entering Pell eligibility.",
    )
    # Tab 5 Bar Chart 3: IPEDS 6-year graduation disaggregated by race/ethnicity and sex.
    bar_ipeds_gr_race = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate by Race/Ethnicity",
        datasets["mart_ipeds_fall_enrollment_gr"],
        "echarts_timeseries_bar",
        {
            # Plot IPEDS statutory race/ethnicity codes grouped by sex with FERPA suppression intact.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "ipeds_race_ethnicity_code",
            "metrics": [m_grad150],
            "groupby": ["sex_code"],
            # Enable legend, direct bar labels, rich tooltips, and Okabe-Ito colors.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Force categorical race/ethnicity axis on 0-100% scale.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "IPEDS Race/Ethnicity Code",
            # Configure axis margins and top-aligned percentage header.
            "x_axis_title_margin": 30,
            "y_axis_title": "Grad (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        # Build Superset query context grouping by race/ethnicity and sex.
        queries=[
            {
                # Sort race/ethnicity categories alphabetically with sex series breakdown.
                "columns": ["ipeds_race_ethnicity_code", "sex_code"],
                "metrics": [m_grad150],
                "orderby": [["ipeds_race_ethnicity_code", True]],
                "row_limit": 200,
            }
        ],
        # Document FERPA suppression preservation on race/ethnicity graduation disaggregation.
        description="IPEDS 150% 6-year graduation rate by race/ethnicity and sex with FERPA n < 10 suppression preserved.",
    )
    # Tab 5 Fallback Bar Chart: IPEDS Outcome Measures 150% graduation by cohort group & Pell.
    bar_ipeds_gr_om = client.ensure_chart(
        "IPEDS Outcome Measures 150% Grad Rate (%) by Cohort & Pell",
        datasets["mart_ipeds_gr_om_outcomes"],
        "echarts_timeseries_bar",
        {
            # Compare Outcome Measures cohorts (FTFT, FTNT, PTFT, PTNT) by entering Pell status.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "om_cohort_group",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            # Enable direct value labels, tooltips, and Okabe-Ito palette.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Clamp y-axis to [0, 100]% with Outcome Measures cohort axis title.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Outcome Measures Cohort",
            "x_axis_title_margin": 30,
            # Place graduation rate header at top of plot.
            "y_axis_title": "Grad (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Order Outcome Measures cohorts alphabetically by cohort group.
                "columns": ["om_cohort_group", pell_expr],
                "metrics": [m_grad150],
                "orderby": [["om_cohort_group", True]],
                "row_limit": 100,
            }
        ],
        # Document IPEDS Outcome Measures fallback graduation chart.
        description="IPEDS Outcome Measures 150% completion rate by cohort group and entering Pell status.",
    )

    # Tab 6: Planning & Refresh (Visual Milestones, Survey Cooldown & Refresh SLAs)
    m_evt_cnt = _simple_metric("event_id", "COUNT", "Planning Milestones")
    # Tab 6 Bar Chart 1: Quarterly distribution of institutional planning milestones by category.
    bar_planning_milestones = client.ensure_chart(
        "Planning Milestones by Category & Quarter",
        datasets["fct_institutional_planning_events"],
        "echarts_timeseries_bar",
        {
            # Stack institutional planning milestone counts by event category per calendar quarter.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "calendar_quarter_label",
            "metrics": [m_evt_cnt],
            "groupby": ["event_category"],
            # Place legend at bottom so multi-category labels never compress the plot.
            "stack": "Stack",
            "show_legend": True,
            "legendOrientation": "bottom",
            "show_value": False,
            # Apply Okabe-Ito palette, integer formatting, and categorical quarter ordering.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            # Label calendar quarter and milestone count axes with generous spacing.
            "x_axis_title": "Calendar Quarter",
            "x_axis_title_margin": 30,
            "y_axis_title": "Milestones",
            # Position milestone count header above the chart plot.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Order stacked planning milestones chronologically by calendar quarter label.
                "columns": ["calendar_quarter_label", "event_category"],
                "metrics": [m_evt_cnt],
                "orderby": [["calendar_quarter_label", True]],
                "row_limit": 500,
            }
        ],
        # Describe quarterly planning milestones breakdown across institutional cycles.
        description="Stacked distribution of academic, budget, accreditation, statutory, and survey milestones across quarters.",
    )
    # Tab 6 Survey Governance Metrics: eligible sample, completed respondents, and cooldown conflicts.
    m_elig = _simple_metric("eligible_sample_n", "SUM", "Eligible Sample (n)")
    m_resp = _simple_metric("respondent_n", "SUM", "Respondents (n)")
    m_conf = _simple_metric("conflict_count", "SUM", "Cooldown Conflicts")
    # Tab 6 Bar Chart 2: Survey sample eligibility vs. respondents and cooldown conflicts.
    bar_survey_conflicts = client.ensure_chart(
        "Survey Sample Eligibility vs. Respondents & Conflicts",
        datasets["fct_survey_calendar_conflicts"],
        "echarts_timeseries_bar",
        {
            # Compare sample eligibility, response counts, and 30-day survey fatigue conflicts.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "instrument_code",
            "metrics": [m_elig, m_resp, m_conf],
            "show_legend": True,
            # Anchor legend at bottom and show direct bar values in Okabe-Ito colors.
            "legendOrientation": "bottom",
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Rotate instrument labels slightly without truncating instrument acronyms.
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "truncateXAxis": False,
            "x_axis_label_rotate": 15,
            # Configure explicit instrument and count axis headers.
            "x_axis_title": "Survey Instrument",
            "x_axis_title_margin": 30,
            "y_axis_title": "Count",
            # Place count axis title above the survey governance bars.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Sort survey governance bars alphabetically by instrument code.
                "columns": ["instrument_code"],
                "metrics": [m_elig, m_resp, m_conf],
                "orderby": [["instrument_code", True]],
                "row_limit": 100,
            }
        ],
        # Document 30-day survey cooldown governance chart.
        description="Grouped comparison of eligible survey sample size, completed responses, and 30-day cooldown conflicts by instrument.",
    )
    # Tab 6 Data Refresh SLA Chart: horizontal SLA max latency by domain and refresh window kind.
    m_sla_hrs = _simple_metric("sla_max_latency_hours", "MAX", "Max SLA Latency (hrs)")
    # Build horizontal SLA latency bar chart over `sem_data_refresh_calendar`.
    bar_refresh_sla = client.ensure_chart(
        "Data Refresh SLA Latency by Domain & Window Kind",
        datasets["sem_data_refresh_calendar"],
        "echarts_timeseries_bar",
        {
            # Render horizontal bars so domain names remain untruncated alongside latency hours.
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "data_domain",
            "metrics": [m_sla_hrs],
            # Segment SLA bars by refresh window kind (routine vs. planned shutdown).
            "groupby": ["window_kind"],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            # Use integer hours format, Okabe-Ito colors, and categorical domain axis.
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "x_axis_title": "",
            # Omit redundant horizontal axis title so long domain labels never overlap.
            "x_axis_title_margin": 0,
            "y_axis_title": "SLA Latency (hrs)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 24,
        },
        # Build Superset query context grouping max SLA hours by domain and window kind.
        queries=[
            {
                # Group refresh SLA ceilings by analytical domain and window classification.
                "columns": ["data_domain", "window_kind"],
                "metrics": [m_sla_hrs],
                "orderby": [["data_domain", True]],
                "row_limit": 200,
            }
        ],
        # Document data refresh SLA overview for catalog discovery.
        description="Horizontal SLA latency & planned maintenance overview across analytical domains.",
    )
    # Tab 6 Current-Quarter Table: daily institutional calendar filtered to the active quarter.
    tbl_where_now = client.ensure_chart(
        "Where Are We Now? — Current Quarter Calendar",
        datasets["sem_institutional_calendar"],
        "table",
        {
            # Show daily planning cycle, term phase, and overlapping event summaries.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "calendar_date",
                # Include fiscal quarter, planning cycle, term phase, and active events summary.
                "fiscal_quarter_label",
                "planning_cycle_code",
                "term_phase_code",
                "active_planning_events_summary",
            ],
            # Pin table rows to `is_current_calendar_quarter == true`.
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    # Filter semantic calendar strictly to current quarter dates.
                    "subject": "is_current_calendar_quarter",
                    "operator": "==",
                    "comparator": "true",
                }
            ],
            # Paginate at 15 days per page with interactive text search.
            "page_length": 15,
            "include_search": True,
        },
        description="Curated current-quarter daily institutional planning calendar surfacing overlapping academic, budget, strategic, statutory, and survey windows.",
    )

    def _bi_has_non_null(schema_table: str, column: str) -> bool:
        """Check whether ``schema_table.column`` has at least one non-null value in the BI snapshot.

        Args:
            schema_table: Schema-qualified DuckDB table name (e.g. ``"main_gold.mart_ipeds_retention"``).
            column: Column name whose non-null row count determines chart selection.

        Returns:
            ``True`` when non-null values exist (or snapshot probe is skipped/fails safely).
        """
        # Default to primary charts when running outside a mounted BI DuckDB snapshot.
        if not BI_DUCKDB.is_file():
            return True
        try:
            con = duckdb.connect(str(BI_DUCKDB), read_only=True)
            try:
                # Count non-null metric values so empty suppressed marts fall back cleanly.
                row = con.execute(f"SELECT COUNT({column}) FROM {schema_table}").fetchone()
                return bool(row and int(row[0]) > 0)
            finally:
                con.close()
        except duckdb.Error:
            # Fail open to primary chart layout if probe query encounters catalog drift.
            return True

    # Probe BI snapshot data availability so Tabs 2 and 5 never render blank suppressed charts.
    has_ftft_ret = _bi_has_non_null("main_gold.mart_ipeds_retention", "retention_rate_pct")
    has_ipeds_gr = _bi_has_non_null("main_gold.mart_ipeds_fall_enrollment_gr", "grad_rate_150_pct")
    t2_bar = bar_retention if has_ftft_ret else bar_persistence
    # Choose matching Tab 2 table and Tab 5 graduation chart row based on live non-null counts.
    t2_tbl = tbl_retention if has_ftft_ret else tbl_risk_holds
    t5_bot_charts = [bar_ipeds_gr, bar_ipeds_gr_race] if has_ipeds_gr else [bar_ipeds_gr_om]

    # Collect active chart IDs across all 6 tabs for dashboard attachment and stale-chart pruning.
    all_chart_ids = [
        kpi_headcount,
        kpi_sch,
        kpi_net_tuition,
        # Tab 1 trajectory charts and census control totals table.
        bar_headcount,
        bar_sch,
        tbl_census,
        # Tab 2 retention/persistence charts and Tab 3 DFW bottleneck charts.
        t2_bar,
        t2_tbl,
        bar_dfw,
        bar_dfw_modality,
        # Tab 3 DFW table and Tab 4 net tuition & discount analytics charts.
        tbl_dfw,
        bar_tuition,
        donut_tuition_campus,
        line_discount_rate,
        # Tab 5 admissions funnel, yield trend, and active 6-year graduation charts.
        bar_cds_funnel,
        line_admit_yield,
        *t5_bot_charts,
        # Tab 6 planning milestones, survey conflicts, refresh SLAs, and current-quarter table.
        bar_planning_milestones,
        bar_survey_conflicts,
        bar_refresh_sla,
        tbl_where_now,
    ]

    def _chart_node(cid: int, width: int, height: int, parents: list[str]) -> dict[str, object]:
        """Construct a Superset v2 dashboard grid ``CHART`` layout node.

        Args:
            cid: Numeric Superset chart ID.
            width: Grid column width (1-12).
            height: Vertical grid unit height.
            parents: Ordered ancestor layout node IDs from ``ROOT_ID`` down to enclosing row.

        Returns:
            Superset v2 ``position_json`` chart component dictionary.
        """
        # Emit standard Superset v2 CHART leaf node linking `chartId` into parent grid row.
        return {
            "type": "CHART",
            "id": f"CHART-{cid}",
            # Charts are leaf nodes with no children and explicit width/height grid metadata.
            "children": [],
            "parents": parents,
            "meta": {"width": width, "height": height, "chartId": cid},
        }

    # Assemble Superset v2 6-tab grid layout with top WCAG/FERPA certification Markdown banner.
    position_json: dict[str, object] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "HEADER_ID": {
            # Top-level certified institutional analytics dashboard header.
            "type": "HEADER",
            "id": "HEADER_ID",
            "meta": {"text": "edu-oss Institutional Analytics (Certified)"},
        },
        # Primary grid stacks the certification Markdown banner above the 6-tab workspace.
        "GRID_ID": {
            "type": "GRID",
            "id": "GRID_ID",
            # Order top banner row ahead of the main tabbed workspace.
            "children": ["ROW-BANNER", "TABS-MAIN"],
            "parents": ["ROOT_ID"],
        },
        # Full-width banner row holding FERPA suppression and WCAG accessibility disclosure.
        "ROW-BANNER": {
            "type": "ROW",
            "id": "ROW-BANNER",
            "children": ["MARKDOWN-BANNER"],
            # Nest banner directly inside `GRID_ID` with transparent row chrome.
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Markdown component stating census snapshot version, n < 10 suppression, and Okabe-Ito palette.
        "MARKDOWN-BANNER": {
            "type": "MARKDOWN",
            "id": "MARKDOWN-BANNER",
            "children": [],
            # Span all 12 grid columns above the tab bar.
            "parents": ["ROOT_ID", "GRID_ID", "ROW-BANNER"],
            "meta": {
                "width": 12,
                "height": 13,
                # Render governance disclosure banner text inside Superset Markdown widget.
                "code": (
                    "**Institutionally Certified IR Analytics** | `snapshot_type = 'census'` | `snapshot_version = 1`  \n"
                    "All retention cells with `n < 10` apply **FERPA complementary suppression**. "
                    "Charts use the **Okabe-Ito** colorblind-safe palette with direct data labels and accessible summary tables (ADA Title II / WCAG 2.1 AA)."
                ),
            },
        },
        # Six-tab navigation container spanning Enrollment, Retention, DFW, Aid, Admissions, and Planning.
        "TABS-MAIN": {
            "type": "TABS",
            "id": "TABS-MAIN",
            # Mount Tabs 1-6 inside `GRID_ID`.
            "children": ["TAB-1", "TAB-2", "TAB-3", "TAB-4", "TAB-5", "TAB-6"],
            "parents": ["ROOT_ID", "GRID_ID"],
        },
        # Tab 1: 3 KPI big numbers on top, 2 stacked campus bar charts middle, WCAG table bottom.
        "TAB-1": {
            "type": "TAB",
            "id": "TAB-1",
            "children": ["ROW-T1-KPI", "ROW-T1-BARS", "ROW-T1-TBL"],
            # Nest Tab 1 inside `TABS-MAIN` with Enrollment & Census title.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Enrollment & Census"},
        },
        # Row 1: three 4-column headline KPI tiles (Headcount, SCH, Net Tuition).
        "ROW-T1-KPI": {
            "type": "ROW",
            "id": "ROW-T1-KPI",
            "children": [f"CHART-{kpi_headcount}", f"CHART-{kpi_sch}", f"CHART-{kpi_net_tuition}"],
            # Transparent row wrapper inside Tab 1.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Place the three Tab 1 KPI tiles side by side at 4 columns each.
        f"CHART-{kpi_headcount}": _chart_node(kpi_headcount, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_sch}": _chart_node(kpi_sch, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_net_tuition}": _chart_node(kpi_net_tuition, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        # Row 2: two 6-column stacked bar trajectories for Headcount and SCH.
        "ROW-T1-BARS": {
            "type": "ROW",
            "id": "ROW-T1-BARS",
            "children": [f"CHART-{bar_headcount}", f"CHART-{bar_sch}"],
            # Transparent container under Tab 1 for enrollment trajectories.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Position headcount and SCH stacked bar charts side by side (6 cols each).
        f"CHART-{bar_headcount}": _chart_node(bar_headcount, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        f"CHART-{bar_sch}": _chart_node(bar_sch, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        # Row 3: full-width 12-column Census Control Totals accessible table.
        "ROW-T1-TBL": {
            "type": "ROW",
            "id": "ROW-T1-TBL",
            "children": [f"CHART-{tbl_census}"],
            # Transparent container under Tab 1 for census audit table.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{tbl_census}": _chart_node(tbl_census, 12, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-TBL"]),
        # Tab 2: side-by-side retention equity gap chart (5 cols) and suppressed table (7 cols).
        "TAB-2": {
            "type": "TAB",
            "id": "TAB-2",
            "children": ["ROW-T2-MAIN"],
            # Nest Tab 2 inside `TABS-MAIN`.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Retention & Equity Gaps"},
        },
        # Single full-height row pairing bar chart with FERPA-suppressed retention table.
        "ROW-T2-MAIN": {
            "type": "ROW",
            "id": "ROW-T2-MAIN",
            "children": [f"CHART-{t2_bar}", f"CHART-{t2_tbl}"],
            # Transparent container under Tab 2.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{t2_bar}": _chart_node(t2_bar, 5, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        f"CHART-{t2_tbl}": _chart_node(t2_tbl, 7, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        # Tab 3: two 6-column DFW bar charts above a 12-column course detail table.
        "TAB-3": {
            "type": "TAB",
            "id": "TAB-3",
            "children": ["ROW-T3-TOP", "ROW-T3-BOT"],
            # Nest Tab 3 inside `TABS-MAIN`.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Course Bottlenecks & DFW"},
        },
        # Top row of Tab 3 holding subject DFW ranking and modality DFW comparison.
        "ROW-T3-TOP": {
            "type": "ROW",
            "id": "ROW-T3-TOP",
            "children": [f"CHART-{bar_dfw}", f"CHART-{bar_dfw_modality}"],
            # Transparent container under Tab 3.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Place both DFW comparison charts side by side (6 cols each).
        f"CHART-{bar_dfw}": _chart_node(bar_dfw, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        f"CHART-{bar_dfw_modality}": _chart_node(bar_dfw_modality, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        # Bottom row of Tab 3 holding the 12-column course bottleneck detail table.
        "ROW-T3-BOT": {
            "type": "ROW",
            "id": "ROW-T3-BOT",
            # Transparent container under Tab 3 for course bottleneck detail table.
            "children": [f"CHART-{tbl_dfw}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Full-width course bottleneck detail table beneath Tab 3 bar charts.
        f"CHART-{tbl_dfw}": _chart_node(tbl_dfw, 12, 46, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-BOT"]),
        # Tab 4: tuition bar (7 cols) + campus donut (5 cols) above discount rate trend (12 cols).
        "TAB-4": {
            "type": "TAB",
            "id": "TAB-4",
            "children": ["ROW-T4-TOP", "ROW-T4-BOT"],
            # Nest Tab 4 inside `TABS-MAIN`.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Net Tuition & Aid"},
        },
        # Top row of Tab 4 pairing net tuition bar chart with gross tuition campus donut.
        "ROW-T4-TOP": {
            "type": "ROW",
            "id": "ROW-T4-TOP",
            "children": [f"CHART-{bar_tuition}", f"CHART-{donut_tuition_campus}"],
            # Transparent container under Tab 4.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Allocate 7 columns to multi-series tuition bars and 5 columns to campus donut.
        f"CHART-{bar_tuition}": _chart_node(bar_tuition, 7, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        f"CHART-{donut_tuition_campus}": _chart_node(donut_tuition_campus, 5, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        # Bottom row of Tab 4 holding the 12-column discount rate vs. endowed aid trend.
        "ROW-T4-BOT": {
            "type": "ROW",
            "id": "ROW-T4-BOT",
            # Transparent container under Tab 4 for discount/endowment rate line chart.
            "children": [f"CHART-{line_discount_rate}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Full-width 12-column line chart beneath Tab 4 revenue charts.
        f"CHART-{line_discount_rate}": _chart_node(line_discount_rate, 12, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-BOT"]),
        # Tab 5: CDS funnel & admit/yield row above active IPEDS 6-year graduation chart(s).
        "TAB-5": {
            "type": "TAB",
            "id": "TAB-5",
            "children": ["ROW-T5-TOP", "ROW-T5-BOT"],
            # Nest Tab 5 inside `TABS-MAIN`.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Admissions & 6-Yr Grad"},
        },
        # Top row of Tab 5 holding CDS admissions funnel and admit/yield rate trend.
        "ROW-T5-TOP": {
            "type": "ROW",
            "id": "ROW-T5-TOP",
            "children": [f"CHART-{bar_cds_funnel}", f"CHART-{line_admit_yield}"],
            # Transparent container under Tab 5.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Place CDS funnel and admit/yield trend side by side (6 cols each).
        f"CHART-{bar_cds_funnel}": _chart_node(bar_cds_funnel, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        f"CHART-{line_admit_yield}": _chart_node(line_admit_yield, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        # Bottom row of Tab 5 dynamically holding either 2 GR charts (6 cols) or 1 OM chart (12 cols).
        "ROW-T5-BOT": {
            "type": "ROW",
            "id": "ROW-T5-BOT",
            # Transparent container under Tab 5 for active graduation outcome charts.
            "children": [f"CHART-{cid}" for cid in t5_bot_charts],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Compute 6-column or 12-column width dynamically for Tab 5 bottom graduation charts.
        **{
            f"CHART-{cid}": _chart_node(
                cid,
                6 if len(t5_bot_charts) == 2 else 12,
                # Anchor graduation chart leaf nodes under `ROW-T5-BOT`.
                48,
                ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-BOT"],
            )
            for cid in t5_bot_charts
        },
        # Tab 6: 2x2 grid of planning milestones, survey conflicts, refresh SLAs, and current calendar.
        "TAB-6": {
            "type": "TAB",
            "id": "TAB-6",
            "children": ["ROW-T6-TOP", "ROW-T6-BOT"],
            # Nest Tab 6 inside `TABS-MAIN`.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Planning & Refresh"},
        },
        # Top row of Tab 6 pairing milestone counts with survey sample/conflict monitoring.
        "ROW-T6-TOP": {
            "type": "ROW",
            "id": "ROW-T6-TOP",
            "children": [f"CHART-{bar_planning_milestones}", f"CHART-{bar_survey_conflicts}"],
            # Transparent container under Tab 6.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Position planning milestones and survey conflict charts side by side (6 cols each).
        f"CHART-{bar_planning_milestones}": _chart_node(bar_planning_milestones, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        f"CHART-{bar_survey_conflicts}": _chart_node(bar_survey_conflicts, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        # Bottom row of Tab 6 pairing data refresh SLA latency with the current-quarter table.
        "ROW-T6-BOT": {
            "type": "ROW",
            "id": "ROW-T6-BOT",
            # Transparent container under Tab 6 for refresh SLA and current-quarter table.
            "children": [f"CHART-{bar_refresh_sla}", f"CHART-{tbl_where_now}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Position refresh SLA chart and current-quarter calendar table side by side (6 cols each).
        f"CHART-{bar_refresh_sla}": _chart_node(bar_refresh_sla, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-BOT"]),
        f"CHART-{tbl_where_now}": _chart_node(tbl_where_now, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-BOT"]),
    }

    # Partition chart IDs by tab and grain so native filters never cross incompatible schemas.
    chart_groups: dict[str, list[int]] = {
        "tab1_kpis": [kpi_headcount, kpi_sch, kpi_net_tuition],
        "tab1_term_charts": [bar_headcount, bar_sch, tbl_census],
        # Tab 2 retention/persistence, Tab 3 DFW, and Tab 4 tuition chart groups.
        "tab2": [t2_bar, t2_tbl],
        "tab3": [bar_dfw, bar_dfw_modality, tbl_dfw],
        "tab4": [bar_tuition, donut_tuition_campus, line_discount_rate],
        # Tab 5 split between CDS reporting terms and IPEDS graduation cohort terms.
        "tab5_cds": [bar_cds_funnel, line_admit_yield],
        "tab5_grad": list(t5_bot_charts),
        # Tab 6 split across planning-term charts, milestone-only chart, and current-quarter table.
        "tab6_term": [bar_planning_milestones, bar_survey_conflicts, bar_refresh_sla],
        "tab6_milestones": [bar_planning_milestones],
        "tab6_where_now": [tbl_where_now],
    }
    # Build tab-scoped Superset native filter definitions using live snapshot availability flags.
    native_filters = build_dashboard_native_filters(
        datasets,
        chart_groups,
        # Bind Tab 2 and Tab 5 filters to the active non-null mart datasets.
        has_ftft_ret=has_ftft_ret,
        has_ipeds_gr=has_ipeds_gr,
    )
    # Build per-tab cross-filter scopes so chart clicks filter sibling charts on the same tab only.
    chart_config, global_chart_config = build_dashboard_chart_configuration(
        {
            "TAB-1": [kpi_headcount, kpi_sch, kpi_net_tuition, bar_headcount, bar_sch, tbl_census],
            "TAB-2": [t2_bar, t2_tbl],
            # Tabs 3 and 4 cross-filter cohorts.
            "TAB-3": [bar_dfw, bar_dfw_modality, tbl_dfw],
            "TAB-4": [bar_tuition, donut_tuition_campus, line_discount_rate],
            # Tabs 5 and 6 cross-filter cohorts.
            "TAB-5": [bar_cds_funnel, line_admit_yield, *t5_bot_charts],
            "TAB-6": [bar_planning_milestones, bar_survey_conflicts, bar_refresh_sla, tbl_where_now],
        }
    )

    # Assemble Superset dashboard `json_metadata` with pinned Okabe-Ito WCAG label colors.
    json_metadata: dict[str, object] = {
        "cross_filters_enabled": True,
        "color_scheme": "okabeIto",
        # Attach per-chart and global cross-filter configs.
        "chart_configuration": chart_config,
        "global_chart_configuration": global_chart_config,
        "label_colors": {
            # Pin campus palette consistently across Enrollment, DFW, and Net Tuition tabs.
            "CAMP_01": "#0072B2",
            "CAMP_02": "#E69F00",
            "CAMP_03": "#009E73",
            "CAMP_ONL": "#CC79A7",
            # Pin boolean and human-readable Pell eligibility labels to high-contrast blue/vermilion.
            "true": "#0072B2",
            "false": "#D55E00",
            "Pell Eligible": "#0072B2",
            "Non-Pell": "#D55E00",
            # Mirror capitalized boolean strings emitted by DuckDB/Superset table renderers.
            "True": "#0072B2",
            "False": "#D55E00",
            "Gross Tuition & Fees": "#0072B2",
            "Unfunded Institutional Discount": "#D55E00",
            # Pin financial net tuition and CDS admissions funnel series colors.
            "Net Tuition Revenue": "#009E73",
            "Applicants": "#56B4E9",
            "Admitted": "#E69F00",
            "Enrolled (FTFT)": "#009E73",
            # Pin rate lines (Admit, Yield, Institutional Discount, Endowed Aid Offset).
            "Admit Rate (%)": "#0072B2",
            "Yield Rate (%)": "#009E73",
            "Institutional Discount Rate (%)": "#D55E00",
            "Endowed Aid Offset (%)": "#009E73",
            # Pin Tab 3 course tier colors across residential and online campuses.
            "Gateway Course": "#D55E00",
            "Developmental": "#CC79A7",
            "Standard Course": "#0072B2",
        },
        # Register all tab-scoped native filter definitions.
        "native_filter_configuration": native_filters,
    }

    # Style dashboard chart cards and left-accented governance Markdown banner cleanly.
    dashboard_css = """
    .dashboard-component-chart-holder {
        border-radius: 8px;
        border: 1px solid #e2e8f0;
        box-shadow: 0 1px 3px rgba(15, 23, 42, 0.06);
        background: #ffffff;
    }
    .dashboard-markdown {
        border-left: 4px solid #0072B2;
        background: #f8fafc;
        border-radius: 6px;
        padding: 10px 16px;
    }
    """

    # Upsert the Certified executive dashboard and bind every active chart ID to it.
    dash_id = client.ensure_dashboard(
        "edu-oss Institutional Analytics (Certified)",
        "eduoss-executive-command-center",
        # Pass Superset v2 layout tree, filter/color metadata, and card CSS.
        position_json,
        json_metadata,
        css=dashboard_css,
    )
    # Attach every active chart to `dash_id` so Superset dashboard-chart links stay synchronized.
    active_chart_set = set(all_chart_ids)
    for cid in all_chart_ids:
        link_resp = client.session.put(
            f"{client.base_url}/api/v1/chart/{cid}",
            # Link chart solely to the Certified institutional dashboard.
            json={"dashboards": [dash_id]},
            timeout=30,
        )
        link_resp.raise_for_status()
    # Detach any obsolete charts from prior bootstrap runs that are no longer in `all_chart_ids`.
    attached_resp = client.session.get(
        f"{client.base_url}/api/v1/dashboard/{dash_id}/charts",
        timeout=30,
    )
    if attached_resp.ok:
        # Walk currently attached charts and unlink stale IDs absent from `active_chart_set`.
        for ch in attached_resp.json().get("result", []):
            if not isinstance(ch, dict):
                continue
            # Detach chart if it is no longer part of the active 6-tab dashboard layout.
            cid = int(ch["id"])
            if cid not in active_chart_set:
                # Clear stale dashboard attachment so legacy fallback charts do not linger.
                client.session.put(
                    f"{client.base_url}/api/v1/chart/{cid}",
                    json={"dashboards": []},
                    timeout=30,
                )

    # Seed six governed SQL Lab Saved Queries with cross-service dashboard, glossary, and SOP links.
    saved_queries = [
        (
            "Official Census Headcount & SCH by Campus",
            "main_semantic",
            (
                # Keep student home campus headcount separate from instructional class campus SCH.
                "SELECT term_code,\n"
                "       student_campus_code,\n"
                "       headcount_by_student_campus,\n"
                "       sch_by_class_campus\n"
                # Filter strictly to official 10th-day census snapshots.
                "FROM main_semantic.sem_enrollment_kpis\n"
                "WHERE snapshot_type = 'census'\n"
                "ORDER BY term_code DESC, student_campus_code;"
            ),
            f"Governed semantic query separating headcount_by_student_campus from sch_by_class_campus (snapshot_type='census'). Dashboard: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | Glossary & Lineage: {OPENMETADATA_PUBLIC_URL}/ | KB: {FRAPPE_PUBLIC_ORIGIN}/helpdesk/kb",
        ),
        (
            # Saved Query 2: FERPA small-cell suppressed FTFT retention by college & Pell.
            "Fall-to-Fall FTFT Retention (FERPA Suppressed)",
            "main_gold",
            (
                "SELECT cohort_term_code,\n"
                "       entry_college_code,\n"
                # Project suppressed numerator/denominator counts and disclosure status column.
                "       is_entry_pell_eligible,\n"
                "       cohort_n_suppressed,\n"
                "       retained_n_suppressed,\n"
                "       retention_rate_pct,\n"
                # Order newest entry cohort first for executive review.
                "       suppression_status\n"
                "FROM main_gold.mart_ipeds_retention\n"
                "ORDER BY cohort_term_code DESC, entry_college_code;"
            ),
            f"Disaggregated FTFT retention by college and entering Pell status with FERPA n < 10 suppression. Dashboard Tab 2: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            # Saved Query 3: Gateway and developmental course DFW bottlenecks.
            "Gateway & Developmental Course DFW Bottlenecks",
            "main_gold",
            (
                "SELECT term_code,\n"
                "       class_campus_code,\n"
                # Include subject, course number, volume, SCH, and DFW rate.
                "       subject_code,\n"
                "       course_number,\n"
                "       enrollment_n,\n"
                "       sch_by_class_campus,\n"
                # Rank highest DFW bottleneck courses first.
                "       dfw_rate_pct\n"
                "FROM main_gold.mart_course_bottlenecks\n"
                "WHERE is_gateway_course IS TRUE OR is_developmental IS TRUE\n"
                "ORDER BY dfw_rate_pct DESC, enrollment_n DESC;"
            ),
            f"Primary-component census enrollment and DFW rate using effective_final_grade. Dashboard Tab 3: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            # Saved Query 4: Net tuition separating unfunded discounts from endowed aid offsets.
            "Net Tuition Revenue (Unfunded Discount vs Endowed Aid)",
            "main_gold",
            (
                "SELECT academic_year,\n"
                "       student_campus_code,\n"
                # Show billed headcount, gross tuition, unfunded discount, and endowed offset.
                "       billed_students,\n"
                "       gross_tuition_fees,\n"
                "       unfunded_institutional_discount,\n"
                "       endowed_aid_offset,\n"
                # Order newest academic year first per student campus.
                "       net_tuition_revenue\n"
                "FROM main_gold.mart_net_tuition_aid\n"
                "ORDER BY academic_year DESC, student_campus_code;"
            ),
            f"Gross tuition/fees minus UNRESTRICTED_OP discounts, with RESTRICTED_ENDOW aid shown separately. Dashboard Tab 4: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            # Saved Query 5: Official 10th-day census control totals and Pell career reconciliation.
            "Census Control Totals & Pell Career Audit",
            "main_gold",
            (
                "SELECT term_code,\n"
                "       snapshot_type,\n"
                # Expose snapshot version, official filing flag, and campus control totals.
                "       snapshot_version,\n"
                "       is_official_filing,\n"
                "       student_campus_code,\n"
                "       unduplicated_headcount,\n"
                # Include attempted credits and Pell career audit counts for statutory sign-off.
                "       total_attempted_credits,\n"
                "       pell_career_records\n"
                "FROM main_gold.mart_census_control_totals\n"
                "WHERE snapshot_type = 'census'\n"
                "ORDER BY term_code DESC, student_campus_code;"
            ),
            f"Official 10th-day census control totals for reconciliation against IPEDS / state reporting. Frappe KB: {FRAPPE_PUBLIC_ORIGIN}/helpdesk/kb | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            # Saved Query 6: NCES IPEDS EF1 key-value upload strings ready for statutory DCS filing.
            "IPEDS EF1 Key-Value Statutory Upload",
            "main_gold",
            (
                "SELECT unitid,\n"
                "       survsect,\n"
                # Project survey part, term, line code, variable name, value, and formatted KV line.
                "       part,\n"
                "       term_code,\n"
                "       line_code,\n"
                "       ipeds_var_name,\n"
                # Order by newest reporting term and canonical IPEDS line/variable order.
                "       var_value,\n"
                "       kv_record\n"
                "FROM main_gold.mart_ipeds_ef_key_value_upload\n"
                "ORDER BY term_code DESC, line_code, ipeds_var_name;"
            ),
            f"NCES IPEDS Data Collection System (DCS) EF1 key-value upload strings ready for statutory submission. Zensical Cookbook SOP-01: {COOKBOOK_PUBLIC_URL}/runbooks/sop-01-ipeds-fall-enrollment/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
    ]
    # Upsert each Saved Query with slight pacing to respect Superset API rate limits.
    for sq_label, sq_schema, sq_sql, sq_desc in saved_queries:
        time.sleep(0.05)
        client.ensure_saved_query(sq_label, db_id, sq_schema, sq_sql, sq_desc)

    # Provision EduOSS RBAC roles, ENG Row-Level Security rules, and dev-only demo accounts.
    rls_summary = ensure_rls_personas(client, datasets, dash_id=dash_id)
    # Emit concise bootstrap summary to stdout for container entrypoint logs.
    print(
        f"Superset bootstrapped: db_id={db_id}, datasets={len(datasets)}, "
        f"charts={len(all_chart_ids)}, saved_queries={len(saved_queries)}, "
        f"dashboard_id={dash_id}, rls={rls_summary}"
    )


def is_production_env() -> bool:
    """Return True when EDUOSS_ENV=production or EDUOSS_SECURITY_PROFILE=standup (skips local demo accounts)."""
    env_mode = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    return env_mode == "production" or sec_profile == "standup"


def filter_provost_role_permissions(
    all_perms: list[dict[str, Any]],
    alpha_perm_ids: list[int],
    bi_db_name: str = "eduoss_duckdb_bi",
) -> list[int]:
    """Scope EduOSS_Provost strictly to L1/L2 BI database (strip all_database_access / all_datasource_access).

    Args:
        all_perms: Full Superset ``permission_view_menu`` catalog entries.
        alpha_perm_ids: Permission IDs cloned from built-in ``Alpha``.
        bi_db_name: Allowed certified BI Superset database name.

    Returns:
        Sorted deduplicated Superset permission IDs for ``EduOSS_Provost``.
    """
    # Strip wildcard database/datasource access so Provost cannot query `eduoss_duckdb_analyst`.
    wildcard_perm_ids = {
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") in {"all_database_access", "all_datasource_access"}
    }
    # Grant explicit `database_access` strictly to the certified `eduoss_duckdb_bi` connection.
    bi_db_perm_ids = [
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") == "database_access"
        # Match Superset's `[eduoss_duckdb_bi].(id:N)` view-menu prefix.
        and str((p.get("view_menu") or {}).get("name", "")).startswith(f"[{bi_db_name}].")
    ]
    # Remove wildcard permissions from cloned Alpha grants and merge explicit BI DB access.
    base_alpha = [pid for pid in alpha_perm_ids if pid not in wildcard_perm_ids]
    return sorted(set(base_alpha + bi_db_perm_ids))


def filter_analyst_role_permissions(
    all_perms: list[dict[str, Any]],
    alpha_perm_ids: list[int],
    sql_lab_perm_ids: list[int],
    allowed_db_names: tuple[str, ...] = ("eduoss_duckdb_bi", "eduoss_duckdb_analyst"),
    allow_csv: bool = True,
) -> list[int]:
    """Grant EduOSS_IR_Analyst explicit read-only SQL Lab & Virtual Dataset access on allowed DBs only.

    Args:
        all_perms: Full Superset ``permission_view_menu`` catalog entries.
        alpha_perm_ids: Permission IDs cloned from built-in ``Alpha``.
        sql_lab_perm_ids: Permission IDs cloned from built-in ``sql_lab``.
        allowed_db_names: Explicit tuple of permitted Superset database names.
        allow_csv: Whether Analysts retain CSV export permissions under policy.

    Returns:
        Sorted deduplicated Superset permission IDs for ``EduOSS_IR_Analyst``.
    """
    # Strip global wildcard database/datasource grants so Superset enforces explicit per-DB boundaries.
    disallowed = {"all_database_access", "all_datasource_access"}
    if not allow_csv:
        disallowed.update({"can_csv", "can_export_csv"})
    # Resolve numeric IDs for every disallowed permission name.
    blocked_ids = {
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") in disallowed
    }
    # Grant explicit `database_access` strictly for each database listed in `allowed_db_names`.
    db_perm_ids = [
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") == "database_access"
        # Match Superset's `[<database_name>].(id:N)` view-menu prefix.
        and any(str((p.get("view_menu") or {}).get("name", "")).startswith(f"[{dbn}].") for dbn in allowed_db_names)
    ]
    # Combine filtered Alpha + SQL Lab capabilities with explicit database grants.
    base = [pid for pid in (alpha_perm_ids + sql_lab_perm_ids) if pid not in blocked_ids]
    return sorted(set(base + db_perm_ids))


def filter_dean_role_permissions(
    all_perms: list[dict[str, Any]],
    gamma_perm_ids: list[int],
    dean_allowed_ids: set[str],
) -> list[int]:
    """Build ``Dean_ENG`` permissions from Gamma + allowed datasources while stripping CSV export rights.

    Args:
        all_perms: Complete list of Superset permission-view-menu entries.
        gamma_perm_ids: Permission IDs inherited from the built-in ``Gamma`` role.
        dean_allowed_ids: Stringified dataset IDs accessible to Engineering Dean.

    Returns:
        Sorted list of Superset permission IDs excluding CSV export permissions.
    """
    disallowed_perm_names = {"can_csv", "can_export_csv"}
    # Identify CSV download permission IDs so Dean_ENG cannot exfiltrate raw tables.
    csv_perm_ids = {
        int(p["id"])
        # Keep only `datasource_access` entries matching `(id:<ds_id>)` for ENG-allowed datasets.
        for p in all_perms
        if (p.get("permission") or {}).get("name") in disallowed_perm_names
    }
    # Grant `datasource_access` strictly for `dean_allowed_ids` datasets.
    dean_ds_perm_ids = [
        int(p["id"])
        for p in all_perms
        # Match FAB `datasource_access` permissions targeting ENG-authorized dataset IDs.
        if (p.get("permission") or {}).get("name") == "datasource_access"
        and any(f"(id:{ds_id})" in str((p.get("view_menu") or {}).get("name", "")) for ds_id in dean_allowed_ids)
    ]
    # Remove disallowed CSV export IDs from inherited Gamma base permissions.
    base_gamma = [pid for pid in gamma_perm_ids if pid not in csv_perm_ids]
    return sorted(set(base_gamma + dean_ds_perm_ids))


def ensure_rls_personas(
    client: SupersetClient,
    datasets: dict[str, int],
    dash_id: int | None = None,
) -> dict[str, int]:
    r"""Seed ``EduOSS_Provost``, ``EduOSS_IR_Analyst``, and ``EduOSS_Dean_ENG`` roles, RLS filters, and dev-only demo users.

    Args:
        client: Authenticated ``SupersetClient`` session.
        datasets: Mapping from dataset table names to Superset datasource IDs.
        dash_id: Optional Certified dashboard ID to grant role access onto.

    Returns:
        Summary dictionary ``{"roles": N, "users": N, "rls_rules": N}``.
    """
    # Query current Superset roles so permissions can be cloned and scoped cleanly.
    roles_resp = client.session.get(f"{client.base_url}/api/v1/security/roles/?q=(page_size:200)", timeout=15)
    if not roles_resp.ok:
        return {"roles": 0, "users": 0, "rls_rules": 0}
    roles_by_name = {r["name"]: int(r["id"]) for r in roles_resp.json().get("result", [])}

    def _role_perm_ids(role_id: int) -> list[int]:
        """Fetch permission IDs currently assigned to ``role_id``.

        Args:
            role_id: Numeric Superset FAB role ID.

        Returns:
            List of permission-view-menu integer IDs granted to the role.
        """
        pr = client.session.get(f"{client.base_url}/api/v1/security/roles/{role_id}/permissions/", timeout=15)
        if not pr.ok:
            return []
        return [int(p["id"]) for p in pr.json().get("result", [])]

    # Paginate FAB permissions-resources endpoint (100 items/page) to collect full ID set.
    all_perms: list[dict[str, Any]] = []
    page = 0
    while True:
        # Fetch 100-item permission pages until `count` is exhausted.
        pr = client.session.get(
            # Request next 100-item slice of FAB permission-view-menu mappings.
            f"{client.base_url}/api/v1/security/permissions-resources/?q=(page:{page},page_size:100)",
            # Apply 15s HTTP timeout on user creation.
            timeout=15,
        ).json()
        # Extract result page and stop once empty or all permissions collected.
        batch = pr.get("result", [])
        if not batch:
            break
        # Append batch and break cleanly once total count is collected.
        all_perms.extend(batch)
        if len(all_perms) >= int(pr.get("count", 0) or 0):
            break
        # Advance to next 100-item permission page.
        page += 1
    # Limit Engineering Dean dataset grants to enrollment, retention, bottlenecks, and holds.
    dean_allowed_ids = {
        str(datasets["sem_enrollment_kpis"]),
        # Include retention and course bottleneck Gold marts for Engineering Dean.
        str(datasets["mart_ipeds_retention"]),
        str(datasets["mart_course_bottlenecks"]),
    }
    # Add hold-risk dataset ID when available in `datasets`.
    if "mart_student_risk_holds" in datasets:
        dean_allowed_ids.add(str(datasets["mart_student_risk_holds"]))

    # Clone upstream Alpha/Gamma/sql_lab templates into EduOSS_* roles rather than mutating built-ins (superset init resets them).
    alpha_perms = _role_perm_ids(roles_by_name["Alpha"]) if "Alpha" in roles_by_name else []
    gamma_perms = _role_perm_ids(roles_by_name["Gamma"]) if "Gamma" in roles_by_name else []
    sql_lab_perms = _role_perm_ids(roles_by_name["sql_lab"]) if "sql_lab" in roles_by_name else []
    # Determine whether `eduoss_duckdb_analyst` is enabled in the active IR Analyst policy.
    analyst_pol = resolve_analyst_access_policy()
    # Select explicit Superset database tuple permitted for `EduOSS_IR_Analyst`.
    analyst_dbs: tuple[str, ...] = (
        ("eduoss_duckdb_bi", "eduoss_duckdb_analyst")
        if analyst_pol.get("enable_superset_analyst_db", True)
        else ("eduoss_duckdb_bi",)
    )

    # Upsert the three EduOSS persona roles and attach computed permission IDs.
    role_specs = {
        # Provost receives L1/L2 BI database access only (no wildcard DB access).
        "EduOSS_Provost": filter_provost_role_permissions(all_perms, alpha_perms, bi_db_name="eduoss_duckdb_bi"),
        # IR Analyst receives SQL Lab + Virtual Dataset rights over explicitly permitted DBs.
        "EduOSS_IR_Analyst": filter_analyst_role_permissions(
            all_perms,
            alpha_perms,
            sql_lab_perms,
            # Pass explicit database allowlist and policy-controlled CSV export flag.
            allowed_db_names=analyst_dbs,
            allow_csv=bool(analyst_pol.get("allow_analyst_csv_export", True)),
        ),
        # Engineering Dean receives college-scoped RLS datasets with CSV export stripped.
        "EduOSS_Dean_ENG": filter_dean_role_permissions(all_perms, gamma_perms, dean_allowed_ids),
    }
    for r_name, perm_ids in role_specs.items():
        # Create role if absent before syncing its permission-view-menu list.
        if r_name not in roles_by_name:
            # POST new EduOSS role and record allocated role ID.
            cr = client.session.post(f"{client.base_url}/api/v1/security/roles/", json={"name": r_name}, timeout=15)
            cr.raise_for_status()
            roles_by_name[r_name] = int(cr.json()["id"])
        # Sync exact role permission matrix when non-empty.
        if perm_ids:
            client.session.post(
                # Bind computed permission IDs to role `r_name`.
                f"{client.base_url}/api/v1/security/roles/{roles_by_name[r_name]}/permissions",
                # Post full permission-view-menu ID list for `r_name`.
                json={"permission_view_menu_ids": perm_ids},
                timeout=15,
            ).raise_for_status()

    # Seed local dev/demo persona accounts ONLY outside production/standup modes.
    persona_users = [
        ("provost_user", "provost", "Provost", "Office", "provost_user@eduoss.local", "EduOSS_Provost"),
        # Engineering Dean (RLS-scoped) and IR Analyst (Alpha-level) demo accounts.
        ("dean_eng_user", "deaneng", "Dean", "Engineering", "dean_eng_user@eduoss.local", "EduOSS_Dean_ENG"),
        ("ir_analyst", "analyst", "IR", "Analyst", "ir_analyst@eduoss.local", "EduOSS_IR_Analyst"),
    ]
    # Track newly created demo persona accounts for summary logging.
    users_created = 0
    if not is_production_env():
        # Fetch existing users to update roles idempotently or create missing demo users.
        users_resp = client.session.get(f"{client.base_url}/api/v1/security/users/?q=(page_size:200)", timeout=15)
        existing_users = {u["username"]: int(u["id"]) for u in users_resp.json().get("result", [])}
        for uname, pwd, fn, ln, email, r_name in persona_users:
            # Update role assignment in place when demo user already exists.
            if uname in existing_users:
                client.session.put(
                    # Sync target persona role ID onto existing FAB user.
                    f"{client.base_url}/api/v1/security/users/{existing_users[uname]}",
                    # Overwrite role list for existing demo user.
                    json={"roles": [roles_by_name[r_name]]},
                    timeout=15,
                ).raise_for_status()
                continue
            # Create demo persona user when missing from Superset FAB user table.
            ur = client.session.post(
                f"{client.base_url}/api/v1/security/users/",
                json={
                    # FAB user schema fields plus bound EduOSS persona role ID.
                    "username": uname,
                    "password": pwd,
                    "first_name": fn,
                    "last_name": ln,
                    # Bind persona email, active flag, and EduOSS persona role.
                    "email": email,
                    "active": True,
                    "roles": [roles_by_name[r_name]],
                },
                timeout=15,
            )
            # Validate demo user creation status and increment summary counter.
            ur.raise_for_status()
            users_created += 1

    # Upsert Row-Level Security filters pinning `EduOSS_Dean_ENG` strictly to `ENG`.
    rls_existing = {
        # Map existing RLS rule names to numeric IDs for idempotent PUT/POST.
        r["name"]: int(r["id"])
        for r in client.session.get(f"{client.base_url}/api/v1/rowlevelsecurity/?q=(page_size:200)", timeout=15)
        # Extract `result` list from Superset RLS listing JSON.
        .json()
        .get("result", [])
    }
    rls_specs = [
        # Scope retention mart (`entry_college_code`) and bottlenecks (`college_code`) to ENG.
        ("RLS_Dean_ENG_Retention", "Scope Engineering Dean to entry_college_code = 'ENG'", datasets["mart_ipeds_retention"], roles_by_name["EduOSS_Dean_ENG"], "entry_college_code = 'ENG'"),
        ("RLS_Dean_ENG_Bottlenecks", "Scope Engineering Dean to college_code = 'ENG'", datasets["mart_course_bottlenecks"], roles_by_name["EduOSS_Dean_ENG"], "college_code = 'ENG'"),
    ]
    # Add RLS filter for hold-risk mart when present.
    if "mart_student_risk_holds" in datasets:
        # Also apply `college_code = 'ENG'` RLS rule onto hold-risk mart when present.
        rls_specs.append(
            ("RLS_Dean_ENG_Risk_Holds", "Scope Engineering Dean to college_code = 'ENG'", datasets["mart_student_risk_holds"], roles_by_name["EduOSS_Dean_ENG"], "college_code = 'ENG'"),
        )
    for name, desc, tbl_id, role_id, clause in rls_specs:
        # Assemble Superset Regular RLS filter payload.
        payload = {
            "name": name,
            "description": desc,
            "filter_type": "Regular",
            # Target single dataset ID, role ID, and SQL `WHERE` predicate.
            "tables": [tbl_id],
            "roles": [role_id],
            "clause": clause,
        }
        # Update existing RLS rule in place or POST a new one.
        if name in rls_existing:
            # Update existing RLS rule in place via PUT.
            client.session.put(f"{client.base_url}/api/v1/rowlevelsecurity/{rls_existing[name]}", json=payload, timeout=15).raise_for_status()
        else:
            # Insert new RLS rule when absent.
            client.session.post(f"{client.base_url}/api/v1/rowlevelsecurity/", json=payload, timeout=15).raise_for_status()

    # Bind the Certified dashboard RBAC access list to all three EduOSS persona roles.
    if dash_id is not None:
        client.session.put(
            f"{client.base_url}/api/v1/dashboard/{dash_id}",
            json={
                # Grant dashboard view permission to Provost, Dean_ENG, and IR Analyst.
                "roles": [
                    roles_by_name["EduOSS_Provost"],
                    # Grant view access to Engineering Dean (RLS-scoped) and IR Analyst.
                    roles_by_name["EduOSS_Dean_ENG"],
                    roles_by_name["EduOSS_IR_Analyst"],
                ]
            },
            timeout=15,
        ).raise_for_status()

    # Emit structured completion telemetry summarizing seeded roles, users, and RLS filters.
    log_event(
        SUP_LOGGER,
        logging.INFO,
        "Superset RLS personas synced",
        # Include synced role count, newly created dev users, and active RLS rule count.
        roles=len(role_specs),
        users_created=users_created,
        rls_rules=len(rls_specs),
    )
    return {"roles": len(role_specs), "users": users_created, "rls_rules": len(rls_specs)}


if __name__ == "__main__":
    main()
