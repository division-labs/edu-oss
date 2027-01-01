"""Authenticated Apache Superset v1 REST API client for idempotent BI provisioning."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from eduoss.core.clients import login_superset


class SupersetClient:
    """Minimal authenticated client for the Apache Superset v1 REST API."""

    def __init__(self, base_url: str, username: str, password: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        token = login_superset(
            self.base_url,
            username,
            password,
            session=self.session,
            timeout=30,
            raise_for_status=True,
        )
        self.session.headers.update({"Authorization": f"Bearer {token}"})
        csrf_resp = self.session.get(
            f"{self.base_url}/api/v1/security/csrf_token/",
            timeout=30,
        )
        csrf_resp.raise_for_status()
        self.session.headers.update({"X-CSRFToken": csrf_resp.json()["result"]})

    def ensure_database(self, name: str, sqlalchemy_uri: str) -> int:
        r = self.session.get(
            f"{self.base_url}/api/v1/database/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        r.raise_for_status()
        for item in r.json().get("result", []):
            if item.get("database_name") == name:
                return int(item["id"])
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/database/",
            json={
                "database_name": name,
                "sqlalchemy_uri": sqlalchemy_uri,
                "expose_in_sqllab": True,
                "allow_run_async": False,
                "allow_dml": False,
                "allow_ctas": False,
                "allow_cvas": False,
                "extra": json.dumps({"engine_params": {"connect_args": {"read_only": True}}}),
            },
            timeout=30,
        )
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])

    def ensure_dataset(self, database_id: int, schema: str, table_name: str) -> int:
        r = self.session.get(
            f"{self.base_url}/api/v1/dataset/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        r.raise_for_status()
        for item in r.json().get("result", []):
            item_db = item.get("database")
            item_db_id = int(item_db["id"]) if isinstance(item_db, dict) and item_db.get("id") is not None else None
            if (
                item.get("table_name") == table_name
                and item.get("schema") == schema
                and (item_db_id is None or item_db_id == database_id)
            ):
                return int(item["id"])
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/dataset/",
            json={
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
        if queries is None:
            all_cols = params.get("all_columns", [])
            queries = [{"columns": all_cols, "row_limit": 1000}]
        query_context = {
            "datasource": {"id": datasource_id, "type": "table"},
            "force": False,
            "queries": queries,
            "form_data": {
                **params,
                "datasource": f"{datasource_id}__table",
                "viz_type": viz_type,
            },
            "result_format": "json",
            "result_type": "full",
        }
        payload = {
            "slice_name": slice_name,
            "description": description,
            "datasource_id": datasource_id,
            "datasource_type": "table",
            "viz_type": viz_type,
            "params": json.dumps(params),
            "query_context": json.dumps(query_context),
        }
        time.sleep(0.12)
        r = self.session.get(
            f"{self.base_url}/api/v1/chart/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        r.raise_for_status()
        for item in r.json().get("result", []):
            if item.get("slice_name") == slice_name:
                chart_id = int(item["id"])
                upd_resp = self.session.put(
                    f"{self.base_url}/api/v1/chart/{chart_id}",
                    json=payload,
                    timeout=30,
                )
                upd_resp.raise_for_status()
                return chart_id
        create_resp = self.session.post(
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
        from eduoss.contracts.governance import resolve_domain_owner

        certified_by = resolve_domain_owner("sem_enrollment_kpis") or "admin"
        payload = {
            "dashboard_title": title,
            "slug": slug,
            "published": True,
            "certified_by": certified_by,
            "certification_details": "Institutionally Certified | snapshot_type = 'census' | snapshot_version = 1",
            "position_json": json.dumps(position_json),
            "json_metadata": json.dumps(json_metadata),
            "css": css,
        }
        r = self.session.get(
            f"{self.base_url}/api/v1/dashboard/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        r.raise_for_status()
        for item in r.json().get("result", []):
            if item.get("slug") == slug or item.get("dashboard_title") == title:
                dash_id = int(item["id"])
                upd_resp = self.session.put(
                    f"{self.base_url}/api/v1/dashboard/{dash_id}",
                    json=payload,
                    timeout=30,
                )
                upd_resp.raise_for_status()
                return dash_id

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
        payload = {
            "label": label,
            "db_id": db_id,
            "schema": schema,
            "sql": sql,
            "description": description,
        }
        time.sleep(0.12)
        r = self.session.get(
            f"{self.base_url}/api/v1/saved_query/",
            params={"q": "(page_size:200)"},
            timeout=30,
        )
        r.raise_for_status()
        for item in r.json().get("result", []):
            if item.get("label") == label:
                sq_id = int(item["id"])
                upd_resp = self.session.put(
                    f"{self.base_url}/api/v1/saved_query/{sq_id}",
                    json=payload,
                    timeout=30,
                )
                upd_resp.raise_for_status()
                return sq_id
        create_resp = self.session.post(
            f"{self.base_url}/api/v1/saved_query/",
            json=payload,
            timeout=30,
        )
        create_resp.raise_for_status()
        return int(create_resp.json()["id"])
