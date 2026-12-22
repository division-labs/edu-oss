"""Bootstrap Apache Superset with the edu-oss DuckDB BI snapshot, datasets, charts, and dashboard."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from urllib.parse import urlparse

import duckdb
import requests
import yaml
from dotenv import load_dotenv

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
BI_DUCKDB = REPO_ROOT / "data" / "university_lakehouse_bi.duckdb"
DBT_ANALYTICS_DIR = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
DBT_MANIFEST = DBT_ANALYTICS_DIR / "target" / "manifest.json"
DASHBOARD_SPEC_PATH = Path(__file__).resolve().parent / "institutional_analytics_dashboard.json"
BI_ALLOWED_SENSITIVITY = frozenset({"L1_Public", "L2_Internal"})
BI_SCHEMAS = ("main_gold", "main_semantic")


def load_dashboard_spec(spec_path: Path = DASHBOARD_SPEC_PATH) -> dict[str, object]:
    """Load the declarative Certified Dashboard, RBAC, and RLS specification."""
    return dict(json.loads(spec_path.read_text(encoding="utf-8")))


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
                meta = model.get("meta", {})
                # Add `(schema_name, model_name)` only if L1_Public or L2_Internal.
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
    tmp_duckdb = bi_duckdb.with_name(f"{bi_duckdb.name}.tmp")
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
            tables = conn.execute(
                # Parameterize schema filter safely against `src` catalog metadata.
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

    # Overwrite in place when the file already exists so single-file Docker bind mounts keep their inode.
    if bi_duckdb.is_file():
        shutil.copyfile(tmp_duckdb, bi_duckdb)
        tmp_duckdb.unlink(missing_ok=True)
    # Use atomic `os.replace` on initial creation when no bind-mount inode exists yet.
    else:
        os.replace(tmp_duckdb, bi_duckdb)
    return exported


class SupersetClient:
    """Authenticated REST API v1 client for Apache Superset.

    Logs in via ``/api/v1/security/login`` to obtain a Bearer JWT and fetches
    the Flask-WTF ``X-CSRFToken`` header required for all mutating ``POST``/``PUT``
    endpoints (databases, datasets, charts, dashboards, RLS rules).
    """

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
            timeout=30,
        )
        # Return existing dataset primary key if `(schema, table_name)` matches.
        r.raise_for_status()
        for item in r.json().get("result", []):
            if item.get("table_name") == table_name and item.get("schema") == schema:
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
            # Allow up to 30s for Superset to reflect DuckDB column metadata.
            timeout=30,
        )
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])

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
            # Use 30s HTTP timeout and parse created ID.
            timeout=30,
        )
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
            f"{self.base_url}/api/v1/dashboard/",
            params={"q": "(page_size:200)"},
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
            # POST new dashboard layout/filter metadata and return ID.
            f"{self.base_url}/api/v1/dashboard/",
            json=payload,
            # Use 30s timeout and return newly allocated dashboard ID.
            timeout=30,
        )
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
                    timeout=30,
                )
                upd_resp.raise_for_status()
                return sq_id
        # Insert new Saved Query if `label` does not exist yet.
        create_resp = self.session.post(
            # POST new Saved Query payload and return created ID.
            f"{self.base_url}/api/v1/saved_query/",
            json=payload,
            # Use 30s timeout and return newly created Saved Query ID.
            timeout=30,
        )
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


def main() -> None:
    """Bootstrap BI snapshot, datasets, 6-tab Certified dashboard, Saved Queries, and RLS.

    Returns:
        None.
    """
    # Rebuild isolated v1.4.0 L1/L2 BI DuckDB snapshot before connecting to Superset.
    build_bi_duckdb_snapshot()
    client = SupersetClient(SUPERSET_URL, SUPERSET_USER, SUPERSET_PASSWORD)
    # Register or look up the read-only `eduoss_duckdb_bi` DuckDB SQLAlchemy connection.
    db_id = client.ensure_database(
        "eduoss_duckdb_bi",
        "duckdb:////app/data/university_lakehouse_bi.duckdb",
    )

    # Register every Certified Gold & Semantic BI dataset under `eduoss_duckdb_bi`.
    datasets = {
        # Enrollment, census control totals, retention, and hold-risk marts.
        "sem_enrollment_kpis": client.ensure_dataset(db_id, "main_semantic", "sem_enrollment_kpis"),
        "mart_census_control_totals": client.ensure_dataset(db_id, "main_gold", "mart_census_control_totals"),
        "mart_ipeds_retention": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_retention"),
        "mart_student_risk_holds": client.ensure_dataset(db_id, "main_gold", "mart_student_risk_holds"),
        # Course DFW bottlenecks, Net Tuition/Aid, and Common Data Set admissions.
        "mart_course_bottlenecks": client.ensure_dataset(db_id, "main_gold", "mart_course_bottlenecks"),
        "mart_net_tuition_aid": client.ensure_dataset(db_id, "main_gold", "mart_net_tuition_aid"),
        "mart_cds_enrollment_admissions": client.ensure_dataset(db_id, "main_gold", "mart_cds_enrollment_admissions"),
        # IPEDS graduation, outcome measures, and EF1 key-value upload marts.
        "mart_ipeds_fall_enrollment_gr": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_fall_enrollment_gr"),
        "mart_ipeds_gr_om_outcomes": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_gr_om_outcomes"),
        "mart_ipeds_ef_key_value_upload": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_ef_key_value_upload"),
        # Academic & integrated planning calendar + survey conflict marts.
        "dim_academic_calendar": client.ensure_dataset(db_id, "main_gold", "dim_academic_calendar"),
        "dim_institutional_calendar": client.ensure_dataset(db_id, "main_gold", "dim_institutional_calendar"),
        "fct_institutional_planning_events": client.ensure_dataset(db_id, "main_gold", "fct_institutional_planning_events"),
        "fct_survey_calendar_conflicts": client.ensure_dataset(db_id, "main_gold", "fct_survey_calendar_conflicts"),
        # Semantic planning calendar and data-refresh SLA schedule views.
        "sem_institutional_calendar": client.ensure_dataset(db_id, "main_semantic", "sem_institutional_calendar"),
        "fct_data_refresh_schedule": client.ensure_dataset(db_id, "main_gold", "fct_data_refresh_schedule"),
        "dim_data_refresh_calendar": client.ensure_dataset(db_id, "main_gold", "dim_data_refresh_calendar"),
        "sem_data_refresh_calendar": client.ensure_dataset(db_id, "main_semantic", "sem_data_refresh_calendar"),
    }

    # Base `snapshot_type == 'census'` filter plus Fall 2025 (`20253`) KPI filter.
    census_eq = _census_filter()
    latest_term_filter = [
        *census_eq,
        # Pin Fall 2025 (`20253`) on top-row KPI Big Numbers.
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "term_code",
            # Match Fall 2025 census term string.
            "operator": "==",
            "comparator": "20253",
        },
    ]

    # Tab 1: Enrollment & Census
    m_hc = _simple_metric("headcount_by_student_campus", "SUM", "Census Headcount")
    m_sch = _simple_metric("sch_by_class_campus", "SUM", "Instructional SCH")
    m_net = _simple_metric("net_tuition_revenue", "SUM", "Net Tuition Revenue")
    # KPI 1: Official Fall 2025 unduplicated census headcount Big Number.
    kpi_headcount = client.ensure_chart(
        "Latest Fall Census Headcount (Term 20253)",
        datasets["sem_enrollment_kpis"],
        # Render Big Number Total KPI card filtered to Fall 2025 census.
        "big_number_total",
        {
            # Big Number chart config pinned to Fall 2025 census filter.
            "viz_type": "big_number_total",
            "metric": m_hc,
            "subheader": "Unduplicated Student Campus Headcount (snapshot_type = 'census')",
            # Format total headcount with comma separators and apply term filter.
            "y_axis_format": ",d",
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                # Query headcount aggregate filtered to `census` & `20253`.
                "metrics": [m_hc],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": "20253"},
                ],
            }
        ],
        # Surface governance description in Superset chart metadata.
        description="Official 10th-day census unduplicated headcount across all campuses for Fall 2025 (20253).",
    )
    # KPI 2: Official Fall 2025 attempted instructional SCH Big Number.
    kpi_sch = client.ensure_chart(
        "Latest Fall Instructional SCH (Term 20253)",
        datasets["sem_enrollment_kpis"],
        # Render Big Number Total KPI card for attempted student credit hours.
        "big_number_total",
        {
            # Big Number chart config formatting SCH with comma separators.
            "viz_type": "big_number_total",
            "metric": m_sch,
            "subheader": "Total Attempted Student Credit Hours (snapshot_type = 'census')",
            # Apply comma formatting and Fall 2025 census filter.
            "y_axis_format": ",d",
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                # Query instructional SCH filtered to `census` & `20253`.
                "metrics": [m_sch],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": "20253"},
                ],
            }
        ],
        # Document SCH metric provenance in Superset chart tooltip.
        description="Official 10th-day census attempted student credit hours (SCH) for Fall 2025 (20253).",
    )
    # KPI 3: Academic Year 2025 official Net Tuition Revenue Big Number.
    kpi_net_tuition = client.ensure_chart(
        "Latest Official Net Tuition Revenue (AY 2025)",
        datasets["mart_net_tuition_aid"],
        # Render Big Number Total KPI card for AY 2025 Net Tuition Revenue.
        "big_number_total",
        {
            # Big Number chart config formatting USD revenue for AY 2025.
            "viz_type": "big_number_total",
            "metric": m_net,
            "subheader": "Gross Tuition minus Unfunded Institutional Discounts (AY 2025)",
            "y_axis_format": "$,.0f",
            # Filter `mart_net_tuition_aid` to Academic Year 2025.
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "academic_year",
                    # Match AY 2025 integer/string filter value.
                    "operator": "==",
                    "comparator": "2025",
                }
            ],
        },
        queries=[
            {
                # Match integer `academic_year == 2025` in query_context.
                "metrics": [m_net],
                "filters": [{"col": "academic_year", "op": "==", "val": 2025}],
            }
        ],
        description="Official net tuition revenue for Academic Year 2025 after unfunded institutional discounts.",
    )
    # Chart 4: Stacked bar trajectory of census headcount by student campus.
    bar_headcount = client.ensure_chart(
        "Unduplicated Census Headcount by Student Campus",
        datasets["sem_enrollment_kpis"],
        # Stacked vertical ECharts bar grouped by `student_campus_code`.
        "echarts_timeseries_bar",
        {
            # Stacked ECharts bar across terms grouped by `student_campus_code`.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_hc],
            "groupby": ["student_campus_code"],
            # Enforce census snapshot filter, stack series, and apply Okabe-Ito colors.
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            # Enable rich hover tooltip and axis labels for WCAG readability.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            # Set explicit axis title margins so tick labels never overlap axis titles.
            "x_axis_title_margin": 30,
            "y_axis_title": "Headcount",
            # Position Y-axis title at top with 20px margin.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group by term and student campus ordered chronologically.
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_hc],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                # Order term codes ascending across 2018-2025 trajectory.
                "orderby": [["term_code", True]],
                "row_limit": 1000,
            }
        ],
        description="Stacked bar trajectory of official census headcount by student_campus_code (2018-2025).",
    )
    # Chart 5: Stacked bar trajectory of census instructional SCH by campus.
    bar_sch = client.ensure_chart(
        "Instructional SCH by Class Campus",
        datasets["sem_enrollment_kpis"],
        # Stacked vertical ECharts bar for instructional SCH by campus.
        "echarts_timeseries_bar",
        {
            # Stacked ECharts bar of attempted SCH across terms by campus.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_sch],
            "groupby": ["student_campus_code"],
            # Enforce census filter, stacking, legend, and Okabe-Ito palette.
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            # Configure rich tooltip and integer comma formatting on Y axis.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            # Apply axis title spacing for clean print/screenshot layout.
            "x_axis_title_margin": 30,
            "y_axis_title": "SCH",
            # Top-align Y-axis title above SCH tick labels.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group SCH by term and student campus ordered chronologically.
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_sch],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                # Sort chronologically ascending across all academic terms.
                "orderby": [["term_code", True]],
                "row_limit": 1000,
            }
        ],
        description="Stacked bar view of official census instructional SCH by campus across academic terms.",
    )
    # Chart 6: WCAG accessible summary table of census control totals.
    tbl_census = client.ensure_chart(
        "Census Control Totals Summary",
        datasets["mart_census_control_totals"],
        "table",
        {
            # Raw mode table displaying headcount, credits, and Pell career totals.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Columns from `mart_census_control_totals` shown in Tab 1 table.
                "term_code",
                "student_campus_code",
                "unduplicated_headcount",
                # Include total attempted credits and Pell career counts.
                "total_attempted_credits",
                "pell_career_records",
            ],
            # Filter to official census snapshots with search box enabled.
            "adhoc_filters": census_eq,
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible WCAG 2.1 AA summary table of census control totals and Pell career counts.",
    )

    # Tab 2: Retention & Equity Gaps
    m_ret = _simple_metric("retention_rate_pct", "AVG", "Avg Retention Rate (%)")
    # Derive human-readable Pell eligibility labels via SQL expression.
    pell_expr = {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_entry_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    # Chart 7: Grouped bar comparison of FTFT retention rate by college & Pell status.
    bar_retention = client.ensure_chart(
        "FTFT Retention Rate (%) by College & Pell",
        datasets["mart_ipeds_retention"],
        # Grouped ECharts bar comparing Pell vs Non-Pell retention by college.
        "echarts_timeseries_bar",
        {
            # Grouped bar chart across entry colleges with [0, 100] Y-axis bounds.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "entry_college_code",
            "metrics": [m_ret],
            "groupby": [pell_expr],
            # Show legend and direct bar value labels for immediate equity comparison.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Format retention percentages to 1 decimal place on fixed [0, 100] scale.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Entry College",
            "x_axis_title_margin": 30,
            # Position Y-axis label at top with 20px margin.
            "y_axis_title": "Retention (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group average retention rate by college and SQL Pell status label.
                "columns": ["entry_college_code", pell_expr],
                "metrics": [m_ret],
                "orderby": [["entry_college_code", True]],
                "row_limit": 500,
            }
        ],
        # Document equity gap comparison in Superset chart description.
        description="Grouped comparison of FTFT Fall-to-Fall retention by entry college and Pell eligibility.",
    )
    # Chart 8: FERPA small-cell suppressed (`n < 10`) FTFT retention table.
    tbl_retention = client.ensure_chart(
        "Fall-to-Fall FTFT Retention by College & Pell",
        datasets["mart_ipeds_retention"],
        # Searchable table surfacing suppressed counts and suppression status.
        "table",
        {
            # Raw table exposing suppressed cohort/retained counts and suppression flag.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Cohort identifiers, Pell indicator, and suppressed counts/rates.
                "cohort_term_code",
                "entry_college_code",
                "is_entry_pell_eligible",
                "cohort_n_suppressed",
                # Retained count, retention %, and FERPA complementary suppression flag.
                "retained_n_suppressed",
                "retention_rate_pct",
                "suppression_status",
            ],
            # Paginate 15 rows per page with client search enabled.
            "page_length": 15,
            "include_search": True,
        },
        description="FERPA small-cell suppressed (n < 10) cohort retention table paired with the equity gap chart.",
    )
    # Fallback Tab 2 charts used on campus tiers where 1-yr FTFT retention is unpopulated.
    m_persist = _simple_metric("next_term_persistence_pct", "AVG", "Avg Persistence Rate (%)")
    # Map boolean `is_pell_eligible` into display strings for persistence legend.
    pell_persist_expr = {
        "expressionType": "SQL",
        # Render human-readable Pell vs Non-Pell legend series labels.
        "sqlExpression": "CASE WHEN is_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    # Chart: Grouped bar of term-to-term persistence rate when FTFT mart is empty.
    bar_persistence = client.ensure_chart(
        "Term-to-Term Persistence Rate (%) by College & Pell",
        datasets["mart_student_risk_holds"],
        # Grouped ECharts bar for term-to-term persistence fallback.
        "echarts_timeseries_bar",
        {
            # Grouped bar chart across colleges split by Pell eligibility.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "college_code",
            "metrics": [m_persist],
            "groupby": [pell_persist_expr],
            # Enable legend, value labels, and Okabe-Ito colorblind-safe palette.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Fix percentage bounds [0, 100] and configure axis titles.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "College",
            "x_axis_title_margin": 30,
            # Top-align Y-axis title above percentage tick labels.
            "y_axis_title": "Persistence (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group average next-term persistence by college and Pell label.
                "columns": ["college_code", pell_persist_expr],
                "metrics": [m_persist],
                # Order colleges alphabetically with 500-row cap.
                "orderby": [["college_code", True]],
                "row_limit": 500,
            }
        ],
        # Document FERPA small-cell preservation in fallback persistence chart.
        description="Term-to-term persistence rate by college and Pell eligibility with FERPA n < 10 suppression preserved.",
    )
    tbl_risk_holds = client.ensure_chart(
        "Term-to-Term Persistence & Hold Risk by College",
        datasets["mart_student_risk_holds"],
        # Raw summary table of hold categories, GPA, and persistence rates.
        "table",
        {
            # Raw table of hold categories, GPA, and FERPA-suppressed persistence rates.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Term, college, hold type, and Pell eligibility dimensions.
                "term_code",
                "college_code",
                "hold_category",
                "is_pell_eligible",
                # Suppressed student headcount, GPA, persistence %, and suppression flag.
                "student_n_suppressed",
                "avg_term_gpa",
                "next_term_persistence_pct",
                "suppression_status",
            ],
            # Paginate 15 rows per page with client search enabled.
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible summary of student hold risk, average GPA, and FERPA-suppressed persistence rates.",
    )

    # Tab 3: Course Bottlenecks & DFW
    m_dfw = _simple_metric("dfw_rate_pct", "AVG", "Avg DFW Rate (%)")
    # Horizontal bar ranking gateway/developmental subjects by average DFW %.
    bar_dfw = client.ensure_chart(
        "Gateway & Developmental DFW Rate (%) by Subject",
        datasets["mart_course_bottlenecks"],
        # Horizontal ECharts bar ordered by descending DFW %.
        "echarts_timeseries_bar",
        {
            # Horizontal ECharts bar sorted by DFW rate descending.
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "subject_code",
            "metrics": [m_dfw],
            # Group by `class_campus_code` to separate residential vs online bottlenecks.
            "groupby": ["class_campus_code"],
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            # Apply Okabe-Ito palette and leave 60px margin for horizontal subject codes.
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "x_axis_title": "Subject",
            "x_axis_title_margin": 60,
            # Format DFW rate axis label at top with 28px spacing.
            "y_axis_title": "DFW (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                # Order subjects by descending average DFW rate.
                "columns": ["subject_code", "class_campus_code"],
                "metrics": [m_dfw],
                # Rank highest DFW subjects first with 200-row limit.
                "orderby": [[m_dfw, False]],
                "row_limit": 200,
            }
        ],
        # Summarize horizontal bottleneck chart in metadata tooltip.
        description="Horizontal bar chart ranking gateway and developmental subjects by average DFW rate.",
    )
    tbl_dfw = client.ensure_chart(
        "Gateway & Developmental Enrollment vs. DFW Rate",
        datasets["mart_course_bottlenecks"],
        # Searchable table listing course enrollment, SCH, and DFW percentage.
        "table",
        {
            # Searchable course bottleneck table showing volume, SCH, and DFW %.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Term, subject/number, class campus, enrollment, SCH, and DFW rate.
                "term_code",
                "subject_code",
                "course_number",
                "class_campus_code",
                # Enrollment headcount, instructional SCH, and DFW percentage.
                "enrollment_n",
                "sch_by_class_campus",
                "dfw_rate_pct",
            ],
            # Show 15 rows per page with search input enabled.
            "page_length": 15,
            "include_search": True,
        },
        # Summarize DFW table chart in Superset chart metadata.
        description="Course-level bottleneck table showing enrollment volume, SCH, and DFW rate.",
    )
    # Classify courses into Gateway, Developmental, or Standard tiers for modality chart.
    course_tier_expr = {
        "expressionType": "SQL",
        "sqlExpression": (
            # Distinguish Gateway, Developmental, and Standard courses in chart legend.
            "CASE WHEN is_gateway_course THEN 'Gateway Course' "
            "WHEN is_developmental THEN 'Developmental' ELSE 'Standard Course' END"
        ),
        # Label computed expression as `Course Tier`.
        "label": "Course Tier",
    }
    bar_dfw_modality = client.ensure_chart(
        "Campus & Modality DFW Comparison",
        datasets["mart_course_bottlenecks"],
        # Grouped vertical bar comparing modality DFW across course tiers.
        "echarts_timeseries_bar",
        {
            # Grouped bar comparing residential campuses vs `CAMP_ONL` online sections.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "class_campus_code",
            "metrics": [m_dfw],
            "groupby": [course_tier_expr],
            # Enable legend, direct bar value labels, and Okabe-Ito colors.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Pin Y-axis to [0, 100]% and label axes clearly.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Class Campus / Modality",
            "x_axis_title_margin": 30,
            # Top-align Y-axis title above DFW percentage ticks.
            "y_axis_title": "Avg DFW Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group average DFW rate by class campus and computed course tier.
                "columns": ["class_campus_code", course_tier_expr],
                "metrics": [m_dfw],
                # Sort alphabetically by class campus with 200-row limit.
                "orderby": [["class_campus_code", True]],
                "row_limit": 200,
            }
        ],
        # Document online vs residential DFW comparison in metadata.
        description="Online (CAMP_ONL) vs. residential DFW comparison across gateway, developmental, and standard courses.",
    )

    # Tab 4: Net Tuition & Aid
    m_gross = _simple_metric("gross_tuition_fees", "SUM", "Gross Tuition & Fees")
    m_disc = _simple_metric("unfunded_institutional_discount", "SUM", "Unfunded Institutional Discount")
    # Compute institutional discount rate & endowed aid offset as % of gross tuition.
    m_disc_rate = {
        "expressionType": "SQL",
        # Divide unfunded discount sum by gross tuition with zero-division guard.
        "sqlExpression": "ROUND(100.0 * SUM(unfunded_institutional_discount) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Institutional Discount Rate (%)",
    }
    m_endow_rate = {
        "expressionType": "SQL",
        # Divide endowed aid offset by gross tuition with NULLIF zero-guard.
        "sqlExpression": "ROUND(100.0 * SUM(endowed_aid_offset) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Endowed Aid Offset (%)",
    }
    # Chart: Multi-series bar comparing Gross, Discount, and Net Tuition.
    bar_tuition = client.ensure_chart(
        "Net Tuition Revenue & Institutional Discount by Academic Year",
        datasets["mart_net_tuition_aid"],
        # Multi-series vertical bar comparing Gross, Discount, and Net Tuition.
        "echarts_timeseries_bar",
        {
            # Multi-series bar chart comparing Gross, Unfunded Discount, and Net Tuition.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "academic_year",
            "metrics": [m_gross, m_disc, m_net],
            "show_legend": True,
            # Suppress overlapping bar labels on currency bars; rely on rich tooltips.
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": "$,.0f",
            # Force categorical X-axis so integer years render cleanly without commas (`2,025`).
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            # Top-align USD Y-axis label with 28px margin.
            "y_axis_title": "USD ($)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                # Aggregate tuition components per academic year in ascending order.
                "columns": ["academic_year"],
                "metrics": [m_gross, m_disc, m_net],
                # Sort ascending by academic year with 100-row cap.
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        # Document gross vs unfunded discount vs net tuition breakdown.
        description="Multi-series financial comparison of gross tuition, unfunded institutional discount, and net tuition revenue.",
    )
    donut_tuition_campus = client.ensure_chart(
        "Gross Tuition Share by Student Campus",
        datasets["mart_net_tuition_aid"],
        # Donut chart slicing cumulative gross tuition by campus.
        "pie",
        {
            # Donut chart showing cumulative gross tuition share across campuses.
            "viz_type": "pie",
            "groupby": ["student_campus_code"],
            "metric": m_gross,
            "donut": True,
            # Configure inner/outer radii and direct percentage slice labels.
            "innerRadius": 42,
            "outerRadius": 68,
            "show_labels": True,
            "label_type": "percent",
            # Show legend, Okabe-Ito slice colors, and USD tooltip formatting.
            "show_legend": True,
            "color_scheme": "okabeIto",
            "number_format": "$,.0f",
        },
        queries=[
            {
                # Rank campuses by descending gross tuition sum.
                "columns": ["student_campus_code"],
                "metrics": [m_gross],
                # Sort campuses from highest to lowest gross tuition.
                "orderby": [[m_gross, False]],
                "row_limit": 50,
            }
        ],
        # Describe campus share donut chart in Superset chart metadata.
        description="Donut breakdown of cumulative gross tuition & fees by student_campus_code with direct % labels.",
    )
    line_discount_rate = client.ensure_chart(
        "Institutional Discount Rate (%) & Endowed Aid Offset",
        datasets["mart_net_tuition_aid"],
        # Trend line comparing discount rate vs endowed aid offset.
        "echarts_timeseries_line",
        {
            # Line chart tracking discount rate vs endowed aid offset over academic years.
            "viz_type": "echarts_timeseries_line",
            "x_axis": "academic_year",
            "metrics": [m_disc_rate, m_endow_rate],
            "show_legend": True,
            # Display point labels and bind Y-axis strictly to [0, 100]%.
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            # Force categorical X-axis so integer years never render with thousands commas.
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            # Label percentage share of gross tuition on Y axis.
            "y_axis_title": "Share of Gross Tuition (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group discount and endowed offset percentages per academic year.
                "columns": ["academic_year"],
                "metrics": [m_disc_rate, m_endow_rate],
                # Sort ascending by academic year with 100-row cap.
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        # Document discount vs endowment offset series in metadata.
        description="Multi-year trend comparing unfunded institutional discount rate against endowed aid offset as a share of gross tuition.",
    )

    # Tab 5: Admissions Funnel (CDS) & IPEDS 6-Yr Graduation
    m_apps = _simple_metric("cds_c1_applicants", "SUM", "Applicants")
    m_admit = _simple_metric("cds_c1_admitted", "SUM", "Admitted")
    m_enr = _simple_metric("cds_c1_enrolled", "SUM", "Enrolled (FTFT)")
    # Average admit and yield percentage metrics from CDS Section C mart.
    m_admit_rate = _simple_metric("admit_rate_pct", "AVG", "Admit Rate (%)")
    m_yield_rate = _simple_metric("yield_rate_pct", "AVG", "Yield Rate (%)")
    # Chart: CDS Section C FTFT Admissions Funnel grouped bar.
    bar_cds_funnel = client.ensure_chart(
        "CDS Section C — FTFT Admissions Funnel by Term",
        datasets["mart_cds_enrollment_admissions"],
        # Grouped vertical bar for Applicants, Admitted, and Enrolled FTFT counts.
        "echarts_timeseries_bar",
        {
            # Grouped funnel bar chart: Applicants -> Admitted -> Enrolled per term.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "reporting_term_code",
            # Plot Applicants, Admitted, and Enrolled FTFT counts across terms.
            "metrics": [m_apps, m_admit, m_enr],
            "show_legend": True,
            "show_value": False,
            # Enable rich hover tooltip and Okabe-Ito colorblind-safe series.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Format student counts with thousands separators on X/Y axes.
            "y_axis_format": ",d",
            "x_axis_title": "Reporting Term",
            # Configure X/Y axis margins and label positioning.
            "x_axis_title_margin": 30,
            "y_axis_title": "Students",
            # Top-align Y-axis Students label with 20px margin.
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Aggregate funnel counts ordered chronologically by reporting term.
                "columns": ["reporting_term_code"],
                "metrics": [m_apps, m_admit, m_enr],
                # Sort chronologically ascending across CDS reporting terms.
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        # Document CDS Section C funnel definition in chart tooltip.
        description="Common Data Set (CDS) Section C applicants, admitted, and matriculated FTFT students.",
    )
    # Chart: CDS Admit Rate & Yield Rate percentage trend line.
    line_admit_yield = client.ensure_chart(
        "CDS Admit Rate (%) & Yield Rate (%) Trend",
        datasets["mart_cds_enrollment_admissions"],
        # Trend line tracking admit rate vs matriculation yield rate.
        "echarts_timeseries_line",
        {
            # Trend line comparing CDS admit rate vs matriculation yield rate.
            "viz_type": "echarts_timeseries_line",
            "x_axis": "reporting_term_code",
            "metrics": [m_admit_rate, m_yield_rate],
            "show_legend": True,
            # Display point values along [0, 100]% Y axis.
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            # Fix percentage bounds and axis title margins.
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Reporting Term",
            "x_axis_title_margin": 30,
            # Top-align Y-axis percentage label with 20px margin.
            "y_axis_title": "Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Query admit/yield percentages ordered chronologically by term.
                "columns": ["reporting_term_code"],
                "metrics": [m_admit_rate, m_yield_rate],
                # Sort ascending by CDS reporting term.
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        # Describe CDS admit & yield trend chart in Superset metadata.
        description="CDS Section C admit rate and matriculation yield rate trend across reporting terms.",
    )

    m_grad150 = _simple_metric("grad_rate_150_pct", "AVG", "Avg 150% Grad Rate (%)")
    # Chart: IPEDS 150% 6-Year Graduation Rate by FT/PT and Pell status.
    bar_ipeds_gr = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate (%) by Pell & FT/PT",
        datasets["mart_ipeds_fall_enrollment_gr"],
        # Grouped vertical bar of 150% graduation rate by attendance & Pell.
        "echarts_timeseries_bar",
        {
            # Grouped bar of IPEDS 150% completion rate by FT/PT and Pell status.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "full_time_part_time",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            # Enable legend, bar value labels, and Okabe-Ito palette.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Fix percentage bounds [0, 100] and label attendance status axis.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Attendance Status",
            "x_axis_title_margin": 30,
            # Top-align 150% graduation rate label.
            "y_axis_title": "150% Grad Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group 150% graduation rate by attendance status and Pell indicator.
                "columns": ["full_time_part_time", pell_expr],
                "metrics": [m_grad150],
                # Order by Full-Time / Part-Time attendance status.
                "orderby": [["full_time_part_time", True]],
                "row_limit": 100,
            }
        ],
        # Document IPEDS GR 150% completion breakdown in metadata.
        description="IPEDS GR 150% completion rate by FT/PT attendance and entering Pell eligibility.",
    )
    # Chart: IPEDS 150% 6-Year Graduation Rate across Race/Ethnicity and Sex.
    bar_ipeds_gr_race = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate by Race/Ethnicity",
        datasets["mart_ipeds_fall_enrollment_gr"],
        # Grouped vertical bar across IPEDS race/ethnicity codes by sex.
        "echarts_timeseries_bar",
        {
            # Grouped bar across IPEDS race/ethnicity codes split by sex code.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "ipeds_race_ethnicity_code",
            "metrics": [m_grad150],
            "groupby": ["sex_code"],
            # Enable legend, value labels, and Okabe-Ito palette.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Force categorical X-axis so integer race codes render cleanly.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "IPEDS Race/Ethnicity Code",
            # Top-align graduation rate axis label.
            "x_axis_title_margin": 30,
            "y_axis_title": "150% Grad Rate (%)",
            "y_axis_title_position": "Top",
            # Leave 20px top margin on graduation rate axis label.
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group 150% graduation rate by IPEDS race/ethnicity and sex codes.
                "columns": ["ipeds_race_ethnicity_code", "sex_code"],
                "metrics": [m_grad150],
                # Order by IPEDS race/ethnicity code with 200-row cap.
                "orderby": [["ipeds_race_ethnicity_code", True]],
                # Cap demographic race/sex matrix at 200 groups.
                "row_limit": 200,
            }
        ],
        # Document FERPA small-cell preservation on demographic GR breakdown.
        description="IPEDS 150% 6-year graduation rate by race/ethnicity and sex with FERPA n < 10 suppression preserved.",
    )
    # Fallback Tab 5 completion chart using Outcome Measures when GR cohort has only <6 yrs.
    bar_ipeds_gr_om = client.ensure_chart(
        "IPEDS Outcome Measures 150% Grad Rate (%) by Cohort & Pell",
        datasets["mart_ipeds_gr_om_outcomes"],
        # Grouped vertical bar for Outcome Measures 150% completion fallback.
        "echarts_timeseries_bar",
        {
            # Grouped bar of Outcome Measures 150% completion by OM cohort and Pell.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "om_cohort_group",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            # Enable legend, bar labels, and Okabe-Ito colors.
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Fix percentage bounds [0, 100] and label OM cohort axis.
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Outcome Measures Cohort",
            "x_axis_title_margin": 30,
            # Top-align graduation rate axis label.
            "y_axis_title": "150% Grad Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Group 150% graduation rate by OM cohort group and Pell label.
                "columns": ["om_cohort_group", pell_expr],
                "metrics": [m_grad150],
                # Order ascending by Outcome Measures cohort group.
                "orderby": [["om_cohort_group", True]],
                "row_limit": 100,
            }
        ],
        # Describe OM fallback chart in Superset chart tooltip.
        description="IPEDS Outcome Measures 150% completion rate by cohort group and entering Pell status.",
    )

    # Tab 6: Planning & Refresh (Visual Milestones, Survey Cooldown & Refresh SLAs)
    m_evt_cnt = _simple_metric("event_id", "COUNT", "Planning Milestones")
    bar_planning_milestones = client.ensure_chart(
        "Planning Milestones by Category & Quarter",
        datasets["fct_institutional_planning_events"],
        # Stacked vertical bar counting institutional planning events by quarter.
        "echarts_timeseries_bar",
        {
            # Stacked quarter distribution of planning milestones by category.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "calendar_quarter_label",
            "metrics": [m_evt_cnt],
            "groupby": ["event_category"],
            # Place legend along bottom so stacked quarter bars keep full width.
            "stack": "Stack",
            "show_legend": True,
            "legendOrientation": "bottom",
            "show_value": False,
            # Enable tooltips, Okabe-Ito colors, and integer milestone counts.
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            # Label quarter X-axis and milestone count Y-axis.
            "x_axis_title": "Calendar Quarter",
            "x_axis_title_margin": 30,
            # Top-align milestone count Y-axis label.
            "y_axis_title": "Milestones",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Count milestone events per quarter and planning category.
                "columns": ["calendar_quarter_label", "event_category"],
                "metrics": [m_evt_cnt],
                # Order chronologically by calendar quarter label.
                "orderby": [["calendar_quarter_label", True]],
                "row_limit": 500,
            }
        ],
        # Document 5 planning milestone categories shown on Tab 6.
        description="Stacked distribution of academic, budget, accreditation, statutory, and survey milestones across quarters.",
    )
    m_elig = _simple_metric("eligible_sample_n", "SUM", "Eligible Sample (n)")
    m_resp = _simple_metric("respondent_n", "SUM", "Respondents (n)")
    m_conf = _simple_metric("conflict_count", "SUM", "Cooldown Conflicts")
    # Chart: Survey sample eligibility, completed responses, and 30d conflicts.
    bar_survey_conflicts = client.ensure_chart(
        "Survey Sample Eligibility vs. Respondents & Conflicts",
        datasets["fct_survey_calendar_conflicts"],
        # Grouped vertical bar comparing survey eligibility, respondents, and conflicts.
        "echarts_timeseries_bar",
        {
            # Grouped bar comparing eligible sample, respondents, and 30d conflicts.
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "instrument_code",
            "metrics": [m_elig, m_resp, m_conf],
            "show_legend": True,
            # Rotate instrument labels 15 deg without truncation so names stay legible.
            "legendOrientation": "bottom",
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            # Force categorical X-axis and prevent instrument-code clipping.
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "truncateXAxis": False,
            "x_axis_label_rotate": 15,
            # Label survey instrument X-axis and count Y-axis.
            "x_axis_title": "Survey Instrument",
            "x_axis_title_margin": 30,
            # Top-align count Y-axis label with 20px clearance.
            "y_axis_title": "Count",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                # Sum sample eligibility, respondents, and conflicts per survey instrument.
                "columns": ["instrument_code"],
                "metrics": [m_elig, m_resp, m_conf],
                # Order alphabetically by survey instrument code.
                "orderby": [["instrument_code", True]],
                "row_limit": 100,
            }
        ],
        # Document 30-day survey cooldown tracking in chart description.
        description="Grouped comparison of eligible survey sample size, completed responses, and 30-day cooldown conflicts by instrument.",
    )
    m_sla_hrs = _simple_metric("sla_max_latency_hours", "MAX", "Max SLA Latency (hrs)")
    # Chart: Horizontal SLA latency & maintenance windows by analytical domain.
    bar_refresh_sla = client.ensure_chart(
        "Data Refresh SLA Latency by Domain & Window Kind",
        datasets["sem_data_refresh_calendar"],
        # Horizontal ECharts bar showing domain SLA latency hours.
        "echarts_timeseries_bar",
        {
            # Horizontal bar displaying SLA latency hours by analytical domain & window kind.
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "data_domain",
            "metrics": [m_sla_hrs],
            # Split routine refresh windows from planned maintenance shutdowns.
            "groupby": ["window_kind"],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            # Reserve 60px horizontal domain-label margin with Okabe-Ito colors.
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "x_axis_title": "Data Domain",
            # Configure domain and SLA-latency axis margins.
            "x_axis_title_margin": 60,
            "y_axis_title": "SLA Latency (hrs)",
            "y_axis_title_position": "Top",
            # Reserve 24px margin above horizontal SLA bar axis title.
            "y_axis_title_margin": 24,
        },
        queries=[
            {
                # Query max SLA latency hours grouped by data domain and window kind.
                "columns": ["data_domain", "window_kind"],
                "metrics": [m_sla_hrs],
                # Order alphabetically by analytical data domain.
                "orderby": [["data_domain", True]],
                "row_limit": 200,
            }
        ],
        # Summarize SLA latency vs maintenance windows in chart tooltip.
        description="Horizontal SLA latency & planned maintenance overview across analytical domains.",
    )
    # Chart: Current-quarter daily planning calendar table.
    tbl_where_now = client.ensure_chart(
        "Where Are We Now? — Current Quarter Calendar",
        datasets["sem_institutional_calendar"],
        # Searchable current-quarter daily institutional planning calendar table.
        "table",
        {
            # Searchable current-quarter calendar table summarizing active planning windows.
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                # Daily date, fiscal quarter, planning cycle, term phase, and events summary.
                "calendar_date",
                "fiscal_quarter_label",
                "planning_cycle_code",
                "term_phase_code",
                # Concise semicolon-delimited active planning events summary.
                "active_planning_events_summary",
            ],
            # Filter strictly to rows inside the current calendar quarter.
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "is_current_calendar_quarter",
                    # Match boolean true string evaluated in DuckDB semantic calendar.
                    "operator": "==",
                    "comparator": "true",
                }
            ],
            # Show 15 days per page with search input enabled.
            "page_length": 15,
            "include_search": True,
        },
        description="Curated current-quarter daily institutional planning calendar surfacing overlapping academic, budget, strategic, statutory, and survey windows.",
    )

    def _bi_has_non_null(schema_table: str, column: str) -> bool:
        """Return ``True`` if ``schema_table.column`` has at least one non-NULL row.

        Args:
            schema_table: Qualified ``schema.table`` identifier in ``BI_DUCKDB``.
            column: Column name checked for non-NULL values.

        Returns:
            ``True`` when at least one non-NULL row exists or DB/query is unavailable.
        """
        if not BI_DUCKDB.is_file():
            return True
        try:
            # Open read-only BI DuckDB to inspect whether optional mart columns are populated.
            con = duckdb.connect(str(BI_DUCKDB), read_only=True)
            try:
                # Count non-NULL rows inside `schema_table.column` before closing.
                row = con.execute(f"SELECT COUNT({column}) FROM {schema_table}").fetchone()
                return bool(row and int(row[0]) > 0)
            finally:
                con.close()
        except duckdb.Error:
            # Default to True on query error so chart registration stays resilient.
            return True

    # Fall back smoothly to persistence / Outcome Measures charts if FTFT/GR marts are empty.
    has_ftft_ret = _bi_has_non_null("main_gold.mart_ipeds_retention", "retention_rate_pct")
    has_ipeds_gr = _bi_has_non_null("main_gold.mart_ipeds_fall_enrollment_gr", "grad_rate_150_pct")
    t2_bar = bar_retention if has_ftft_ret else bar_persistence
    # Choose Tab 2 table and Tab 5 graduation bottom row based on cohort data availability.
    t2_tbl = tbl_retention if has_ftft_ret else tbl_risk_holds
    t5_bot_charts = [bar_ipeds_gr, bar_ipeds_gr_race] if has_ipeds_gr else [bar_ipeds_gr_om]

    # Collect active chart IDs attached to the 6-tab Certified dashboard.
    all_chart_ids = [
        kpi_headcount,
        kpi_sch,
        kpi_net_tuition,
        # Tab 1 bars/table plus Tab 2 retention/equity pair.
        bar_headcount,
        bar_sch,
        tbl_census,
        t2_bar,
        # Tab 3 DFW bottleneck charts/table and Tab 4 tuition/aid charts.
        t2_tbl,
        bar_dfw,
        bar_dfw_modality,
        tbl_dfw,
        # Tab 4 net-tuition trend and Tab 5 admissions/graduation charts.
        bar_tuition,
        donut_tuition_campus,
        line_discount_rate,
        bar_cds_funnel,
        # Tab 5 graduation bottom row and Tab 6 planning/refresh charts.
        line_admit_yield,
        *t5_bot_charts,
        bar_planning_milestones,
        bar_survey_conflicts,
        # Tab 6 refresh SLA latency bar and current-quarter calendar table.
        bar_refresh_sla,
        tbl_where_now,
    ]

    def _chart_node(cid: int, width: int, height: int, parents: list[str]) -> dict[str, object]:
        """Build a Superset dashboard v2 ``CHART`` layout node descriptor.

        Args:
            cid: Numeric Superset chart ID.
            width: Grid column span (out of 12).
            height: Superset grid row height units.
            parents: Ancestor layout node IDs from ``ROOT_ID`` down to the row.

        Returns:
            Serialized Superset ``position_json`` chart entry dictionary.
        """
        # Bind chart ID and 12-column grid dimensions inside `position_json`.
        return {
            "type": "CHART",
            # Format layout key `CHART-<id>` expected by Superset v2 grid engine.
            "id": f"CHART-{cid}",
            "children": [],
            "parents": parents,
            # Store grid dimensions and backing `chartId` metadata.
            "meta": {"width": width, "height": height, "chartId": cid},
        }

    # Construct Superset v2 hierarchical grid/tab layout (`position_json`).
    position_json: dict[str, object] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        # Dashboard header title block.
        "HEADER_ID": {
            "type": "HEADER",
            "id": "HEADER_ID",
            "meta": {"text": "edu-oss Institutional Analytics (Certified)"},
        },
        # Top-level grid holds the certification banner row and 6-tab container.
        "GRID_ID": {
            "type": "GRID",
            "id": "GRID_ID",
            "children": ["ROW-BANNER", "TABS-MAIN"],
            # Attach top-level GRID node under `ROOT_ID`.
            "parents": ["ROOT_ID"],
        },
        # Governance certification and WCAG/FERPA notice banner row.
        "ROW-BANNER": {
            "type": "ROW",
            "id": "ROW-BANNER",
            "children": ["MARKDOWN-BANNER"],
            # Nest banner row directly under `GRID_ID`.
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Governance callout Markdown block inside banner row.
        "MARKDOWN-BANNER": {
            "type": "MARKDOWN",
            "id": "MARKDOWN-BANNER",
            "children": [],
            # Ancestor chain down to `ROW-BANNER`.
            "parents": ["ROOT_ID", "GRID_ID", "ROW-BANNER"],
            # Full-width Markdown callout surfacing snapshot lock & FERPA suppression notice.
            "meta": {
                "width": 12,
                "height": 13,
                # Embed certified census snapshot & ADA WCAG notice banner copy.
                "code": (
                    "**Institutionally Certified IR Analytics** | `snapshot_type = 'census'` | `snapshot_version = 1`  \n"
                    "All retention cells with `n < 10` apply **FERPA complementary suppression**. "
                    "Charts use the **Okabe-Ito** colorblind-safe palette with direct data labels and accessible summary tables (ADA Title II / WCAG 2.1 AA)."
                ),
            },
        },
        # Six-tab navigation root container (`TAB-1` .. `TAB-6`).
        "TABS-MAIN": {
            "type": "TABS",
            "id": "TABS-MAIN",
            # Ordered tab IDs rendered across top navigation bar.
            "children": ["TAB-1", "TAB-2", "TAB-3", "TAB-4", "TAB-5", "TAB-6"],
            # Anchor tab container inside `GRID_ID`.
            "parents": ["ROOT_ID", "GRID_ID"],
        },
        # Tab 1: Enrollment & Census (KPI row + 2-col bar row + full-width table).
        "TAB-1": {
            "type": "TAB",
            "id": "TAB-1",
            # Tab 1 rows: top KPI row, dual trajectory bars, and Census Control table.
            "children": ["ROW-T1-KPI", "ROW-T1-BARS", "ROW-T1-TBL"],
            # Nest Tab 1 under `TABS-MAIN` with visible tab title.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Enrollment & Census"},
        },
        # Tab 1 top KPI row holding 3 Big Number cards.
        "ROW-T1-KPI": {
            "type": "ROW",
            "id": "ROW-T1-KPI",
            "children": [f"CHART-{kpi_headcount}", f"CHART-{kpi_sch}", f"CHART-{kpi_net_tuition}"],
            # Parent path down to Tab 1 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Place the three top KPI Big Numbers side by side (4 cols each = 12 cols).
        f"CHART-{kpi_headcount}": _chart_node(kpi_headcount, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_sch}": _chart_node(kpi_sch, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_net_tuition}": _chart_node(kpi_net_tuition, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        # Tab 1 second row: 6-col Headcount bar + 6-col Instructional SCH bar.
        "ROW-T1-BARS": {
            "type": "ROW",
            "id": "ROW-T1-BARS",
            "children": [f"CHART-{bar_headcount}", f"CHART-{bar_sch}"],
            # Parent path down to Tab 1 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            # Transparent row wrapper holding dual enrollment bars.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Tab 1 dual 6-col enrollment & SCH bar chart nodes.
        f"CHART-{bar_headcount}": _chart_node(bar_headcount, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        f"CHART-{bar_sch}": _chart_node(bar_sch, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        # Tab 1 bottom row: full-width WCAG Census Control Totals table.
        "ROW-T1-TBL": {
            "type": "ROW",
            "id": "ROW-T1-TBL",
            "children": [f"CHART-{tbl_census}"],
            # Parent path down to Tab 1 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{tbl_census}": _chart_node(tbl_census, 12, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-TBL"]),
        # Tab 2: Retention & Equity Gaps (5-col bar + 7-col FERPA suppressed table).
        "TAB-2": {
            "type": "TAB",
            "id": "TAB-2",
            # Tab 2 single split row pairing equity bar chart and suppressed table.
            "children": ["ROW-T2-MAIN"],
            # Nest Tab 2 under `TABS-MAIN` with visible tab title.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Retention & Equity Gaps"},
        },
        # Tab 2 main split row holding equity bar and suppressed table.
        "ROW-T2-MAIN": {
            "type": "ROW",
            "id": "ROW-T2-MAIN",
            "children": [f"CHART-{t2_bar}", f"CHART-{t2_tbl}"],
            # Parent path down to Tab 2 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2"],
            # Transparent row wrapper holding retention bar and table.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Tab 2 left 5-col bar chart and right 7-col FERPA suppressed table.
        f"CHART-{t2_bar}": _chart_node(t2_bar, 5, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        f"CHART-{t2_tbl}": _chart_node(t2_tbl, 7, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        # Tab 3: Course Bottlenecks & DFW (2-col bar row + full-width table).
        "TAB-3": {
            "type": "TAB",
            "id": "TAB-3",
            # Tab 3 top comparison bars + bottom course bottleneck table.
            "children": ["ROW-T3-TOP", "ROW-T3-BOT"],
            # Nest Tab 3 under `TABS-MAIN` with visible tab title.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Course Bottlenecks & DFW"},
        },
        # Tab 3 top row holding subject & modality DFW bar charts.
        "ROW-T3-TOP": {
            "type": "ROW",
            "id": "ROW-T3-TOP",
            "children": [f"CHART-{bar_dfw}", f"CHART-{bar_dfw_modality}"],
            # Parent path down to Tab 3 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            # Transparent row wrapper holding DFW subject & modality bars.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Tab 3 dual 6-col DFW subject and campus/modality chart nodes.
        f"CHART-{bar_dfw}": _chart_node(bar_dfw, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        f"CHART-{bar_dfw_modality}": _chart_node(bar_dfw_modality, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        # Tab 3 bottom row: full-width DFW course detail table.
        "ROW-T3-BOT": {
            "type": "ROW",
            "id": "ROW-T3-BOT",
            "children": [f"CHART-{tbl_dfw}"],
            # Parent path down to Tab 3 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            # Transparent row wrapper holding full-width DFW detail table.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Full-width 12-col DFW course table node.
        f"CHART-{tbl_dfw}": _chart_node(tbl_dfw, 12, 46, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-BOT"]),
        # Tab 4: Net Tuition & Aid (7/5 top split + 12-col discount-rate trend).
        "TAB-4": {
            "type": "TAB",
            "id": "TAB-4",
            # Tab 4 top revenue/share row + bottom discount trend line.
            "children": ["ROW-T4-TOP", "ROW-T4-BOT"],
            # Nest Tab 4 under `TABS-MAIN` with visible tab title.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Net Tuition & Aid"},
        },
        # Tab 4 top row holding NTR bar and campus gross tuition donut.
        "ROW-T4-TOP": {
            "type": "ROW",
            "id": "ROW-T4-TOP",
            "children": [f"CHART-{bar_tuition}", f"CHART-{donut_tuition_campus}"],
            # Parent path down to Tab 4 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            # Transparent row wrapper holding NTR bar and campus donut.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Tab 4 7-col NTR bar and 5-col campus gross-tuition donut nodes.
        f"CHART-{bar_tuition}": _chart_node(bar_tuition, 7, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        f"CHART-{donut_tuition_campus}": _chart_node(donut_tuition_campus, 5, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        # Tab 4 bottom row: full-width Institutional Discount Rate vs Endowed Offset trend.
        "ROW-T4-BOT": {
            "type": "ROW",
            "id": "ROW-T4-BOT",
            "children": [f"CHART-{line_discount_rate}"],
            # Parent path down to Tab 4 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            # Transparent row wrapper holding discount trend line chart.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Full-width 12-col Institutional Discount Rate trend line node.
        f"CHART-{line_discount_rate}": _chart_node(line_discount_rate, 12, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-BOT"]),
        # Tab 5: Admissions & 6-Yr Grad (2-col CDS top + 1-or-2-col IPEDS GR bottom).
        "TAB-5": {
            "type": "TAB",
            "id": "TAB-5",
            # Tab 5 CDS admissions funnel row + IPEDS 6-yr graduation row.
            "children": ["ROW-T5-TOP", "ROW-T5-BOT"],
            # Nest Tab 5 under `TABS-MAIN` with visible tab title.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Admissions & 6-Yr Grad"},
        },
        # Tab 5 top row holding CDS funnel bar and yield rate trend line.
        "ROW-T5-TOP": {
            "type": "ROW",
            "id": "ROW-T5-TOP",
            "children": [f"CHART-{bar_cds_funnel}", f"CHART-{line_admit_yield}"],
            # Parent path down to Tab 5 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            # Transparent row wrapper holding CDS funnel bar and yield trend.
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        # Tab 5 dual 6-col CDS admissions funnel and yield trend nodes.
        f"CHART-{bar_cds_funnel}": _chart_node(bar_cds_funnel, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        f"CHART-{line_admit_yield}": _chart_node(line_admit_yield, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        # Tab 5 bottom row dynamically spans 2x6-col GR charts or 1x12-col OM fallback.
        "ROW-T5-BOT": {
            "type": "ROW",
            "id": "ROW-T5-BOT",
            "children": [f"CHART-{cid}" for cid in t5_bot_charts],
            # Parent path down to Tab 5 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        **{
            # Assign 6 columns when showing dual IPEDS GR charts, else 12 columns.
            f"CHART-{cid}": _chart_node(
                cid,
                # Split 12-col grid evenly when two GR charts are shown.
                6 if len(t5_bot_charts) == 2 else 12,
                48,
                ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-BOT"],
            )
            for cid in t5_bot_charts
        },
        # Tab 6: Planning & Refresh (2x2 grid of milestones, survey conflicts, SLA, calendar).
        "TAB-6": {
            "type": "TAB",
            "id": "TAB-6",
            # Tab 6 2x2 planning milestones, survey cooldown, SLA, and calendar grid.
            "children": ["ROW-T6-TOP", "ROW-T6-BOT"],
            # Nest Tab 6 under `TABS-MAIN` with visible tab title.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Planning & Refresh"},
        },
        # Tab 6 top row holding planning milestones and survey conflicts bars.
        "ROW-T6-TOP": {
            "type": "ROW",
            "id": "ROW-T6-TOP",
            "children": [f"CHART-{bar_planning_milestones}", f"CHART-{bar_survey_conflicts}"],
            # Parent path down to Tab 6 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_planning_milestones}": _chart_node(bar_planning_milestones, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        f"CHART-{bar_survey_conflicts}": _chart_node(bar_survey_conflicts, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        # Tab 6 bottom row: 6-col Refresh SLA Latency + 6-col Current Quarter Calendar table.
        "ROW-T6-BOT": {
            "type": "ROW",
            "id": "ROW-T6-BOT",
            "children": [f"CHART-{bar_refresh_sla}", f"CHART-{tbl_where_now}"],
            # Parent path down to Tab 6 container.
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_refresh_sla}": _chart_node(bar_refresh_sla, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-BOT"]),
        f"CHART-{tbl_where_now}": _chart_node(tbl_where_now, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-BOT"]),
    }

    # Configure cross-filtering, Okabe-Ito label color overrides, and global native filters.
    json_metadata: dict[str, object] = {
        "cross_filters_enabled": True,
        "color_scheme": "okabeIto",
        "label_colors": {
            # Pin consistent Okabe-Ito colors for campuses, Pell, and financial series.
            "CAMP_01": "#0072B2",
            "CAMP_02": "#E69F00",
            "CAMP_03": "#009E73",
            "CAMP_ONL": "#CC79A7",
            # Boolean and Pell-eligibility series color bindings.
            "true": "#0072B2",
            "false": "#D55E00",
            "Pell Eligible": "#0072B2",
            "Non-Pell": "#D55E00",
            # Capitalized boolean strings and tuition/aid series colors.
            "True": "#0072B2",
            "False": "#D55E00",
            "Gross Tuition & Fees": "#0072B2",
            "Unfunded Institutional Discount": "#D55E00",
            # Net tuition and CDS admissions funnel colors.
            "Net Tuition Revenue": "#009E73",
            "Applicants": "#56B4E9",
            "Admitted": "#E69F00",
            "Enrolled (FTFT)": "#009E73",
            # Admit/yield/discount rate lines and course tier categories.
            "Admit Rate (%)": "#0072B2",
            "Yield Rate (%)": "#009E73",
            "Institutional Discount Rate (%)": "#D55E00",
            "Endowed Aid Offset (%)": "#009E73",
            # Course tier color mappings (`Gateway`, `Developmental`, `Standard`).
            "Gateway Course": "#D55E00",
            "Developmental": "#CC79A7",
            "Standard Course": "#0072B2",
        },
        # Global dashboard filters scoped across all active charts (`Term Code`, `Student Campus`).
        "native_filter_configuration": [
            {
                # Global `term_code` multi-select filter bound to `sem_enrollment_kpis`.
                "id": "NATIVE_FILTER-TERM",
                "name": "Term Code",
                "filterType": "filter_select",
                "type": "NATIVE_FILTER",
                # Target `term_code` column and allow multi-select across all charts.
                "targets": [{"datasetId": datasets["sem_enrollment_kpis"], "column": {"name": "term_code"}}],
                "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
                "controlValues": {"enableEmptyFilter": False, "multiSelect": True},
                # Apply filter across entire dashboard root and every active chart.
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "chartsInScope": all_chart_ids,
            },
            {
                # Global `student_campus_code` multi-select filter across all charts.
                "id": "NATIVE_FILTER-CAMPUS",
                "name": "Student Campus",
                "filterType": "filter_select",
                "type": "NATIVE_FILTER",
                # Target `student_campus_code` column on `sem_enrollment_kpis`.
                "targets": [{"datasetId": datasets["sem_enrollment_kpis"], "column": {"name": "student_campus_code"}}],
                "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
                "controlValues": {"enableEmptyFilter": False, "multiSelect": True},
                # Apply campus filter across entire dashboard root and all active charts.
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
                "chartsInScope": all_chart_ids,
            },
        ],
    }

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

    # Upsert dashboard and bind every active chart ID while detaching stale legacy charts.
    dash_id = client.ensure_dashboard(
        "edu-oss Institutional Analytics (Certified)",
        "eduoss-executive-command-center",
        # Pass Superset v2 layout tree, filter metadata, and custom card CSS.
        position_json,
        json_metadata,
        css=dashboard_css,
    )
    active_chart_set = set(all_chart_ids)
    # Attach each active chart explicitly to `dash_id`.
    for cid in all_chart_ids:
        link_resp = client.session.put(
            f"{client.base_url}/api/v1/chart/{cid}",
            # Bind chart exclusively to `dash_id`.
            json={"dashboards": [dash_id]},
            timeout=30,
        )
        link_resp.raise_for_status()
    # Query currently attached charts and unlink any retired/replaced charts.
    attached_resp = client.session.get(
        # Fetch active chart bindings on `dash_id` to prune legacy widgets.
        f"{client.base_url}/api/v1/dashboard/{dash_id}/charts",
        timeout=30,
    )
    if attached_resp.ok:
        for ch in attached_resp.json().get("result", []):
            # Skip unexpected non-dict items in API result payload.
            if not isinstance(ch, dict):
                continue
            cid = int(ch["id"])
            # Detach legacy charts omitted from `active_chart_set`.
            if cid not in active_chart_set:
                # Query attached charts and unlink any retired/replaced charts.
                client.session.put(
                    f"{client.base_url}/api/v1/chart/{cid}",
                    # Clear `dashboards` list to unlink retired chart from dashboard.
                    json={"dashboards": []},
                    timeout=30,
                )

    # Seed 6 Certified SQL Lab Saved Queries linking back to Cookbook, OpenMetadata, & Frappe KB.
    saved_queries = [
        (
            # Saved Query 1: Official census headcount & SCH by campus.
            "Official Census Headcount & SCH by Campus",
            "main_semantic",
            (
                "SELECT term_code,\n"
                "       student_campus_code,\n"
                "       headcount_by_student_campus,\n"
                "       sch_by_class_campus\n"
                # Query semantic enrollment view restricted to frozen census snapshots.
                "FROM main_semantic.sem_enrollment_kpis\n"
                "WHERE snapshot_type = 'census'\n"
                "ORDER BY term_code DESC, student_campus_code;"
            ),
            f"Governed semantic query separating headcount_by_student_campus from sch_by_class_campus (snapshot_type='census'). Dashboard: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | Glossary & Lineage: {OPENMETADATA_PUBLIC_URL}/ | KB: {FRAPPE_PUBLIC_ORIGIN}/helpdesk/kb",
        ),
        (
            # Saved Query 2: FERPA-suppressed FTFT retention by college & Pell.
            "Fall-to-Fall FTFT Retention (FERPA Suppressed)",
            "main_gold",
            (
                "SELECT cohort_term_code,\n"
                "       entry_college_code,\n"
                "       is_entry_pell_eligible,\n"
                "       cohort_n_suppressed,\n"
                # Select suppressed retained count, rate, and suppression status flag.
                "       retained_n_suppressed,\n"
                "       retention_rate_pct,\n"
                "       suppression_status\n"
                "FROM main_gold.mart_ipeds_retention\n"
                "ORDER BY cohort_term_code DESC, entry_college_code;"
            ),
            f"Disaggregated FTFT retention by college and entering Pell status with FERPA n < 10 suppression. Dashboard Tab 2: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            # Saved Query 3: Gateway & developmental course DFW bottlenecks.
            "Gateway & Developmental Course DFW Bottlenecks",
            "main_gold",
            (
                "SELECT term_code,\n"
                "       class_campus_code,\n"
                "       subject_code,\n"
                "       course_number,\n"
                # Include enrollment volume, SCH, and DFW % filtered to gateway/dev courses.
                "       enrollment_n,\n"
                "       sch_by_class_campus,\n"
                "       dfw_rate_pct\n"
                "FROM main_gold.mart_course_bottlenecks\n"
                "WHERE is_gateway_course IS TRUE OR is_developmental IS TRUE\n"
                "ORDER BY dfw_rate_pct DESC, enrollment_n DESC;"
            ),
            f"Primary-component census enrollment and DFW rate using effective_final_grade. Dashboard Tab 3: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            # Saved Query 4: Net Tuition Revenue separating unfunded discounts vs endowed aid.
            "Net Tuition Revenue (Unfunded Discount vs Endowed Aid)",
            "main_gold",
            (
                "SELECT academic_year,\n"
                "       student_campus_code,\n"
                "       billed_students,\n"
                "       gross_tuition_fees,\n"
                # Expose unfunded institutional discount separately from donor-funded endowed aid.
                "       unfunded_institutional_discount,\n"
                "       endowed_aid_offset,\n"
                "       net_tuition_revenue\n"
                "FROM main_gold.mart_net_tuition_aid\n"
                "ORDER BY academic_year DESC, student_campus_code;"
            ),
            f"Gross tuition/fees minus UNRESTRICTED_OP discounts, with RESTRICTED_ENDOW aid shown separately. Dashboard Tab 4: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            # Saved Query 5: Official 10th-day census control totals & Pell career audit.
            "Census Control Totals & Pell Career Audit",
            "main_gold",
            (
                "SELECT term_code,\n"
                "       snapshot_type,\n"
                "       snapshot_version,\n"
                "       is_official_filing,\n"
                # Select campus headcount, attempted credits, and Pell career count.
                "       student_campus_code,\n"
                "       unduplicated_headcount,\n"
                "       total_attempted_credits,\n"
                "       pell_career_records\n"
                "FROM main_gold.mart_census_control_totals\n"
                "WHERE snapshot_type = 'census'\n"
                "ORDER BY term_code DESC, student_campus_code;"
            ),
            f"Official 10th-day census control totals for reconciliation against IPEDS / state reporting. Frappe KB: {FRAPPE_PUBLIC_ORIGIN}/helpdesk/kb | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            # Saved Query 6: NCES IPEDS EF1 key-value statutory upload strings.
            "IPEDS EF1 Key-Value Statutory Upload",
            "main_gold",
            (
                "SELECT unitid,\n"
                "       survsect,\n"
                "       part,\n"
                "       term_code,\n"
                # Select DCS variable name, numeric value, and formatted key-value string.
                "       line_code,\n"
                "       ipeds_var_name,\n"
                "       var_value,\n"
                "       kv_record\n"
                "FROM main_gold.mart_ipeds_ef_key_value_upload\n"
                "ORDER BY term_code DESC, line_code, ipeds_var_name;"
            ),
            f"NCES IPEDS Data Collection System (DCS) EF1 key-value upload strings ready for statutory submission. Zensical Cookbook SOP-01: {COOKBOOK_PUBLIC_URL}/runbooks/sop-01-ipeds-fall-enrollment/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
    ]
    # Upsert each Saved Query with a 50ms pacing delay.
    for sq_label, sq_schema, sq_sql, sq_desc in saved_queries:
        time.sleep(0.05)
        client.ensure_saved_query(sq_label, db_id, sq_schema, sq_sql, sq_desc)

    # Provision EduOSS RBAC roles, dev/demo persona accounts, and Dean_ENG RLS rules.
    rls_summary = ensure_rls_personas(client, datasets, dash_id=dash_id)
    # Emit bootstrap completion summary for compose/CLI verification logs.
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


def filter_dean_role_permissions(
    all_perms: list[dict[str, object]],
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
        for p in all_perms
        if (p.get("permission") or {}).get("name") in disallowed_perm_names
    }
    # Grant `datasource_access` strictly for `dean_allowed_ids` datasets.
    dean_ds_perm_ids = [
        int(p["id"])
        # Keep only `datasource_access` entries matching `(id:<ds_id>)` for ENG-allowed datasets.
        for p in all_perms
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

    # Paginate `/api/v1/security/permissions-resources/` to collect all Superset perms.
    all_perms: list[dict[str, object]] = []
    page = 0
    while True:
        # Fetch 100-item permission pages until `count` is exhausted.
        pr = client.session.get(
            # Request next 100-item slice of FAB permission-view-menu mappings.
            f"{client.base_url}/api/v1/security/permissions-resources/?q=(page:{page},page_size:100)",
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

    # Resolve built-in Alpha & Gamma permission sets and strip CSV export from Gamma.
    alpha_perms = _role_perm_ids(roles_by_name["Alpha"]) if "Alpha" in roles_by_name else []
    gamma_perms = _role_perm_ids(roles_by_name["Gamma"]) if "Gamma" in roles_by_name else []
    # Identify FAB `can_csv` / `can_export_csv` permission IDs for removal.
    csv_perm_ids = {
        int(p["id"])
        # Match FAB `can_csv` and `can_export_csv` permission names across view menus.
        for p in all_perms
        if (p.get("permission") or {}).get("name") in {"can_csv", "can_export_csv"}
    }
    if "Gamma" in roles_by_name and csv_perm_ids and any(pid in csv_perm_ids for pid in gamma_perms):
        # Strip CSV export rights from Gamma so lower-privilege users cannot bulk export.
        gamma_no_csv = [pid for pid in gamma_perms if pid not in csv_perm_ids]
        client.session.post(
            # Persist updated Gamma permissions excluding CSV download rights.
            f"{client.base_url}/api/v1/security/roles/{roles_by_name['Gamma']}/permissions",
            # Submit filtered Gamma permission IDs excluding CSV download rights.
            json={"permission_view_menu_ids": gamma_no_csv},
            timeout=15,
        ).raise_for_status()

    # Upsert the three EduOSS persona roles and attach computed permission IDs.
    role_specs = {
        "EduOSS_Provost": alpha_perms,
        "EduOSS_IR_Analyst": alpha_perms,
        # Derive Engineering Dean permissions from Gamma + allowed datasets without CSV export.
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
                # Apply 15s HTTP timeout on user creation.
                timeout=15,
            )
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
            # Use 15s HTTP timeout on dashboard role binding update.
            timeout=15,
        ).raise_for_status()

    return {"roles": len(role_specs), "users": users_created, "rls_rules": len(rls_specs)}


if __name__ == "__main__":
    main()
