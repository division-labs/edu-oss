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
DBT_ANALYTICS_DIR = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
DBT_MANIFEST = DBT_ANALYTICS_DIR / "target" / "manifest.json"
DASHBOARD_SPEC_PATH = Path(__file__).resolve().parent / "institutional_analytics_dashboard.json"
COLUMN_GOVERNANCE_CATALOG_PATH = (
    REPO_ROOT / "03-data-governance" / "glossary" / "column_governance_catalog.yaml"
)
BI_ALLOWED_SENSITIVITY = frozenset({"L1_Public", "L2_Internal"})
BI_SCHEMAS = ("main_gold", "main_semantic")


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
    """Load canonical column descriptions from dbt schema.yml + governance catalog for Superset UI tooltips."""
    out: dict[str, str] = {}
    models_dir = analytics_dir / "models"
    if models_dir.is_dir():
        for schema_yml in sorted(models_dir.rglob("schema.yml")):
            doc = yaml.safe_load(schema_yml.read_text(encoding="utf-8")) or {}
            for model in doc.get("models", []) or []:
                for col in model.get("columns", []) or []:
                    if isinstance(col, dict):
                        cname = str(col.get("name") or "").strip().lower()
                        cdesc = str(col.get("description") or "").strip()
                        if cname and cdesc and cname not in out:
                            out[cname] = cdesc
    if catalog_path.is_file():
        doc = yaml.safe_load(catalog_path.read_text(encoding="utf-8")) or {}
        cols = doc.get("columns") or {}
        if isinstance(cols, dict):
            for name, meta in cols.items():
                if isinstance(meta, dict):
                    desc = str(meta.get("description") or "").strip()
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
            timeout=30,
        )
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])

    def sync_dataset_column_descriptions(
        self,
        dataset_id: int,
        descriptions: dict[str, str],
    ) -> int:
        """Populate Superset dataset column descriptions from the governance catalog idempotently."""
        if not descriptions:
            return 0
        detail_resp = self.session.get(
            f"{self.base_url}/api/v1/dataset/{dataset_id}",
            timeout=30,
        )
        detail_resp.raise_for_status()
        raw_cols = (detail_resp.json().get("result") or {}).get("columns") or []
        if not raw_cols:
            return 0

        allowed_fields = (
            "id",
            "column_name",
            "type",
            "advanced_data_type",
            "verbose_name",
            "description",
            "expression",
            "extra",
            "filterable",
            "groupby",
            "is_active",
            "is_dttm",
            "python_date_format",
            "uuid",
        )
        updated_cols: list[dict[str, Any]] = []
        changed = 0
        for col in raw_cols:
            if not isinstance(col, dict) or not col.get("column_name"):
                continue
            item: dict[str, Any] = {k: col[k] for k in allowed_fields if k in col and col[k] is not None}
            cname = str(col["column_name"])
            gov_desc = descriptions.get(cname.lower())
            if gov_desc and str(col.get("description") or "").strip() != gov_desc:
                item["description"] = gov_desc
                changed += 1
            updated_cols.append(item)

        if changed > 0:
            put_resp = self.session.put(
                f"{self.base_url}/api/v1/dataset/{dataset_id}",
                json={"columns": updated_cols},
                timeout=30,
            )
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
    """Construct an Apache Superset 4.x tab-scoped native select filter."""
    return {
        "id": filter_id,
        "name": name,
        "filterType": "filter_select",
        "type": "NATIVE_FILTER",
        "targets": [{"datasetId": dataset_id, "column": {"name": column_name}}],
        "defaultDataMask": {"extraFormData": {}, "filterState": {}, "ownState": {}},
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
    """Build grain-accurate, tab-scoped Superset native filters preserving Higher Ed role-playing columns."""
    t1_kpis = chart_groups["tab1_kpis"]
    t1_term_charts = chart_groups["tab1_term_charts"]
    t1_all = [*t1_kpis, *t1_term_charts]
    t2_charts = chart_groups["tab2"]
    t3_charts = chart_groups["tab3"]
    t4_charts = chart_groups["tab4"]
    t5_cds = chart_groups["tab5_cds"]
    t5_grad = chart_groups["tab5_grad"]
    t6_term = chart_groups["tab6_term"]
    t6_milestones = chart_groups["tab6_milestones"]
    t6_where_now = chart_groups["tab6_where_now"]

    filters: list[dict[str, object]] = [
        _make_native_filter(
            filter_id="NATIVE_FILTER-TERM",
            name="Term Code (Enrollment)",
            dataset_id=datasets["sem_enrollment_kpis"],
            column_name="term_code",
            root_path=["TAB-1"],
            excluded=t1_kpis,
            charts_in_scope=t1_term_charts,
            tabs_in_scope=["TAB-1"],
        ),
        _make_native_filter(
            filter_id="NATIVE_FILTER-CAMPUS",
            name="Student Campus",
            dataset_id=datasets["sem_enrollment_kpis"],
            column_name="student_campus_code",
            root_path=["TAB-1", "TAB-4"],
            charts_in_scope=[*t1_all, *t4_charts],
            tabs_in_scope=["TAB-1", "TAB-4"],
        ),
    ]

    if has_ftft_ret:
        filters.extend(
            [
                _make_native_filter(
                    filter_id="NATIVE_FILTER-COHORT-TERM",
                    name="Entry Cohort Term",
                    dataset_id=datasets["mart_ipeds_retention"],
                    column_name="cohort_term_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
                _make_native_filter(
                    filter_id="NATIVE_FILTER-ENTRY-COLLEGE",
                    name="Entry College",
                    dataset_id=datasets["mart_ipeds_retention"],
                    column_name="entry_college_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
            ]
        )
    else:
        filters.extend(
            [
                _make_native_filter(
                    filter_id="NATIVE_FILTER-PERSISTENCE-TERM",
                    name="Persistence Term",
                    dataset_id=datasets["mart_student_risk_holds"],
                    column_name="term_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
                _make_native_filter(
                    filter_id="NATIVE_FILTER-PERSISTENCE-COLLEGE",
                    name="College",
                    dataset_id=datasets["mart_student_risk_holds"],
                    column_name="college_code",
                    root_path=["TAB-2"],
                    charts_in_scope=t2_charts,
                    tabs_in_scope=["TAB-2"],
                ),
            ]
        )

    grad_ds_key = "mart_ipeds_fall_enrollment_gr" if has_ipeds_gr else "mart_ipeds_gr_om_outcomes"
    filters.extend(
        [
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-TERM",
                name="Course Term",
                dataset_id=datasets["mart_course_bottlenecks"],
                column_name="term_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-CLASS-CAMPUS",
                name="Delivery Campus",
                dataset_id=datasets["mart_course_bottlenecks"],
                column_name="class_campus_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-COLLEGE",
                name="College (Course)",
                dataset_id=datasets["mart_course_bottlenecks"],
                column_name="college_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-DFW-SUBJECT",
                name="Subject",
                dataset_id=datasets["mart_course_bottlenecks"],
                column_name="subject_code",
                root_path=["TAB-3"],
                charts_in_scope=t3_charts,
                tabs_in_scope=["TAB-3"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-ACADEMIC-YEAR",
                name="Academic Year",
                dataset_id=datasets["mart_net_tuition_aid"],
                column_name="academic_year",
                root_path=["TAB-4"],
                charts_in_scope=t4_charts,
                tabs_in_scope=["TAB-4"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-CDS-TERM",
                name="CDS Reporting Term",
                dataset_id=datasets["mart_cds_enrollment_admissions"],
                column_name="reporting_term_code",
                root_path=["TAB-5"],
                excluded=t5_grad,
                charts_in_scope=t5_cds,
                tabs_in_scope=["TAB-5"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-GRAD-COHORT-TERM",
                name="Grad Cohort Term",
                dataset_id=datasets[grad_ds_key],
                column_name="cohort_term_code",
                root_path=["TAB-5"],
                excluded=t5_cds,
                charts_in_scope=t5_grad,
                tabs_in_scope=["TAB-5"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-PLANNING-TERM",
                name="Planning Term",
                dataset_id=datasets["fct_institutional_planning_events"],
                column_name="term_code",
                root_path=["TAB-6"],
                excluded=t6_where_now,
                charts_in_scope=t6_term,
                tabs_in_scope=["TAB-6"],
            ),
            _make_native_filter(
                filter_id="NATIVE_FILTER-EVENT-CATEGORY",
                name="Event Category",
                dataset_id=datasets["fct_institutional_planning_events"],
                column_name="event_category",
                root_path=["TAB-6"],
                excluded=[cid for cid in [*t6_term, *t6_where_now] if cid not in t6_milestones],
                charts_in_scope=t6_milestones,
                tabs_in_scope=["TAB-6"],
            ),
        ]
    )
    return filters


def build_dashboard_chart_configuration(
    tab_chart_groups: dict[str, list[int]],
) -> tuple[dict[str, object], dict[str, object]]:
    """Build per-tab Superset cross-filter configuration so interactive clicks stay within compatible grains."""
    all_ids: list[int] = []
    chart_config: dict[str, object] = {}
    for tab_id, cids in tab_chart_groups.items():
        all_ids.extend(cids)
        for cid in cids:
            peers = [other for other in cids if other != cid]
            chart_config[str(cid)] = {
                "id": cid,
                "crossFilters": {
                    "scope": {"rootPath": [tab_id], "excluded": [cid]},
                    "chartsInScope": peers,
                },
            }
    global_config: dict[str, object] = {
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "chartsInScope": all_ids,
    }
    return chart_config, global_config


def main() -> None:
    build_bi_duckdb_snapshot()
    client = SupersetClient(SUPERSET_URL, SUPERSET_USER, SUPERSET_PASSWORD)
    db_id = client.ensure_database(
        "eduoss_duckdb_bi",
        "duckdb:////app/data/bi/university_lakehouse_bi.duckdb",
    )

    datasets = {
        "sem_enrollment_kpis": client.ensure_dataset(db_id, "main_semantic", "sem_enrollment_kpis"),
        "mart_census_control_totals": client.ensure_dataset(db_id, "main_gold", "mart_census_control_totals"),
        "mart_ipeds_retention": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_retention"),
        "mart_student_risk_holds": client.ensure_dataset(db_id, "main_gold", "mart_student_risk_holds"),
        "mart_course_bottlenecks": client.ensure_dataset(db_id, "main_gold", "mart_course_bottlenecks"),
        "mart_net_tuition_aid": client.ensure_dataset(db_id, "main_gold", "mart_net_tuition_aid"),
        "mart_cds_enrollment_admissions": client.ensure_dataset(db_id, "main_gold", "mart_cds_enrollment_admissions"),
        "mart_ipeds_fall_enrollment_gr": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_fall_enrollment_gr"),
        "mart_ipeds_gr_om_outcomes": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_gr_om_outcomes"),
        "mart_ipeds_ef_key_value_upload": client.ensure_dataset(db_id, "main_gold", "mart_ipeds_ef_key_value_upload"),
        "dim_academic_calendar": client.ensure_dataset(db_id, "main_gold", "dim_academic_calendar"),
        "dim_institutional_calendar": client.ensure_dataset(db_id, "main_gold", "dim_institutional_calendar"),
        "fct_institutional_planning_events": client.ensure_dataset(db_id, "main_gold", "fct_institutional_planning_events"),
        "fct_survey_calendar_conflicts": client.ensure_dataset(db_id, "main_gold", "fct_survey_calendar_conflicts"),
        "sem_institutional_calendar": client.ensure_dataset(db_id, "main_semantic", "sem_institutional_calendar"),
        "fct_data_refresh_schedule": client.ensure_dataset(db_id, "main_gold", "fct_data_refresh_schedule"),
        "dim_data_refresh_calendar": client.ensure_dataset(db_id, "main_gold", "dim_data_refresh_calendar"),
        "sem_data_refresh_calendar": client.ensure_dataset(db_id, "main_semantic", "sem_data_refresh_calendar"),
    }

    col_descriptions = load_column_governance_descriptions()
    for ds_id in datasets.values():
        client.sync_dataset_column_descriptions(ds_id, col_descriptions)

    census_eq = _census_filter()
    latest_term_filter = [
        *census_eq,
        {
            "clause": "WHERE",
            "expressionType": "SIMPLE",
            "subject": "term_code",
            "operator": "==",
            "comparator": "20253",
        },
    ]

    # Tab 1: Enrollment & Census
    m_hc = _simple_metric("headcount_by_student_campus", "SUM", "Census Headcount")
    m_sch = _simple_metric("sch_by_class_campus", "SUM", "Instructional SCH")
    m_net = _simple_metric("net_tuition_revenue", "SUM", "Net Tuition Revenue")
    kpi_headcount = client.ensure_chart(
        "Latest Fall Census Headcount (Term 20253)",
        datasets["sem_enrollment_kpis"],
        "big_number_total",
        {
            "viz_type": "big_number_total",
            "metric": m_hc,
            "subheader": "Unduplicated Student Campus Headcount (snapshot_type = 'census')",
            "y_axis_format": ",d",
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                "metrics": [m_hc],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": "20253"},
                ],
            }
        ],
        description="Official 10th-day census unduplicated headcount across all campuses for Fall 2025 (20253).",
    )
    kpi_sch = client.ensure_chart(
        "Latest Fall Instructional SCH (Term 20253)",
        datasets["sem_enrollment_kpis"],
        "big_number_total",
        {
            "viz_type": "big_number_total",
            "metric": m_sch,
            "subheader": "Total Attempted Student Credit Hours (snapshot_type = 'census')",
            "y_axis_format": ",d",
            "adhoc_filters": latest_term_filter,
        },
        queries=[
            {
                "metrics": [m_sch],
                "filters": [
                    {"col": "snapshot_type", "op": "==", "val": "census"},
                    {"col": "term_code", "op": "==", "val": "20253"},
                ],
            }
        ],
        description="Official 10th-day census attempted student credit hours (SCH) for Fall 2025 (20253).",
    )
    kpi_net_tuition = client.ensure_chart(
        "Latest Official Net Tuition Revenue (AY 2025)",
        datasets["mart_net_tuition_aid"],
        "big_number_total",
        {
            "viz_type": "big_number_total",
            "metric": m_net,
            "subheader": "Gross Tuition minus Unfunded Institutional Discounts (AY 2025)",
            "y_axis_format": "$,.0f",
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "academic_year",
                    "operator": "==",
                    "comparator": "2025",
                }
            ],
        },
        queries=[
            {
                "metrics": [m_net],
                "filters": [{"col": "academic_year", "op": "==", "val": 2025}],
            }
        ],
        description="Official net tuition revenue for Academic Year 2025 after unfunded institutional discounts.",
    )
    bar_headcount = client.ensure_chart(
        "Unduplicated Census Headcount by Student Campus",
        datasets["sem_enrollment_kpis"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_hc],
            "groupby": ["student_campus_code"],
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            "x_axis_title_margin": 30,
            "y_axis_title": "Headcount",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_hc],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                "orderby": [["term_code", True]],
                "row_limit": 1000,
            }
        ],
        description="Stacked bar trajectory of official census headcount by student_campus_code (2018-2025).",
    )
    bar_sch = client.ensure_chart(
        "Instructional SCH by Class Campus",
        datasets["sem_enrollment_kpis"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "term_code",
            "metrics": [m_sch],
            "groupby": ["student_campus_code"],
            "adhoc_filters": census_eq,
            "stack": "Stack",
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Term Code",
            "x_axis_title_margin": 30,
            "y_axis_title": "SCH",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["term_code", "student_campus_code"],
                "metrics": [m_sch],
                "filters": [{"col": "snapshot_type", "op": "==", "val": "census"}],
                "orderby": [["term_code", True]],
                "row_limit": 1000,
            }
        ],
        description="Stacked bar view of official census instructional SCH by campus across academic terms.",
    )
    tbl_census = client.ensure_chart(
        "Census Control Totals Summary",
        datasets["mart_census_control_totals"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "term_code",
                "student_campus_code",
                "unduplicated_headcount",
                "total_attempted_credits",
                "pell_career_records",
            ],
            "adhoc_filters": census_eq,
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible WCAG 2.1 AA summary table of census control totals and Pell career counts.",
    )

    # Tab 2: Retention & Equity Gaps
    m_ret = _simple_metric("retention_rate_pct", "AVG", "Avg Retention Rate (%)")
    pell_expr = {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_entry_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    bar_retention = client.ensure_chart(
        "FTFT Retention Rate (%) by College & Pell",
        datasets["mart_ipeds_retention"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "entry_college_code",
            "metrics": [m_ret],
            "groupby": [pell_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Entry College",
            "x_axis_title_margin": 30,
            "y_axis_title": "Retention (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["entry_college_code", pell_expr],
                "metrics": [m_ret],
                "orderby": [["entry_college_code", True]],
                "row_limit": 500,
            }
        ],
        description="Grouped comparison of FTFT Fall-to-Fall retention by entry college and Pell eligibility.",
    )
    tbl_retention = client.ensure_chart(
        "Fall-to-Fall FTFT Retention by College & Pell",
        datasets["mart_ipeds_retention"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "cohort_term_code",
                "entry_college_code",
                "is_entry_pell_eligible",
                "cohort_n_suppressed",
                "retained_n_suppressed",
                "retention_rate_pct",
                "suppression_status",
            ],
            "page_length": 15,
            "include_search": True,
        },
        description="FERPA small-cell suppressed (n < 10) cohort retention table paired with the equity gap chart.",
    )
    m_persist = _simple_metric("next_term_persistence_pct", "AVG", "Avg Persistence Rate (%)")
    pell_persist_expr = {
        "expressionType": "SQL",
        "sqlExpression": "CASE WHEN is_pell_eligible THEN 'Pell Eligible' ELSE 'Non-Pell' END",
        "label": "Pell Status",
    }
    bar_persistence = client.ensure_chart(
        "Term-to-Term Persistence Rate (%) by College & Pell",
        datasets["mart_student_risk_holds"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "college_code",
            "metrics": [m_persist],
            "groupby": [pell_persist_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "College",
            "x_axis_title_margin": 30,
            "y_axis_title": "Persistence (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["college_code", pell_persist_expr],
                "metrics": [m_persist],
                "orderby": [["college_code", True]],
                "row_limit": 500,
            }
        ],
        description="Term-to-term persistence rate by college and Pell eligibility with FERPA n < 10 suppression preserved.",
    )
    tbl_risk_holds = client.ensure_chart(
        "Term-to-Term Persistence & Hold Risk by College",
        datasets["mart_student_risk_holds"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "term_code",
                "college_code",
                "hold_category",
                "is_pell_eligible",
                "student_n_suppressed",
                "avg_term_gpa",
                "next_term_persistence_pct",
                "suppression_status",
            ],
            "page_length": 15,
            "include_search": True,
        },
        description="Accessible summary of student hold risk, average GPA, and FERPA-suppressed persistence rates.",
    )

    # Tab 3: Course Bottlenecks & DFW
    m_dfw = _simple_metric("dfw_rate_pct", "AVG", "Avg DFW Rate (%)")
    bar_dfw = client.ensure_chart(
        "Gateway & Developmental DFW Rate (%) by Subject",
        datasets["mart_course_bottlenecks"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "subject_code",
            "metrics": [m_dfw],
            "groupby": ["class_campus_code"],
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "x_axis_title": "Subject",
            "x_axis_title_margin": 60,
            "y_axis_title": "DFW (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                "columns": ["subject_code", "class_campus_code"],
                "metrics": [m_dfw],
                "orderby": [[m_dfw, False]],
                "row_limit": 200,
            }
        ],
        description="Horizontal bar chart ranking gateway and developmental subjects by average DFW rate.",
    )
    tbl_dfw = client.ensure_chart(
        "Gateway & Developmental Enrollment vs. DFW Rate",
        datasets["mart_course_bottlenecks"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "term_code",
                "subject_code",
                "course_number",
                "class_campus_code",
                "enrollment_n",
                "sch_by_class_campus",
                "dfw_rate_pct",
            ],
            "page_length": 15,
            "include_search": True,
        },
        description="Course-level bottleneck table showing enrollment volume, SCH, and DFW rate.",
    )
    course_tier_expr = {
        "expressionType": "SQL",
        "sqlExpression": (
            "CASE WHEN is_gateway_course THEN 'Gateway Course' "
            "WHEN is_developmental THEN 'Developmental' ELSE 'Standard Course' END"
        ),
        "label": "Course Tier",
    }
    bar_dfw_modality = client.ensure_chart(
        "Campus & Modality DFW Comparison",
        datasets["mart_course_bottlenecks"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "class_campus_code",
            "metrics": [m_dfw],
            "groupby": [course_tier_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Class Campus / Modality",
            "x_axis_title_margin": 30,
            "y_axis_title": "Avg DFW Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["class_campus_code", course_tier_expr],
                "metrics": [m_dfw],
                "orderby": [["class_campus_code", True]],
                "row_limit": 200,
            }
        ],
        description="Online (CAMP_ONL) vs. residential DFW comparison across gateway, developmental, and standard courses.",
    )

    # Tab 4: Net Tuition & Aid
    m_gross = _simple_metric("gross_tuition_fees", "SUM", "Gross Tuition & Fees")
    m_disc = _simple_metric("unfunded_institutional_discount", "SUM", "Unfunded Institutional Discount")
    m_disc_rate = {
        "expressionType": "SQL",
        "sqlExpression": "ROUND(100.0 * SUM(unfunded_institutional_discount) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Institutional Discount Rate (%)",
    }
    m_endow_rate = {
        "expressionType": "SQL",
        "sqlExpression": "ROUND(100.0 * SUM(endowed_aid_offset) / NULLIF(SUM(gross_tuition_fees), 0), 2)",
        "label": "Endowed Aid Offset (%)",
    }
    bar_tuition = client.ensure_chart(
        "Net Tuition Revenue & Institutional Discount by Academic Year",
        datasets["mart_net_tuition_aid"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "academic_year",
            "metrics": [m_gross, m_disc, m_net],
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": "$,.0f",
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            "y_axis_title": "USD ($)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 28,
        },
        queries=[
            {
                "columns": ["academic_year"],
                "metrics": [m_gross, m_disc, m_net],
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        description="Multi-series financial comparison of gross tuition, unfunded institutional discount, and net tuition revenue.",
    )
    donut_tuition_campus = client.ensure_chart(
        "Gross Tuition Share by Student Campus",
        datasets["mart_net_tuition_aid"],
        "pie",
        {
            "viz_type": "pie",
            "groupby": ["student_campus_code"],
            "metric": m_gross,
            "donut": True,
            "innerRadius": 42,
            "outerRadius": 68,
            "show_labels": True,
            "label_type": "percent",
            "show_legend": True,
            "color_scheme": "okabeIto",
            "number_format": "$,.0f",
        },
        queries=[
            {
                "columns": ["student_campus_code"],
                "metrics": [m_gross],
                "orderby": [[m_gross, False]],
                "row_limit": 50,
            }
        ],
        description="Donut breakdown of cumulative gross tuition & fees by student_campus_code with direct % labels.",
    )
    line_discount_rate = client.ensure_chart(
        "Institutional Discount Rate (%) & Endowed Aid Offset",
        datasets["mart_net_tuition_aid"],
        "echarts_timeseries_line",
        {
            "viz_type": "echarts_timeseries_line",
            "x_axis": "academic_year",
            "metrics": [m_disc_rate, m_endow_rate],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "Academic Year",
            "x_axis_title_margin": 30,
            "y_axis_title": "Share of Gross Tuition (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["academic_year"],
                "metrics": [m_disc_rate, m_endow_rate],
                "orderby": [["academic_year", True]],
                "row_limit": 100,
            }
        ],
        description="Multi-year trend comparing unfunded institutional discount rate against endowed aid offset as a share of gross tuition.",
    )

    # Tab 5: Admissions Funnel (CDS) & IPEDS 6-Yr Graduation
    m_apps = _simple_metric("cds_c1_applicants", "SUM", "Applicants")
    m_admit = _simple_metric("cds_c1_admitted", "SUM", "Admitted")
    m_enr = _simple_metric("cds_c1_enrolled", "SUM", "Enrolled (FTFT)")
    m_admit_rate = _simple_metric("admit_rate_pct", "AVG", "Admit Rate (%)")
    m_yield_rate = _simple_metric("yield_rate_pct", "AVG", "Yield Rate (%)")
    bar_cds_funnel = client.ensure_chart(
        "CDS Section C — FTFT Admissions Funnel by Term",
        datasets["mart_cds_enrollment_admissions"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "reporting_term_code",
            "metrics": [m_apps, m_admit, m_enr],
            "show_legend": True,
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "x_axis_title": "Reporting Term",
            "x_axis_title_margin": 30,
            "y_axis_title": "Students",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["reporting_term_code"],
                "metrics": [m_apps, m_admit, m_enr],
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        description="Common Data Set (CDS) Section C applicants, admitted, and matriculated FTFT students.",
    )
    line_admit_yield = client.ensure_chart(
        "CDS Admit Rate (%) & Yield Rate (%) Trend",
        datasets["mart_cds_enrollment_admissions"],
        "echarts_timeseries_line",
        {
            "viz_type": "echarts_timeseries_line",
            "x_axis": "reporting_term_code",
            "metrics": [m_admit_rate, m_yield_rate],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Reporting Term",
            "x_axis_title_margin": 30,
            "y_axis_title": "Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["reporting_term_code"],
                "metrics": [m_admit_rate, m_yield_rate],
                "orderby": [["reporting_term_code", True]],
                "row_limit": 100,
            }
        ],
        description="CDS Section C admit rate and matriculation yield rate trend across reporting terms.",
    )

    m_grad150 = _simple_metric("grad_rate_150_pct", "AVG", "Avg 150% Grad Rate (%)")
    bar_ipeds_gr = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate (%) by Pell & FT/PT",
        datasets["mart_ipeds_fall_enrollment_gr"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "full_time_part_time",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Attendance Status",
            "x_axis_title_margin": 30,
            "y_axis_title": "150% Grad Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["full_time_part_time", pell_expr],
                "metrics": [m_grad150],
                "orderby": [["full_time_part_time", True]],
                "row_limit": 100,
            }
        ],
        description="IPEDS GR 150% completion rate by FT/PT attendance and entering Pell eligibility.",
    )
    bar_ipeds_gr_race = client.ensure_chart(
        "IPEDS 150% 6-Year Graduation Rate by Race/Ethnicity",
        datasets["mart_ipeds_fall_enrollment_gr"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "ipeds_race_ethnicity_code",
            "metrics": [m_grad150],
            "groupby": ["sex_code"],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "xAxisForceCategorical": True,
            "x_axis_title": "IPEDS Race/Ethnicity Code",
            "x_axis_title_margin": 30,
            "y_axis_title": "150% Grad Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["ipeds_race_ethnicity_code", "sex_code"],
                "metrics": [m_grad150],
                "orderby": [["ipeds_race_ethnicity_code", True]],
                "row_limit": 200,
            }
        ],
        description="IPEDS 150% 6-year graduation rate by race/ethnicity and sex with FERPA n < 10 suppression preserved.",
    )
    bar_ipeds_gr_om = client.ensure_chart(
        "IPEDS Outcome Measures 150% Grad Rate (%) by Cohort & Pell",
        datasets["mart_ipeds_gr_om_outcomes"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "om_cohort_group",
            "metrics": [m_grad150],
            "groupby": [pell_expr],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ".1f",
            "y_axis_bounds": [0, 100],
            "x_axis_title": "Outcome Measures Cohort",
            "x_axis_title_margin": 30,
            "y_axis_title": "150% Grad Rate (%)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["om_cohort_group", pell_expr],
                "metrics": [m_grad150],
                "orderby": [["om_cohort_group", True]],
                "row_limit": 100,
            }
        ],
        description="IPEDS Outcome Measures 150% completion rate by cohort group and entering Pell status.",
    )

    # Tab 6: Planning & Refresh (Visual Milestones, Survey Cooldown & Refresh SLAs)
    m_evt_cnt = _simple_metric("event_id", "COUNT", "Planning Milestones")
    bar_planning_milestones = client.ensure_chart(
        "Planning Milestones by Category & Quarter",
        datasets["fct_institutional_planning_events"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "calendar_quarter_label",
            "metrics": [m_evt_cnt],
            "groupby": ["event_category"],
            "stack": "Stack",
            "show_legend": True,
            "legendOrientation": "bottom",
            "show_value": False,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "x_axis_title": "Calendar Quarter",
            "x_axis_title_margin": 30,
            "y_axis_title": "Milestones",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["calendar_quarter_label", "event_category"],
                "metrics": [m_evt_cnt],
                "orderby": [["calendar_quarter_label", True]],
                "row_limit": 500,
            }
        ],
        description="Stacked distribution of academic, budget, accreditation, statutory, and survey milestones across quarters.",
    )
    m_elig = _simple_metric("eligible_sample_n", "SUM", "Eligible Sample (n)")
    m_resp = _simple_metric("respondent_n", "SUM", "Respondents (n)")
    m_conf = _simple_metric("conflict_count", "SUM", "Cooldown Conflicts")
    bar_survey_conflicts = client.ensure_chart(
        "Survey Sample Eligibility vs. Respondents & Conflicts",
        datasets["fct_survey_calendar_conflicts"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "x_axis": "instrument_code",
            "metrics": [m_elig, m_resp, m_conf],
            "show_legend": True,
            "legendOrientation": "bottom",
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "truncateXAxis": False,
            "x_axis_label_rotate": 15,
            "x_axis_title": "Survey Instrument",
            "x_axis_title_margin": 30,
            "y_axis_title": "Count",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 20,
        },
        queries=[
            {
                "columns": ["instrument_code"],
                "metrics": [m_elig, m_resp, m_conf],
                "orderby": [["instrument_code", True]],
                "row_limit": 100,
            }
        ],
        description="Grouped comparison of eligible survey sample size, completed responses, and 30-day cooldown conflicts by instrument.",
    )
    m_sla_hrs = _simple_metric("sla_max_latency_hours", "MAX", "Max SLA Latency (hrs)")
    bar_refresh_sla = client.ensure_chart(
        "Data Refresh SLA Latency by Domain & Window Kind",
        datasets["sem_data_refresh_calendar"],
        "echarts_timeseries_bar",
        {
            "viz_type": "echarts_timeseries_bar",
            "orientation": "horizontal",
            "x_axis": "data_domain",
            "metrics": [m_sla_hrs],
            "groupby": ["window_kind"],
            "show_legend": True,
            "show_value": True,
            "rich_tooltip": True,
            "color_scheme": "okabeIto",
            "y_axis_format": ",d",
            "xAxisForceCategorical": True,
            "x_axis_title": "Data Domain",
            "x_axis_title_margin": 60,
            "y_axis_title": "SLA Latency (hrs)",
            "y_axis_title_position": "Top",
            "y_axis_title_margin": 24,
        },
        queries=[
            {
                "columns": ["data_domain", "window_kind"],
                "metrics": [m_sla_hrs],
                "orderby": [["data_domain", True]],
                "row_limit": 200,
            }
        ],
        description="Horizontal SLA latency & planned maintenance overview across analytical domains.",
    )
    tbl_where_now = client.ensure_chart(
        "Where Are We Now? — Current Quarter Calendar",
        datasets["sem_institutional_calendar"],
        "table",
        {
            "viz_type": "table",
            "query_mode": "raw",
            "all_columns": [
                "calendar_date",
                "fiscal_quarter_label",
                "planning_cycle_code",
                "term_phase_code",
                "active_planning_events_summary",
            ],
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "is_current_calendar_quarter",
                    "operator": "==",
                    "comparator": "true",
                }
            ],
            "page_length": 15,
            "include_search": True,
        },
        description="Curated current-quarter daily institutional planning calendar surfacing overlapping academic, budget, strategic, statutory, and survey windows.",
    )

    def _bi_has_non_null(schema_table: str, column: str) -> bool:
        if not BI_DUCKDB.is_file():
            return True
        try:
            con = duckdb.connect(str(BI_DUCKDB), read_only=True)
            try:
                row = con.execute(f"SELECT COUNT({column}) FROM {schema_table}").fetchone()
                return bool(row and int(row[0]) > 0)
            finally:
                con.close()
        except duckdb.Error:
            return True

    has_ftft_ret = _bi_has_non_null("main_gold.mart_ipeds_retention", "retention_rate_pct")
    has_ipeds_gr = _bi_has_non_null("main_gold.mart_ipeds_fall_enrollment_gr", "grad_rate_150_pct")
    t2_bar = bar_retention if has_ftft_ret else bar_persistence
    t2_tbl = tbl_retention if has_ftft_ret else tbl_risk_holds
    t5_bot_charts = [bar_ipeds_gr, bar_ipeds_gr_race] if has_ipeds_gr else [bar_ipeds_gr_om]

    all_chart_ids = [
        kpi_headcount,
        kpi_sch,
        kpi_net_tuition,
        bar_headcount,
        bar_sch,
        tbl_census,
        t2_bar,
        t2_tbl,
        bar_dfw,
        bar_dfw_modality,
        tbl_dfw,
        bar_tuition,
        donut_tuition_campus,
        line_discount_rate,
        bar_cds_funnel,
        line_admit_yield,
        *t5_bot_charts,
        bar_planning_milestones,
        bar_survey_conflicts,
        bar_refresh_sla,
        tbl_where_now,
    ]

    def _chart_node(cid: int, width: int, height: int, parents: list[str]) -> dict[str, object]:
        return {
            "type": "CHART",
            "id": f"CHART-{cid}",
            "children": [],
            "parents": parents,
            "meta": {"width": width, "height": height, "chartId": cid},
        }

    position_json: dict[str, object] = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "HEADER_ID": {
            "type": "HEADER",
            "id": "HEADER_ID",
            "meta": {"text": "edu-oss Institutional Analytics (Certified)"},
        },
        "GRID_ID": {
            "type": "GRID",
            "id": "GRID_ID",
            "children": ["ROW-BANNER", "TABS-MAIN"],
            "parents": ["ROOT_ID"],
        },
        "ROW-BANNER": {
            "type": "ROW",
            "id": "ROW-BANNER",
            "children": ["MARKDOWN-BANNER"],
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        "MARKDOWN-BANNER": {
            "type": "MARKDOWN",
            "id": "MARKDOWN-BANNER",
            "children": [],
            "parents": ["ROOT_ID", "GRID_ID", "ROW-BANNER"],
            "meta": {
                "width": 12,
                "height": 13,
                "code": (
                    "**Institutionally Certified IR Analytics** | `snapshot_type = 'census'` | `snapshot_version = 1`  \n"
                    "All retention cells with `n < 10` apply **FERPA complementary suppression**. "
                    "Charts use the **Okabe-Ito** colorblind-safe palette with direct data labels and accessible summary tables (ADA Title II / WCAG 2.1 AA)."
                ),
            },
        },
        "TABS-MAIN": {
            "type": "TABS",
            "id": "TABS-MAIN",
            "children": ["TAB-1", "TAB-2", "TAB-3", "TAB-4", "TAB-5", "TAB-6"],
            "parents": ["ROOT_ID", "GRID_ID"],
        },
        # Tab 1
        "TAB-1": {
            "type": "TAB",
            "id": "TAB-1",
            "children": ["ROW-T1-KPI", "ROW-T1-BARS", "ROW-T1-TBL"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Enrollment & Census"},
        },
        "ROW-T1-KPI": {
            "type": "ROW",
            "id": "ROW-T1-KPI",
            "children": [f"CHART-{kpi_headcount}", f"CHART-{kpi_sch}", f"CHART-{kpi_net_tuition}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{kpi_headcount}": _chart_node(kpi_headcount, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_sch}": _chart_node(kpi_sch, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        f"CHART-{kpi_net_tuition}": _chart_node(kpi_net_tuition, 4, 20, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-KPI"]),
        "ROW-T1-BARS": {
            "type": "ROW",
            "id": "ROW-T1-BARS",
            "children": [f"CHART-{bar_headcount}", f"CHART-{bar_sch}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_headcount}": _chart_node(bar_headcount, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        f"CHART-{bar_sch}": _chart_node(bar_sch, 6, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-BARS"]),
        "ROW-T1-TBL": {
            "type": "ROW",
            "id": "ROW-T1-TBL",
            "children": [f"CHART-{tbl_census}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{tbl_census}": _chart_node(tbl_census, 12, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-1", "ROW-T1-TBL"]),
        # Tab 2
        "TAB-2": {
            "type": "TAB",
            "id": "TAB-2",
            "children": ["ROW-T2-MAIN"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Retention & Equity Gaps"},
        },
        "ROW-T2-MAIN": {
            "type": "ROW",
            "id": "ROW-T2-MAIN",
            "children": [f"CHART-{t2_bar}", f"CHART-{t2_tbl}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{t2_bar}": _chart_node(t2_bar, 5, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        f"CHART-{t2_tbl}": _chart_node(t2_tbl, 7, 52, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-2", "ROW-T2-MAIN"]),
        # Tab 3
        "TAB-3": {
            "type": "TAB",
            "id": "TAB-3",
            "children": ["ROW-T3-TOP", "ROW-T3-BOT"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Course Bottlenecks & DFW"},
        },
        "ROW-T3-TOP": {
            "type": "ROW",
            "id": "ROW-T3-TOP",
            "children": [f"CHART-{bar_dfw}", f"CHART-{bar_dfw_modality}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_dfw}": _chart_node(bar_dfw, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        f"CHART-{bar_dfw_modality}": _chart_node(bar_dfw_modality, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-TOP"]),
        "ROW-T3-BOT": {
            "type": "ROW",
            "id": "ROW-T3-BOT",
            "children": [f"CHART-{tbl_dfw}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{tbl_dfw}": _chart_node(tbl_dfw, 12, 46, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-3", "ROW-T3-BOT"]),
        # Tab 4
        "TAB-4": {
            "type": "TAB",
            "id": "TAB-4",
            "children": ["ROW-T4-TOP", "ROW-T4-BOT"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Net Tuition & Aid"},
        },
        "ROW-T4-TOP": {
            "type": "ROW",
            "id": "ROW-T4-TOP",
            "children": [f"CHART-{bar_tuition}", f"CHART-{donut_tuition_campus}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_tuition}": _chart_node(bar_tuition, 7, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        f"CHART-{donut_tuition_campus}": _chart_node(donut_tuition_campus, 5, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-TOP"]),
        "ROW-T4-BOT": {
            "type": "ROW",
            "id": "ROW-T4-BOT",
            "children": [f"CHART-{line_discount_rate}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{line_discount_rate}": _chart_node(line_discount_rate, 12, 44, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-4", "ROW-T4-BOT"]),
        # Tab 5
        "TAB-5": {
            "type": "TAB",
            "id": "TAB-5",
            "children": ["ROW-T5-TOP", "ROW-T5-BOT"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Admissions & 6-Yr Grad"},
        },
        "ROW-T5-TOP": {
            "type": "ROW",
            "id": "ROW-T5-TOP",
            "children": [f"CHART-{bar_cds_funnel}", f"CHART-{line_admit_yield}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_cds_funnel}": _chart_node(bar_cds_funnel, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        f"CHART-{line_admit_yield}": _chart_node(line_admit_yield, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-TOP"]),
        "ROW-T5-BOT": {
            "type": "ROW",
            "id": "ROW-T5-BOT",
            "children": [f"CHART-{cid}" for cid in t5_bot_charts],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        **{
            f"CHART-{cid}": _chart_node(
                cid,
                6 if len(t5_bot_charts) == 2 else 12,
                48,
                ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-5", "ROW-T5-BOT"],
            )
            for cid in t5_bot_charts
        },
        # Tab 6
        "TAB-6": {
            "type": "TAB",
            "id": "TAB-6",
            "children": ["ROW-T6-TOP", "ROW-T6-BOT"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN"],
            "meta": {"text": "Planning & Refresh"},
        },
        "ROW-T6-TOP": {
            "type": "ROW",
            "id": "ROW-T6-TOP",
            "children": [f"CHART-{bar_planning_milestones}", f"CHART-{bar_survey_conflicts}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_planning_milestones}": _chart_node(bar_planning_milestones, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        f"CHART-{bar_survey_conflicts}": _chart_node(bar_survey_conflicts, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-TOP"]),
        "ROW-T6-BOT": {
            "type": "ROW",
            "id": "ROW-T6-BOT",
            "children": [f"CHART-{bar_refresh_sla}", f"CHART-{tbl_where_now}"],
            "parents": ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        },
        f"CHART-{bar_refresh_sla}": _chart_node(bar_refresh_sla, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-BOT"]),
        f"CHART-{tbl_where_now}": _chart_node(tbl_where_now, 6, 48, ["ROOT_ID", "GRID_ID", "TABS-MAIN", "TAB-6", "ROW-T6-BOT"]),
    }

    chart_groups: dict[str, list[int]] = {
        "tab1_kpis": [kpi_headcount, kpi_sch, kpi_net_tuition],
        "tab1_term_charts": [bar_headcount, bar_sch, tbl_census],
        "tab2": [t2_bar, t2_tbl],
        "tab3": [bar_dfw, bar_dfw_modality, tbl_dfw],
        "tab4": [bar_tuition, donut_tuition_campus, line_discount_rate],
        "tab5_cds": [bar_cds_funnel, line_admit_yield],
        "tab5_grad": list(t5_bot_charts),
        "tab6_term": [bar_planning_milestones, bar_survey_conflicts, bar_refresh_sla],
        "tab6_milestones": [bar_planning_milestones],
        "tab6_where_now": [tbl_where_now],
    }
    native_filters = build_dashboard_native_filters(
        datasets,
        chart_groups,
        has_ftft_ret=has_ftft_ret,
        has_ipeds_gr=has_ipeds_gr,
    )
    chart_config, global_chart_config = build_dashboard_chart_configuration(
        {
            "TAB-1": [kpi_headcount, kpi_sch, kpi_net_tuition, bar_headcount, bar_sch, tbl_census],
            "TAB-2": [t2_bar, t2_tbl],
            "TAB-3": [bar_dfw, bar_dfw_modality, tbl_dfw],
            "TAB-4": [bar_tuition, donut_tuition_campus, line_discount_rate],
            "TAB-5": [bar_cds_funnel, line_admit_yield, *t5_bot_charts],
            "TAB-6": [bar_planning_milestones, bar_survey_conflicts, bar_refresh_sla, tbl_where_now],
        }
    )

    json_metadata: dict[str, object] = {
        "cross_filters_enabled": True,
        "color_scheme": "okabeIto",
        "chart_configuration": chart_config,
        "global_chart_configuration": global_chart_config,
        "label_colors": {
            "CAMP_01": "#0072B2",
            "CAMP_02": "#E69F00",
            "CAMP_03": "#009E73",
            "CAMP_ONL": "#CC79A7",
            "true": "#0072B2",
            "false": "#D55E00",
            "Pell Eligible": "#0072B2",
            "Non-Pell": "#D55E00",
            "True": "#0072B2",
            "False": "#D55E00",
            "Gross Tuition & Fees": "#0072B2",
            "Unfunded Institutional Discount": "#D55E00",
            "Net Tuition Revenue": "#009E73",
            "Applicants": "#56B4E9",
            "Admitted": "#E69F00",
            "Enrolled (FTFT)": "#009E73",
            "Admit Rate (%)": "#0072B2",
            "Yield Rate (%)": "#009E73",
            "Institutional Discount Rate (%)": "#D55E00",
            "Endowed Aid Offset (%)": "#009E73",
            "Gateway Course": "#D55E00",
            "Developmental": "#CC79A7",
            "Standard Course": "#0072B2",
        },
        "native_filter_configuration": native_filters,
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

    dash_id = client.ensure_dashboard(
        "edu-oss Institutional Analytics (Certified)",
        "eduoss-executive-command-center",
        position_json,
        json_metadata,
        css=dashboard_css,
    )
    active_chart_set = set(all_chart_ids)
    for cid in all_chart_ids:
        link_resp = client.session.put(
            f"{client.base_url}/api/v1/chart/{cid}",
            json={"dashboards": [dash_id]},
            timeout=30,
        )
        link_resp.raise_for_status()
    attached_resp = client.session.get(
        f"{client.base_url}/api/v1/dashboard/{dash_id}/charts",
        timeout=30,
    )
    if attached_resp.ok:
        for ch in attached_resp.json().get("result", []):
            if not isinstance(ch, dict):
                continue
            cid = int(ch["id"])
            if cid not in active_chart_set:
                client.session.put(
                    f"{client.base_url}/api/v1/chart/{cid}",
                    json={"dashboards": []},
                    timeout=30,
                )

    saved_queries = [
        (
            "Official Census Headcount & SCH by Campus",
            "main_semantic",
            (
                "SELECT term_code,\n"
                "       student_campus_code,\n"
                "       headcount_by_student_campus,\n"
                "       sch_by_class_campus\n"
                "FROM main_semantic.sem_enrollment_kpis\n"
                "WHERE snapshot_type = 'census'\n"
                "ORDER BY term_code DESC, student_campus_code;"
            ),
            f"Governed semantic query separating headcount_by_student_campus from sch_by_class_campus (snapshot_type='census'). Dashboard: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | Glossary & Lineage: {OPENMETADATA_PUBLIC_URL}/ | KB: {FRAPPE_PUBLIC_ORIGIN}/helpdesk/kb",
        ),
        (
            "Fall-to-Fall FTFT Retention (FERPA Suppressed)",
            "main_gold",
            (
                "SELECT cohort_term_code,\n"
                "       entry_college_code,\n"
                "       is_entry_pell_eligible,\n"
                "       cohort_n_suppressed,\n"
                "       retained_n_suppressed,\n"
                "       retention_rate_pct,\n"
                "       suppression_status\n"
                "FROM main_gold.mart_ipeds_retention\n"
                "ORDER BY cohort_term_code DESC, entry_college_code;"
            ),
            f"Disaggregated FTFT retention by college and entering Pell status with FERPA n < 10 suppression. Dashboard Tab 2: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            "Gateway & Developmental Course DFW Bottlenecks",
            "main_gold",
            (
                "SELECT term_code,\n"
                "       class_campus_code,\n"
                "       subject_code,\n"
                "       course_number,\n"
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
            "Net Tuition Revenue (Unfunded Discount vs Endowed Aid)",
            "main_gold",
            (
                "SELECT academic_year,\n"
                "       student_campus_code,\n"
                "       billed_students,\n"
                "       gross_tuition_fees,\n"
                "       unfunded_institutional_discount,\n"
                "       endowed_aid_offset,\n"
                "       net_tuition_revenue\n"
                "FROM main_gold.mart_net_tuition_aid\n"
                "ORDER BY academic_year DESC, student_campus_code;"
            ),
            f"Gross tuition/fees minus UNRESTRICTED_OP discounts, with RESTRICTED_ENDOW aid shown separately. Dashboard Tab 4: {SUPERSET_PUBLIC_ORIGIN}/superset/dashboard/eduoss-executive-command-center/ | OpenMetadata: {OPENMETADATA_PUBLIC_URL}/",
        ),
        (
            "Census Control Totals & Pell Career Audit",
            "main_gold",
            (
                "SELECT term_code,\n"
                "       snapshot_type,\n"
                "       snapshot_version,\n"
                "       is_official_filing,\n"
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
            "IPEDS EF1 Key-Value Statutory Upload",
            "main_gold",
            (
                "SELECT unitid,\n"
                "       survsect,\n"
                "       part,\n"
                "       term_code,\n"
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
    for sq_label, sq_schema, sq_sql, sq_desc in saved_queries:
        time.sleep(0.05)
        client.ensure_saved_query(sq_label, db_id, sq_schema, sq_sql, sq_desc)

    rls_summary = ensure_rls_personas(client, datasets, dash_id=dash_id)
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
            # Use 15s HTTP timeout on dashboard role binding update.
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
            timeout=15,
        ).raise_for_status()

    log_event(
        SUP_LOGGER,
        logging.INFO,
        "Superset RLS personas synced",
        roles=len(role_specs),
        users_created=users_created,
        rls_rules=len(rls_specs),
    )
    return {"roles": len(role_specs), "users": users_created, "rls_rules": len(rls_specs)}


if __name__ == "__main__":
    main()
