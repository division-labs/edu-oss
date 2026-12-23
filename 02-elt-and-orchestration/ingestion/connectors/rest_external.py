"""Declarative dlt rest_api connectors for Canvas LMS, Slate CRM, and Workday/Populi (Issue #10 / M0.2.3-03).

Implements `dlt.sources.rest_api.rest_api_source` pipelines landing into `raw_external.*`
(Canvas enrollments & submissions, Slate/Common App prospects & applicants) and `raw_csv.*`
(Workday Student RaaS JSON/REST or Populi/Workday flat-file CSV extracts).

References:
  - Canvas LMS REST API v1 & DAP Query API specs (canvas.instructure.com/doc/api)
  - Technolutions Slate Query Web Service JSON conventions
  - dlt rest_api verified source (dlthub.com/docs/dlt-ecosystem/verified-sources/rest_api)
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl, quote_plus, urlsplit

import dlt
from dlt.sources.filesystem import filesystem, read_csv
from dlt.sources.rest_api import rest_api_source
from dlt.sources.rest_api.typing import ClientConfig, Endpoint, RESTAPIConfig

from ingestion.connectors.router import (
    ConnectorConfig,
    make_duckdb_destination,
    register_campus_connector,
    resolve_dlt_schema_contract,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _get_secret(key: str, default: str = "") -> str:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_secret

    return get_secret(key, default)


def _resolve_destination(config: ConnectorConfig) -> Any:
    if config.ingestion_target == "postgres_ods":
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from runtime_secrets import get_pg_connect_kwargs, get_secret

        kw = get_pg_connect_kwargs()
        host = os.getenv("ODS_POSTGRES_HOST", "").strip() or str(kw["host"])
        port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or str(kw["port"]))
        db = os.getenv("ODS_POSTGRES_DB", "").strip() or str(kw["dbname"])
        user = quote_plus(os.getenv("ODS_POSTGRES_USER", "").strip() or str(kw["user"]))
        pw = quote_plus(get_secret("ODS_POSTGRES_PASSWORD", "") or str(kw["password"]))
        sslmode = str(kw.get("sslmode", "prefer"))
        return dlt.destinations.postgres(f"postgresql://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}")

    return make_duckdb_destination(config.duckdb_path)


def _snake_case_dict(row: Mapping[str, object]) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in row.items():
        clean = re.sub(r"[^a-zA-Z0-9]+", "_", str(k).strip()).strip("_").lower()
        out[clean] = v
    return out


def build_canvas_rest_config(
    base_url: str,
    token: str,
    canvas_mode: str = "rest_v1",
    enrollments_path: str | None = None,
    submissions_path: str | None = None,
) -> RESTAPIConfig:
    """Build declarative `RESTAPIConfig` for Canvas LMS REST v1 or DAP Query API."""
    mode = canvas_mode.strip().lower()
    if mode == "dap":
        enr_path = enrollments_path or "dap/query/canvas/api/v1/enrollments"
        sub_path = submissions_path or "dap/query/canvas/api/v1/submissions"
        data_sel: str | None = "objects"
    else:
        account_id = os.getenv("CANVAS_ACCOUNT_ID", "1").strip() or "1"
        course_id = os.getenv("CANVAS_COURSE_ID", "1").strip() or "1"
        enr_path = enrollments_path or f"accounts/{account_id}/enrollments"
        sub_path = submissions_path or f"courses/{course_id}/students/submissions"
        data_sel = None

    enr_endpoint: dict[str, Any] = {
        "path": enr_path.lstrip("/"),
        "params": {"per_page": 100},
        "incremental": {
            "cursor_path": "updated_at",
            "initial_value": os.getenv("CANVAS_INITIAL_UPDATED_AT", "1970-01-01T00:00:00Z"),
            "start_param": "updated_after",
        },
    }
    sub_endpoint: dict[str, Any] = {
        "path": sub_path.lstrip("/"),
        "params": {"per_page": 100},
        "incremental": {
            "cursor_path": "submitted_at",
            "initial_value": os.getenv("CANVAS_INITIAL_UPDATED_AT", "1970-01-01T00:00:00Z"),
            "start_param": "submitted_since",
        },
    }
    if data_sel is not None:
        enr_endpoint["data_selector"] = data_sel
        sub_endpoint["data_selector"] = data_sel

    return {
        "client": {
            "base_url": base_url.rstrip("/") + "/",
            "auth": {"type": "bearer", "token": token},
            "paginator": {"type": "header_link"},
        },
        "resource_defaults": {
            "write_disposition": "merge",
        },
        "resources": [
            {
                "name": "canvas_enrollments",
                "primary_key": "id",
                "endpoint": cast("Endpoint", enr_endpoint),
            },
            {
                "name": "canvas_submissions",
                "primary_key": ["assignment_id", "sis_user_id", "sis_section_id"],
                "columns": {
                    "attempt": {"data_type": "bigint"},
                    "score": {"data_type": "double"},
                    "grade": {"data_type": "text"},
                    "submission_type": {"data_type": "text"},
                    "submitted_at": {"data_type": "text"},
                    "graded_at": {"data_type": "text"},
                    "grader_id": {"data_type": "bigint"},
                },
                "endpoint": cast("Endpoint", sub_endpoint),
            },
        ],
    }


def run_canvas_connector(
    config: ConnectorConfig,
    base_url: str | None = None,
    token: str | None = None,
) -> dict[str, object]:
    """Extract Canvas LMS enrollments and submissions into `raw_external.*`."""
    from ingestion.connectors.sql_sis import get_source_pacing_config, is_in_peak_blackout_window

    _, _, allow_blackout = get_source_pacing_config()
    in_blackout, active_win = is_in_peak_blackout_window()
    if in_blackout and not allow_blackout:
        return {
            "tables": [],
            "dataset": "raw_external",
            "status": "deferred",
            "reason": "peak_blackout_window",
            "active_window": active_win,
        }
    resolved_url = (base_url or os.getenv("CANVAS_BASE_URL", "")).strip()
    if not resolved_url:
        raise RuntimeError("Missing CANVAS_BASE_URL for Canvas LMS REST connector.")
    resolved_token = token if token is not None else _get_secret("CANVAS_API_TOKEN", "")
    if not resolved_token:
        raise RuntimeError("Missing CANVAS_API_TOKEN (or CANVAS_API_TOKEN_FILE) for Canvas LMS.")

    rest_cfg = build_canvas_rest_config(
        base_url=resolved_url,
        token=resolved_token,
        canvas_mode=os.getenv("CANVAS_MODE", "rest_v1"),
        enrollments_path=os.getenv("CANVAS_ENROLLMENTS_PATH", "").strip() or None,
        submissions_path=os.getenv("CANVAS_SUBMISSIONS_PATH", "").strip() or None,
    )
    from ingestion.connectors.router import reconcile_pending_dlt_packages

    source = rest_api_source(rest_cfg, max_table_nesting=1)
    pipeline = dlt.pipeline(
        pipeline_name=f"campus_canvas_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_external",
    )
    reconcile_pending_dlt_packages(pipeline, write_disposition="merge")
    load_info = pipeline.run(
        source,
        schema_contract=resolve_dlt_schema_contract(),
    )
    return {
        "tables": ["canvas_enrollments", "canvas_submissions"],
        "dataset": "raw_external",
        "load_packages": len(load_info.loads_ids),
    }


def build_slate_rest_config(
    query_url: str,
    username: str = "",
    password: str = "",
    token: str = "",
    data_selector: str = "row",
) -> RESTAPIConfig:
    """Build declarative `RESTAPIConfig` for Technolutions Slate Query Web Service."""
    parsed = urlsplit(query_url.strip())
    clean_path = parsed.path or "/query"
    if "/" in clean_path:
        prefix, leaf = clean_path.rsplit("/", 1)
    else:
        prefix, leaf = "", clean_path
    base_url = f"{parsed.scheme}://{parsed.netloc}{prefix}/" if parsed.scheme and parsed.netloc else (prefix + "/")
    endpoint_path = leaf or "query"
    endpoint_params = dict(parse_qsl(parsed.query, keep_blank_values=True))

    auth: dict[str, Any] | None = None
    if token:
        auth = {"type": "bearer", "token": token}
    elif username:
        auth = {"type": "http_basic", "username": username, "password": password}

    client_cfg: dict[str, Any] = {
        "base_url": base_url,
        "paginator": {"type": "single_page"},
    }
    if auth is not None:
        client_cfg["auth"] = auth

    endpoint_cfg: dict[str, Any] = {
        "path": endpoint_path,
        "data_selector": data_selector,
        "incremental": {
            "cursor_path": "ingested_at",
            "initial_value": os.getenv("SLATE_INITIAL_CURSOR", "1970-01-01T00:00:00Z"),
            "start_param": "dtstart",
        },
    }
    if endpoint_params:
        endpoint_params.pop("dtstart", None)
        if endpoint_params:
            endpoint_cfg["params"] = endpoint_params

    return {
        "client": cast("ClientConfig", client_cfg),
        "resources": [
            {
                "name": "crm_prospects_apps",
                "primary_key": "guid",
                "write_disposition": "merge",
                "columns": {
                    "common_app_id": {"data_type": "text"},
                    "visa_type": {"data_type": "text"},
                    "decision": {"data_type": "text"},
                    "decision_released": {"data_type": "text"},
                    "ceeb_code": {"data_type": "text"},
                    "hs_gpa": {"data_type": "double"},
                    "sat_composite": {"data_type": "bigint"},
                    "act_composite": {"data_type": "bigint"},
                },
                "endpoint": cast("Endpoint", endpoint_cfg),
            }
        ],
    }


def run_slate_connector(
    config: ConnectorConfig,
    query_url: str | None = None,
) -> dict[str, object]:
    """Extract Technolutions Slate Query JSON rows into `raw_external.crm_prospects_apps`."""
    from ingestion.connectors.sql_sis import get_source_pacing_config, is_in_peak_blackout_window

    _, _, allow_blackout = get_source_pacing_config()
    in_blackout, active_win = is_in_peak_blackout_window()
    if in_blackout and not allow_blackout:
        return {
            "tables": [],
            "dataset": "raw_external",
            "status": "deferred",
            "reason": "peak_blackout_window",
            "active_window": active_win,
        }
    resolved_url = (query_url or os.getenv("SLATE_QUERY_URL", "")).strip()
    if not resolved_url:
        raise RuntimeError("Missing SLATE_QUERY_URL for Slate CRM Query Web Service connector.")

    rest_cfg = build_slate_rest_config(
        query_url=resolved_url,
        username=os.getenv("SLATE_USERNAME", "").strip(),
        password=_get_secret("SLATE_PASSWORD", ""),
        token=_get_secret("SLATE_API_TOKEN", ""),
        data_selector=os.getenv("SLATE_DATA_SELECTOR", "row").strip() or "row",
    )
    from ingestion.connectors.router import reconcile_pending_dlt_packages

    source = rest_api_source(rest_cfg, max_table_nesting=1)
    pipeline = dlt.pipeline(
        pipeline_name=f"campus_slate_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_external",
    )
    reconcile_pending_dlt_packages(pipeline, write_disposition="merge")
    load_info = pipeline.run(
        source,
        schema_contract=resolve_dlt_schema_contract(),
    )
    return {
        "tables": ["crm_prospects_apps"],
        "dataset": "raw_external",
        "load_packages": len(load_info.loads_ids),
    }


def build_workday_raas_config(
    base_url: str,
    resource_paths: Mapping[str, str],
    username: str = "",
    password: str = "",
    token: str = "",
    data_selector: str = "Report_Entry",
) -> RESTAPIConfig:
    """Build declarative `RESTAPIConfig` for Workday Student RaaS JSON feeds."""
    auth: dict[str, Any] | None = None
    if token:
        auth = {"type": "bearer", "token": token}
    elif username:
        auth = {"type": "http_basic", "username": username, "password": password}

    client_cfg: dict[str, Any] = {
        "base_url": base_url.rstrip("/") + "/",
        "paginator": {"type": "single_page"},
    }
    if auth is not None:
        client_cfg["auth"] = auth

    resources: list[Any] = []
    for tbl_name, path in resource_paths.items():
        resources.append(
            {
                "name": tbl_name,
                "write_disposition": "replace",
                "endpoint": {
                    "path": path.lstrip("/"),
                    "data_selector": data_selector,
                },
            }
        )
    return {
        "client": cast("ClientConfig", client_cfg),
        "resources": resources,
    }


def run_csv_sis_connector(
    config: ConnectorConfig,
    csv_dir: Path | None = None,
    raas_base_url: str | None = None,
    raas_resources: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Load Workday Student RaaS JSON or Populi/Workday flat-file CSV extracts into `raw_csv.*`."""
    resolved_raas = (raas_base_url or os.getenv("WORKDAY_RAAS_BASE_URL", "")).strip()
    resolved_csv = csv_dir or (
        Path(os.getenv("CAMPUS_CSV_DIR", "")).expanduser()
        if os.getenv("CAMPUS_CSV_DIR", "").strip()
        else None
    )

    if not resolved_raas and resolved_csv is None:
        raise RuntimeError(
            "Missing CSV/RaaS source for SOURCE_ERP='csv': set CAMPUS_CSV_DIR "
            "(Populi/Workday CSV folder) or WORKDAY_RAAS_BASE_URL."
        )

    from ingestion.connectors.router import reconcile_pending_dlt_packages

    pipeline = dlt.pipeline(
        pipeline_name=f"campus_csv_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_csv",
    )
    reconcile_pending_dlt_packages(pipeline, write_disposition="replace")

    loaded_tables: list[str] = []
    if resolved_raas:
        if raas_resources is None:
            raw_map = os.getenv(
                "WORKDAY_RAAS_RESOURCES",
                "students=students?format=json,enrollments=enrollments?format=json",
            )
            parsed_map = {
                pair.split("=", 1)[0].strip(): pair.split("=", 1)[1].strip()
                for pair in raw_map.split(",")
                if "=" in pair
            }
        else:
            parsed_map = dict(raas_resources)
        rest_cfg = build_workday_raas_config(
            base_url=resolved_raas,
            resource_paths=parsed_map,
            username=os.getenv("WORKDAY_RAAS_USER", "").strip(),
            password=_get_secret("WORKDAY_RAAS_PASSWORD", ""),
            token=_get_secret("WORKDAY_RAAS_TOKEN", ""),
            data_selector=os.getenv("WORKDAY_RAAS_SELECTOR", "Report_Entry").strip() or "Report_Entry",
        )
        source = rest_api_source(rest_cfg, max_table_nesting=1)
        pipeline.run(
            source,
            schema_contract=resolve_dlt_schema_contract(),
        )
        loaded_tables.extend(parsed_map.keys())

    if resolved_csv is not None:
        csv_files = sorted(resolved_csv.glob("*.csv"))
        if not csv_files and not loaded_tables:
            raise RuntimeError(f"No .csv files found in CAMPUS_CSV_DIR={str(resolved_csv)!r}.")
        resources = []
        for csv_path in csv_files:
            tbl_name = re.sub(r"[^a-zA-Z0-9]+", "_", csv_path.stem.strip()).strip("_").lower()
            reader = (
                filesystem(bucket_url=csv_path.parent.resolve().as_uri(), file_glob=csv_path.name)
                | read_csv()
            ).with_name(tbl_name)
            reader.apply_hints(write_disposition="replace")
            reader.add_map(_snake_case_dict)
            resources.append(reader)
            loaded_tables.append(tbl_name)
        if resources:
            pipeline.run(
                resources,
                schema_contract=resolve_dlt_schema_contract(),
            )

    return {
        "tables": loaded_tables,
        "dataset": "raw_csv",
        "destination": config.ingestion_target,
        "ods_synced": False,
    }


def register_csv_connector() -> None:
    """Register the Workday RaaS / Populi CSV connector on the campus router."""
    register_campus_connector("csv", run_csv_sis_connector)
