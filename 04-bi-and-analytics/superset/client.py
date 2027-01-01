"""Authenticated Apache Superset v1 REST API client for idempotent BI provisioning."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.core.clients import login_superset


class SupersetClient:
    """Minimal authenticated client for the Apache Superset v1 REST API."""

    def __init__(self, base_url: str, username: str, password: str) -> None:
        """Authenticate against Superset and bind JWT and CSRF headers on a session.

        Args:
            base_url: Base HTTP URL of the Apache Superset instance.
            username: Superset administrator username for REST authentication.
            password: Password corresponding to ``username``.
        """
        # Normalize base URL and open a persistent session for JWT/cookie reuse.
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        # Acquire Bearer access token via shared Superset login helper.
        token = login_superset(
            self.base_url,
            username,
            password,
            # Keep generous timeout for first-boot Superset worker warm-up.
            session=self.session,
            timeout=30,
            raise_for_status=True,
        )
        # Attach Bearer JWT and request a CSRF token required for mutating calls.
        self.session.headers.update({"Authorization": f"Bearer {token}"})
        csrf_resp = self.session.get(
            f"{self.base_url}/api/v1/security/csrf_token/",
            timeout=30,
        )
        # Validate CSRF retrieval and bind the token header for all subsequent writes.
        csrf_resp.raise_for_status()
        self.session.headers.update({"X-CSRFToken": csrf_resp.json()["result"]})

    def ensure_database(self, name: str, sqlalchemy_uri: str) -> int:
        """Create or retrieve a read-only Superset DuckDB database connection.

        Args:
            name: Logical Superset database display name.
            sqlalchemy_uri: SQLAlchemy connection URI pointing to the DuckDB file.

        Returns:
            Numeric Superset database ID.
        """
        # Check existing Superset databases so repeated bootstrap runs stay idempotent.
        r = self.session.get(
            f"{self.base_url}/api/v1/database/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        # Fail fast if the database listing endpoint rejects authentication or errors.
        r.raise_for_status()
        # Return existing database ID immediately when the target name is already registered.
        for item in r.json().get("result", []):
            if item.get("database_name") == name:
                return int(item["id"])
        # Register new read-only DuckDB connection with DML, CTAS, and CVAS disabled.
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/database/",
            json={
                # Bind logical database name, DuckDB SQLAlchemy URI, and SQL Lab visibility.
                "database_name": name,
                "sqlalchemy_uri": sqlalchemy_uri,
                "expose_in_sqllab": True,
                # Disable async execution and all write/DDL operations in SQL Lab.
                "allow_run_async": False,
                "allow_dml": False,
                "allow_ctas": False,
                "allow_cvas": False,
                # Enforce DuckDB read_only mode at the SQLAlchemy driver layer.
                "extra": json.dumps({"engine_params": {"connect_args": {"read_only": True}}}),
            },
            timeout=30,
        )
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])

    def ensure_dataset(self, database_id: int, schema: str, table_name: str) -> int:
        """Create or retrieve a Superset physical dataset for ``schema.table_name``.

        Args:
            database_id: Numeric Superset database ID owning the table.
            schema: DuckDB schema name containing the table.
            table_name: Physical DuckDB table or view name.

        Returns:
            Numeric Superset dataset ID.
        """
        # List registered datasets to locate an existing matching database/schema/table.
        r = self.session.get(
            f"{self.base_url}/api/v1/dataset/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        # Verify dataset listing succeeded before scanning returned items.
        r.raise_for_status()
        # Match by table, schema, and database ID so BI and Analyst tables never collide.
        for item in r.json().get("result", []):
            item_db = item.get("database")
            item_db_id = int(item_db["id"]) if isinstance(item_db, dict) and item_db.get("id") is not None else None
            if (
                # Require exact table and schema names plus matching owning database ID.
                item.get("table_name") == table_name
                and item.get("schema") == schema
                and (item_db_id is None or item_db_id == database_id)
            ):
                # Reuse existing Superset dataset ID to keep chart references intact.
                return int(item["id"])
        # Register the dataset against the target Superset database when absent.
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/dataset/",
            # Specify owning database ID, DuckDB schema, and physical table name.
            json={
                "database": database_id,
                "schema": schema,
                "table_name": table_name,
            },
            # Enforce standard REST timeout for dataset metadata creation.
            timeout=30,
        )
        # Confirm creation succeeded and return the newly assigned dataset ID.
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])

    def sync_dataset_column_descriptions(
        self,
        dataset_id: int,
        descriptions: dict[str, str],
    ) -> int:
        """Populate Superset dataset column descriptions from the governance catalog.

        Args:
            dataset_id: Numeric Superset dataset ID to update.
            descriptions: Mapping of lowercase column names to steward descriptions.

        Returns:
            Count of dataset columns whose description was updated.
        """
        # Skip API round-trips when no governance column descriptions were loaded.
        if not descriptions:
            return 0
        # Fetch full dataset column metadata before issuing a partial PUT update.
        detail_resp = self.session.get(
            f"{self.base_url}/api/v1/dataset/{dataset_id}",
            timeout=30,
        )
        # Abort gracefully if the dataset exposes no columns in Superset metadata.
        detail_resp.raise_for_status()
        raw_cols = (detail_resp.json().get("result") or {}).get("columns") or []
        if not raw_cols:
            return 0

        # Whitelist Superset PUT-accepted column attributes to avoid schema validation errors.
        allowed_fields = (
            # Retain column identity and declared database/Superset data types.
            "id",
            "column_name",
            "type",
            "advanced_data_type",
            # Preserve verbose display metadata and calculated expression attributes.
            "verbose_name",
            "description",
            "expression",
            "extra",
            # Preserve Superset filter, groupby, active, and datetime flags.
            "filterable",
            "groupby",
            "is_active",
            "is_dttm",
            # Preserve custom date formatting and stable column UUIDs.
            "python_date_format",
            "uuid",
        )
        # Merge canonical catalog descriptions only where Superset text differs.
        updated_cols: list[dict[str, Any]] = []
        changed = 0
        for col in raw_cols:
            # Ignore malformed non-dict column entries without a column_name.
            if not isinstance(col, dict) or not col.get("column_name"):
                continue
            # Copy writable column fields and overlay matching governance description.
            item: dict[str, Any] = {k: col[k] for k in allowed_fields if k in col and col[k] is not None}
            cname = str(col["column_name"])
            gov_desc = descriptions.get(cname.lower())
            if gov_desc and str(col.get("description") or "").strip() != gov_desc:
                # Track mutation count so unchanged datasets avoid redundant PUT writes.
                item["description"] = gov_desc
                changed += 1
            updated_cols.append(item)

        # Persist updated column tooltips only when at least one description changed.
        if changed > 0:
            # Push the full column array because Superset PUT replaces dataset columns.
            put_resp = self.session.put(
                f"{self.base_url}/api/v1/dataset/{dataset_id}",
                json={"columns": updated_cols},
                timeout=30,
            )
            # Verify Superset accepted the updated column metadata payload.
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
        """Create or update a Superset chart and its serialized ``query_context``.

        Args:
            slice_name: Unique chart title used for idempotent lookup and upsert.
            datasource_id: Numeric Superset dataset ID backing the chart.
            viz_type: Superset visualization plugin identifier.
            params: Visualization ``form_data`` configuration dictionary.
            queries: Optional explicit query list for Superset's ``query_context``.
            description: Optional explanatory subtitle rendered on the chart.

        Returns:
            Numeric Superset chart (slice) ID.
        """
        # Default query_context to selecting all configured table columns when omitted.
        if queries is None:
            all_cols = params.get("all_columns", [])
            queries = [{"columns": all_cols, "row_limit": 1000}]
        # Build full Superset v1 query_context so dashboard cache warm-up works immediately.
        query_context = {
            "datasource": {"id": datasource_id, "type": "table"},
            "force": False,
            "queries": queries,
            # Embed datasource reference and viz_type into nested form_data payload.
            "form_data": {
                **params,
                "datasource": f"{datasource_id}__table",
                "viz_type": viz_type,
            },
            # Request full JSON results compatible with Superset chart data APIs.
            "result_format": "json",
            "result_type": "full",
        }
        # Assemble serialized chart payload accepted by Superset POST/PUT chart endpoints.
        payload = {
            "slice_name": slice_name,
            "description": description,
            "datasource_id": datasource_id,
            # Serialize visualization params and query_context as JSON strings.
            "datasource_type": "table",
            "viz_type": viz_type,
            "params": json.dumps(params),
            "query_context": json.dumps(query_context),
        }
        # Throttle chart API bursts slightly to avoid SQLite metadata lock contention.
        time.sleep(0.12)
        # Fetch existing charts so matching slice_names update in place.
        r = self.session.get(
            f"{self.base_url}/api/v1/chart/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        # Ensure chart catalog request succeeded before checking for existing slice_name.
        r.raise_for_status()
        # Update existing chart in place when a chart with the same slice_name exists.
        for item in r.json().get("result", []):
            if item.get("slice_name") == slice_name:
                chart_id = int(item["id"])
                # Issue PUT against existing slice ID to preserve dashboard chart bindings.
                upd_resp = self.session.put(
                    f"{self.base_url}/api/v1/chart/{chart_id}",
                    json=payload,
                    timeout=30,
                )
                # Verify HTTP 2xx and return the preserved numeric chart ID.
                upd_resp.raise_for_status()
                return chart_id
        # Create a brand-new chart when no prior slice matched slice_name.
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/chart/",
            json=payload,
            timeout=30,
        )
        # Validate chart creation and return the assigned numeric slice ID.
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
        """Create or update a certified Superset dashboard layout and metadata.

        Args:
            title: Display title of the Superset dashboard.
            slug: Stable URL slug used for deep links and idempotent lookup.
            position_json: Grid layout component tree defining tabs, rows, and charts.
            json_metadata: Native filter, cross-filter, and refresh configuration dict.
            css: Optional custom CSS stylesheet injected into the dashboard.

        Returns:
            Numeric Superset dashboard ID.
        """
        from eduoss.contracts.governance import resolve_domain_owner

        certified_by = resolve_domain_owner("sem_enrollment_kpis") or "admin"
        # Stamp official IR_Director certification badge and census snapshot governance metadata.
        payload = {
            "dashboard_title": title,
            "slug": slug,
            "published": True,
            # Attach certification attribution and serialized layout/metadata blobs.
            "certified_by": certified_by,
            "certification_details": "Institutionally Certified | snapshot_type = 'census' | snapshot_version = 1",
            "position_json": json.dumps(position_json),
            # Serialize native filter metadata and attach optional custom dashboard CSS.
            "json_metadata": json.dumps(json_metadata),
            "css": css,
        }
        # Query existing dashboards to update in place by slug or title.
        r = self.session.get(
            f"{self.base_url}/api/v1/dashboard/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        # Confirm dashboard listing succeeded before scanning for slug or title matches.
        r.raise_for_status()
        # Reuse existing dashboard ID so bookmarks and RBAC links stay stable across runs.
        for item in r.json().get("result", []):
            if item.get("slug") == slug or item.get("dashboard_title") == title:
                dash_id = int(item["id"])
                # Update dashboard layout, native filters, and CSS in place.
                upd_resp = self.session.put(
                    f"{self.base_url}/api/v1/dashboard/{dash_id}",
                    json=payload,
                    timeout=30,
                )
                # Verify HTTP 2xx and return the preserved numeric dashboard ID.
                upd_resp.raise_for_status()
                return dash_id

        # Create the certified dashboard when no matching slug or title exists yet.
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/dashboard/",
            json=payload,
            timeout=30,
        )
        # Confirm dashboard creation and return the assigned numeric dashboard ID.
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
        """Create or update a SQL Lab Saved Query by exact label.

        Args:
            label: Unique display label for the saved query in SQL Lab.
            db_id: Numeric Superset database ID against which the query runs.
            schema: Default schema selected in SQL Lab when opening the query.
            sql: SQL statement body to store.
            description: Explanatory description shown in SQL Lab and audit logs.

        Returns:
            Numeric Superset saved query ID.
        """
        # Assemble SQL Lab saved_query payload bound to the target database and schema.
        payload = {
            "label": label,
            "db_id": db_id,
            "schema": schema,
            # Store executable DuckDB SQL text alongside steward-facing description.
            "sql": sql,
            "description": description,
        }
        # Pace saved query API requests slightly and search for an existing label match.
        time.sleep(0.12)
        # Fetch saved queries to detect whether this label is already registered.
        r = self.session.get(
            f"{self.base_url}/api/v1/saved_query/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        # Verify saved query listing succeeded before checking for exact label match.
        r.raise_for_status()
        # Update existing saved query in place so deep links using savedQueryId stay valid.
        for item in r.json().get("result", []):
            if item.get("label") == label:
                sq_id = int(item["id"])
                # Overwrite SQL text and metadata on the existing saved query ID.
                upd_resp = self.session.put(
                    f"{self.base_url}/api/v1/saved_query/{sq_id}",
                    json=payload,
                    timeout=30,
                )
                # Confirm update succeeded and return the preserved saved query ID.
                upd_resp.raise_for_status()
                return sq_id
        # Insert a new SQL Lab saved query when no prior entry matched label.
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/saved_query/",
            json=payload,
            timeout=30,
        )
        # Validate creation response and return the new saved query ID.
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])
