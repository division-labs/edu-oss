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
    """Resolve an external REST connector credential via ``runtime_secrets.get_secret``.

    Args:
        key: Environment variable or Docker secret base key name.
        default: Fallback string returned if secret is unset.

    Returns:
        Resolved secret string value.
    """
    # Ensure `scripts/` is on `sys.path` when connector runs directly or via tests.
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    # Delegate `_FILE` vs env lookup to shared `scripts/runtime_secrets.py`.
    from runtime_secrets import get_secret

    return get_secret(key, default)


def _resolve_destination(config: ConnectorConfig) -> Any:
    """Resolve the ``dlt`` destination (Server 1 Postgres ODS or Server 2 DuckDB).

    Args:
        config: Active ``ConnectorConfig`` specifying target and DuckDB path.

    Returns:
        Configured ``dlt`` destination object.
    """
    if config.ingestion_target == "postgres_ods":
        # Add `scripts/` so `runtime_secrets` resolves ODS/SIS Postgres credentials.
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from runtime_secrets import get_pg_connect_kwargs, get_secret

        # Inherit base SIS Postgres settings and layer `ODS_POSTGRES_*` overrides.
        kw = get_pg_connect_kwargs()
        host = os.getenv("ODS_POSTGRES_HOST", "").strip() or str(kw["host"])
        port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or str(kw["port"]))
        db = os.getenv("ODS_POSTGRES_DB", "").strip() or str(kw["dbname"])
        # URL-encode credentials so special characters never break the Postgres DSN.
        user = quote_plus(os.getenv("ODS_POSTGRES_USER", "").strip() or str(kw["user"]))
        pw = quote_plus(get_secret("ODS_POSTGRES_PASSWORD", "") or str(kw["password"]))
        # Preserve configured TLS `sslmode` when constructing the dlt Postgres URI.
        sslmode = str(kw.get("sslmode", "prefer"))
        return dlt.destinations.postgres(f"postgresql://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}")

    # Default target lands directly in Server 2 DuckDB.
    return make_duckdb_destination(config.duckdb_path)


def _snake_case_dict(row: Mapping[str, object]) -> dict[str, object]:
    """Normalize arbitrary CSV/JSON column headers to lowercase ``snake_case``.

    Args:
        row: Input record mapping emitted by ``read_csv()``.

    Returns:
        Dictionary with sanitized lowercase underscore keys.
    """
    out: dict[str, object] = {}
    for k, v in row.items():
        # Collapse punctuation/whitespace runs to underscores for stable SQL identifiers.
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
    """Build declarative ``RESTAPIConfig`` for Canvas LMS REST v1 or DAP Query API.

    Args:
        base_url: Canvas LMS or DAP API base URL.
        token: Bearer API access token for Canvas REST/DAP authentication.
        canvas_mode: Either ``"rest_v1"`` (default Link-header REST endpoints) or
            ``"dap"`` (Instructure Data Access Platform Query API).
        enrollments_path: Optional endpoint path override for enrollments.
        submissions_path: Optional endpoint path override for submissions.

    Returns:
        ``RESTAPIConfig`` dictionary consumable by ``dlt.sources.rest_api.rest_api_source``.
    """
    mode = canvas_mode.strip().lower()
    if mode == "dap":
        # DAP wraps response records inside an `objects` JSON envelope key.
        enr_path = enrollments_path or "dap/query/canvas/api/v1/enrollments"
        sub_path = submissions_path or "dap/query/canvas/api/v1/submissions"
        data_sel: str | None = "objects"
    else:
        # Standard Canvas REST v1 returns top-level JSON arrays scoped to account/course.
        account_id = os.getenv("CANVAS_ACCOUNT_ID", "1").strip() or "1"
        course_id = os.getenv("CANVAS_COURSE_ID", "1").strip() or "1"
        # Build default account enrollments and course submissions REST endpoints.
        enr_path = enrollments_path or f"accounts/{account_id}/enrollments"
        sub_path = submissions_path or f"courses/{course_id}/students/submissions"
        data_sel = None

    # Configure incremental `updated_after` cursor for Canvas enrollments.
    enr_endpoint: dict[str, Any] = {
        "path": enr_path.lstrip("/"),
        "params": {"per_page": 100},
        # Track `updated_at` high-watermark so re-runs only pull modified enrollments.
        "incremental": {
            "cursor_path": "updated_at",
            "initial_value": os.getenv("CANVAS_INITIAL_UPDATED_AT", "1970-01-01T00:00:00Z"),
            "start_param": "updated_after",
        },
    }
    # Configure incremental `submitted_since` cursor for Canvas student submissions.
    sub_endpoint: dict[str, Any] = {
        "path": sub_path.lstrip("/"),
        "params": {"per_page": 100},
        # Track `submitted_at` timestamp for incremental submission delta loads.
        "incremental": {
            "cursor_path": "submitted_at",
            "initial_value": os.getenv("CANVAS_INITIAL_UPDATED_AT", "1970-01-01T00:00:00Z"),
            "start_param": "submitted_since",
        },
    }
    # Attach JSON selector (`objects`) only when using Instructure DAP mode.
    if data_sel is not None:
        enr_endpoint["data_selector"] = data_sel
        sub_endpoint["data_selector"] = data_sel

    # Assemble Canvas REST client configuration shared across enrollments & submissions.
    return {
        "client": {
            "base_url": base_url.rstrip("/") + "/",
            "auth": {"type": "bearer", "token": token},
            # Canvas paginates via RFC 8288 `Link: <...>; rel="next"` response headers.
            "paginator": {"type": "header_link"},
        },
        # Merge incrementally across both enrollments and submissions by default.
        "resource_defaults": {
            "write_disposition": "merge",
        },
        "resources": [
            {
                # Canvas enrollments upsert on numeric Canvas enrollment `id`.
                "name": "canvas_enrollments",
                "primary_key": "id",
                "endpoint": cast("Endpoint", enr_endpoint),
            },
            {
                # Pin numeric/text types so unsubmitted/NULL submissions keep stable schemas.
                "name": "canvas_submissions",
                # Composite PK identifies one student's submission per assignment + section.
                "primary_key": ["assignment_id", "sis_user_id", "sis_section_id"],
                "columns": {
                    # Explicit integer/float/text types prevent NULL-only columns from drifting.
                    "attempt": {"data_type": "bigint"},
                    "score": {"data_type": "double"},
                    "grade": {"data_type": "text"},
                    # Keep submission timestamps and grader IDs explicitly typed.
                    "submission_type": {"data_type": "text"},
                    "submitted_at": {"data_type": "text"},
                    "graded_at": {"data_type": "text"},
                    "grader_id": {"data_type": "bigint"},
                },
                # Bind incremental Canvas submissions endpoint definition for dlt rest_api.
                "endpoint": cast("Endpoint", sub_endpoint),
            },
        ],
    }


def run_canvas_connector(
    config: ConnectorConfig,
    base_url: str | None = None,
    token: str | None = None,
) -> dict[str, object]:
    """Extract Canvas LMS enrollments and submissions into ``raw_external.*``.

    Args:
        config: Active ``ConnectorConfig`` specifying target and DuckDB path.
        base_url: Optional Canvas base URL override (defaults to ``CANVAS_BASE_URL``).
        token: Optional Canvas API token override (defaults to ``CANVAS_API_TOKEN``).

    Returns:
        Dictionary summarizing loaded tables, dataset, and load-package count
        (or ``status="deferred"`` during peak blackout windows).

    Raises:
        RuntimeError: If ``CANVAS_BASE_URL`` or ``CANVAS_API_TOKEN`` is missing.
    """
    from ingestion.connectors.sql_sis import get_source_pacing_config, is_in_peak_blackout_window

    # Defer Canvas REST extraction during configured peak registration blackout windows.
    _, _, allow_blackout = get_source_pacing_config()
    in_blackout, active_win = is_in_peak_blackout_window()
    if in_blackout and not allow_blackout:
        # Return structured deferral status without touching Canvas APIs.
        return {
            "tables": [],
            "dataset": "raw_external",
            "status": "deferred",
            # Surface active blackout window label for operator auditability.
            "reason": "peak_blackout_window",
            "active_window": active_win,
        }
    # Resolve Canvas base URL and bearer token from explicit args or env/secrets.
    resolved_url = (base_url or os.getenv("CANVAS_BASE_URL", "")).strip()
    if not resolved_url:
        raise RuntimeError("Missing CANVAS_BASE_URL for Canvas LMS REST connector.")
    # Resolve bearer token from Docker/systemd `_FILE` secret or env var.
    resolved_token = token if token is not None else _get_secret("CANVAS_API_TOKEN", "")
    if not resolved_token:
        raise RuntimeError("Missing CANVAS_API_TOKEN (or CANVAS_API_TOKEN_FILE) for Canvas LMS.")

    # Build declarative Canvas REST/DAP config from active environment overrides.
    rest_cfg = build_canvas_rest_config(
        base_url=resolved_url,
        token=resolved_token,
        # Allow switching between Canvas REST v1 and Instructure DAP via env vars.
        canvas_mode=os.getenv("CANVAS_MODE", "rest_v1"),
        enrollments_path=os.getenv("CANVAS_ENROLLMENTS_PATH", "").strip() or None,
        submissions_path=os.getenv("CANVAS_SUBMISSIONS_PATH", "").strip() or None,
    )
    # `max_table_nesting=1` flattens nested `grades` structs while avoiding deep child tables.
    from ingestion.connectors.router import reconcile_pending_dlt_packages

    source = rest_api_source(rest_cfg, max_table_nesting=1)
    # Initialize dlt pipeline targeting `raw_external` on DuckDB or Postgres ODS.
    pipeline = dlt.pipeline(
        pipeline_name=f"campus_canvas_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_external",
    )
    # Apply `schema_contract` before loading into DuckDB or Postgres ODS.
    reconcile_pending_dlt_packages(pipeline, write_disposition="merge")
    load_info = pipeline.run(
        source,
        schema_contract=resolve_dlt_schema_contract(),
    )
    # Return dataset summary and committed dlt load package count.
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
    """Build declarative ``RESTAPIConfig`` for Technolutions Slate Query Web Service.

    Args:
        query_url: Full Slate Query Web Service endpoint URL (may include query params).
        username: Optional Slate HTTP Basic username.
        password: Optional Slate HTTP Basic password.
        token: Optional Bearer token (takes precedence over HTTP Basic auth).
        data_selector: JSON key wrapping returned applicant rows (defaults to ``"row"``).

    Returns:
        ``RESTAPIConfig`` dictionary consumable by ``dlt.sources.rest_api.rest_api_source``.
    """
    # Split full Slate query URL into `base_url` + leaf `endpoint_path` + query params.
    parsed = urlsplit(query_url.strip())
    clean_path = parsed.path or "/query"
    # Separate parent directory prefix from the leaf endpoint segment for dlt.
    if "/" in clean_path:
        prefix, leaf = clean_path.rsplit("/", 1)
    else:
        prefix, leaf = "", clean_path
    # Reconstruct origin + directory prefix so `dlt` joins relative `endpoint_path` cleanly.
    base_url = f"{parsed.scheme}://{parsed.netloc}{prefix}/" if parsed.scheme and parsed.netloc else (prefix + "/")
    endpoint_path = leaf or "query"
    # Preserve static query parameters (e.g., `h=...`, `cmd=service`) while omitting `dtstart`.
    endpoint_params = dict(parse_qsl(parsed.query, keep_blank_values=True))

    # Prefer Bearer token auth when supplied; otherwise fall back to HTTP Basic.
    auth: dict[str, Any] | None = None
    if token:
        auth = {"type": "bearer", "token": token}
    # Fall back to Slate service-account HTTP Basic credentials when no token is set.
    elif username:
        auth = {"type": "http_basic", "username": username, "password": password}

    # Slate Query Web Service returns a single JSON document per incremental `dtstart` request.
    client_cfg: dict[str, Any] = {
        "base_url": base_url,
        "paginator": {"type": "single_page"},
    }
    # Attach auth block only when credentials are configured (tests may omit auth).
    if auth is not None:
        client_cfg["auth"] = auth

    # Configure `dtstart` incremental parameter bound to `ingested_at` cursor.
    endpoint_cfg: dict[str, Any] = {
        # Leaf query path and JSON row wrapper selector (`row`).
        "path": endpoint_path,
        "data_selector": data_selector,
        # Bind `dtstart` query param to `ingested_at` cursor for delta pulls.
        "incremental": {
            "cursor_path": "ingested_at",
            # Default cursor starts at Unix epoch on initial full extract.
            "initial_value": os.getenv("SLATE_INITIAL_CURSOR", "1970-01-01T00:00:00Z"),
            "start_param": "dtstart",
        },
    }
    # Preserve any static query parameters (e.g. Slate hash `h`) while stripping `dtstart`.
    if endpoint_params:
        # Remove any hardcoded `dtstart` so dlt's incremental cursor manages it dynamically.
        endpoint_params.pop("dtstart", None)
        # Forward remaining query parameters (e.g. Slate hash `h` and `cmd=service`).
        if endpoint_params:
            endpoint_cfg["params"] = endpoint_params

    # Assemble dlt `rest_api` source spec for incremental Slate CRM prospect ingestion.
    return {
        "client": cast("ClientConfig", client_cfg),
        "resources": [
            {
                # Slate prospect/application rows merge by Slate GUID.
                "name": "crm_prospects_apps",
                "primary_key": "guid",
                "write_disposition": "merge",
                # Pin applicant attribute types so optional/unsubmitted scores stay typed.
                "columns": {
                    # Keep Common App, visa, and admissions decision attributes as text.
                    "common_app_id": {"data_type": "text"},
                    "visa_type": {"data_type": "text"},
                    "decision": {"data_type": "text"},
                    "decision_released": {"data_type": "text"},
                    # Keep CEEB codes as text to preserve leading zeros (`001234`).
                    "ceeb_code": {"data_type": "text"},
                    "hs_gpa": {"data_type": "double"},
                    # Explicitly type integer standardized test composites.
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
    """Extract Technolutions Slate Query JSON rows into ``raw_external.crm_prospects_apps``.

    Args:
        config: Active ``ConnectorConfig`` specifying target and DuckDB path.
        query_url: Optional Slate Query Web Service URL override (defaults to
            ``SLATE_QUERY_URL``).

    Returns:
        Dictionary summarizing loaded table, dataset, and load-package count
        (or ``status="deferred"`` during peak blackout windows).

    Raises:
        RuntimeError: If ``SLATE_QUERY_URL`` is unset when ``query_url`` is omitted.
    """
    from ingestion.connectors.sql_sis import get_source_pacing_config, is_in_peak_blackout_window

    # Defer Slate extraction during peak ERP/network blackout windows.
    _, _, allow_blackout = get_source_pacing_config()
    in_blackout, active_win = is_in_peak_blackout_window()
    if in_blackout and not allow_blackout:
        # Return deferred status without calling the Slate Query Web Service.
        return {
            "tables": [],
            "dataset": "raw_external",
            "status": "deferred",
            # Record active blackout window name for diagnostics.
            "reason": "peak_blackout_window",
            "active_window": active_win,
        }
    # Resolve Slate Query Web Service URL and fail fast when omitted.
    resolved_url = (query_url or os.getenv("SLATE_QUERY_URL", "")).strip()
    if not resolved_url:
        raise RuntimeError("Missing SLATE_QUERY_URL for Slate CRM Query Web Service connector.")

    # Build Slate REST config using token or HTTP Basic credentials from env/secrets.
    rest_cfg = build_slate_rest_config(
        query_url=resolved_url,
        username=os.getenv("SLATE_USERNAME", "").strip(),
        # Read Slate password and optional bearer token from secret files or env.
        password=_get_secret("SLATE_PASSWORD", ""),
        token=_get_secret("SLATE_API_TOKEN", ""),
        data_selector=os.getenv("SLATE_DATA_SELECTOR", "row").strip() or "row",
    )
    # Materialize Slate query rows into `raw_external.crm_prospects_apps`.
    from ingestion.connectors.router import reconcile_pending_dlt_packages

    source = rest_api_source(rest_cfg, max_table_nesting=1)
    # Configure dlt pipeline targeted at `raw_external` on DuckDB or Postgres ODS.
    pipeline = dlt.pipeline(
        pipeline_name=f"campus_slate_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_external",
    )
    # Enforce `schema_contract` during load and report committed package count.
    reconcile_pending_dlt_packages(pipeline, write_disposition="merge")
    load_info = pipeline.run(
        source,
        schema_contract=resolve_dlt_schema_contract(),
    )
    # Return loaded table name and count of committed dlt load packages.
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
    """Build declarative ``RESTAPIConfig`` for Workday Student RaaS JSON feeds.

    Args:
        base_url: Workday Report-as-a-Service (RaaS) base URL.
        resource_paths: Mapping of target Bronze table names to RaaS report paths.
        username: Optional Workday ISU HTTP Basic username.
        password: Optional Workday ISU HTTP Basic password.
        token: Optional OAuth Bearer token.
        data_selector: Root JSON array key emitted by Workday RaaS (defaults to
            ``"Report_Entry"``).

    Returns:
        ``RESTAPIConfig`` dictionary consumable by ``dlt.sources.rest_api.rest_api_source``.
    """
    # Prefer Bearer OAuth token if provided; otherwise fall back to Workday ISU HTTP Basic.
    auth: dict[str, Any] | None = None
    if token:
        auth = {"type": "bearer", "token": token}
    # Fall back to Workday Integration System User (ISU) HTTP Basic auth.
    elif username:
        auth = {"type": "http_basic", "username": username, "password": password}

    # Workday RaaS emits complete report snapshots in a single JSON response.
    client_cfg: dict[str, Any] = {
        "base_url": base_url.rstrip("/") + "/",
        "paginator": {"type": "single_page"},
    }
    # Attach auth block when Bearer or HTTP Basic credentials are supplied.
    if auth is not None:
        client_cfg["auth"] = auth

    resources: list[Any] = []
    # Register one `replace`-disposition dlt resource per configured Workday RaaS report.
    for tbl_name, path in resource_paths.items():
        # Configure resource name, snapshot replace mode, and JSON wrapper selector.
        resources.append(
            {
                # Set target `raw_csv` table name and full-snapshot replace mode.
                "name": tbl_name,
                "write_disposition": "replace",
                # Extract rows from Workday's JSON envelope (`Report_Entry` by default).
                "endpoint": {
                    # Strip leading slash so `dlt` resolves relative to `client.base_url`.
                    "path": path.lstrip("/"),
                    "data_selector": data_selector,
                },
            }
        )
    # Return assembled Workday RaaS `RESTAPIConfig` dictionary.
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
    """Load Workday Student RaaS JSON or Populi/Workday flat-file CSV extracts into ``raw_csv.*``.

    Args:
        config: Active ``ConnectorConfig`` specifying target and DuckDB path.
        csv_dir: Optional local folder containing ``*.csv`` extracts (defaults to
            ``CAMPUS_CSV_DIR``).
        raas_base_url: Optional Workday RaaS base URL (defaults to
            ``WORKDAY_RAAS_BASE_URL``).
        raas_resources: Optional mapping ``{table_name: raas_path}`` overriding
            ``WORKDAY_RAAS_RESOURCES``.

    Returns:
        Dictionary summarizing loaded ``raw_csv`` table names and destination.

    Raises:
        RuntimeError: If neither ``WORKDAY_RAAS_BASE_URL`` nor ``CAMPUS_CSV_DIR``
            is configured, or if ``CAMPUS_CSV_DIR`` contains zero ``.csv`` files.
    """
    # Resolve optional Workday RaaS URL and local Populi/Workday CSV folder from args or env.
    resolved_raas = (raas_base_url or os.getenv("WORKDAY_RAAS_BASE_URL", "")).strip()
    # Expand user-relative `CAMPUS_CSV_DIR` path when provided.
    resolved_csv = csv_dir or (
        Path(os.getenv("CAMPUS_CSV_DIR", "")).expanduser()
        if os.getenv("CAMPUS_CSV_DIR", "").strip()
        else None
    )

    # Require at least one configured CSV or RaaS feed before creating a pipeline.
    if not resolved_raas and resolved_csv is None:
        raise RuntimeError(
            "Missing CSV/RaaS source for SOURCE_ERP='csv': set CAMPUS_CSV_DIR "
            "(Populi/Workday CSV folder) or WORKDAY_RAAS_BASE_URL."
        )

    # Create dlt pipeline targeting `raw_csv` in DuckDB or Server 1 Postgres ODS.
    from ingestion.connectors.router import reconcile_pending_dlt_packages

    pipeline = dlt.pipeline(
        pipeline_name=f"campus_csv_{config.ingestion_target}",
        destination=_resolve_destination(config),
        # Write all Workday RaaS and Populi CSV feeds into the `raw_csv` dataset.
        dataset_name="raw_csv",
    )
    reconcile_pending_dlt_packages(pipeline, write_disposition="replace")

    loaded_tables: list[str] = []
    # Run Workday Student RaaS JSON endpoints first when `WORKDAY_RAAS_BASE_URL` is set.
    if resolved_raas:
        # Parse comma-separated `table=path` pairs from `WORKDAY_RAAS_RESOURCES`.
        if raas_resources is None:
            # Default to `students` and `enrollments` Workday RaaS JSON report paths.
            raw_map = os.getenv(
                "WORKDAY_RAAS_RESOURCES",
                "students=students?format=json,enrollments=enrollments?format=json",
            )
            # Split each `table=endpoint_path` token into the RaaS resource map.
            parsed_map = {
                # Left of `=` is Bronze table name; right is Workday RaaS path/query.
                pair.split("=", 1)[0].strip(): pair.split("=", 1)[1].strip()
                for pair in raw_map.split(",")
                if "=" in pair
            }
        else:
            parsed_map = dict(raas_resources)
        # Build Workday RaaS `rest_api_source` and load JSON `Report_Entry` arrays.
        rest_cfg = build_workday_raas_config(
            # Supply RaaS base URL and `{table_name: path}` mapping.
            base_url=resolved_raas,
            resource_paths=parsed_map,
            # Read Workday ISU username, secret password/token, and JSON wrapper key.
            username=os.getenv("WORKDAY_RAAS_USER", "").strip(),
            # Resolve Workday ISU password/token from `_FILE` secrets or env.
            password=_get_secret("WORKDAY_RAAS_PASSWORD", ""),
            token=_get_secret("WORKDAY_RAAS_TOKEN", ""),
            data_selector=os.getenv("WORKDAY_RAAS_SELECTOR", "Report_Entry").strip() or "Report_Entry",
        )
        # Wrap RaaS REST endpoints and flatten one level of nested objects.
        source = rest_api_source(rest_cfg, max_table_nesting=1)
        # Load RaaS resources under `schema_contract` and record table names.
        pipeline.run(
            # Execute Workday RaaS load under active schema-contract enforcement.
            source,
            schema_contract=resolve_dlt_schema_contract(),
        )
        # Append ingested RaaS table names and proceed to optional CSV folder.
        loaded_tables.extend(parsed_map.keys())

    if resolved_csv is not None:
        csv_files = sorted(resolved_csv.glob("*.csv"))
        # Fail fast if neither RaaS tables nor flat-file CSVs are available to load.
        if not csv_files and not loaded_tables:
            raise RuntimeError(f"No .csv files found in CAMPUS_CSV_DIR={str(resolved_csv)!r}.")
        resources = []
        # Stream each flat CSV file lazily through `filesystem | read_csv()` with snake_case headers.
        for csv_path in csv_files:
            tbl_name = re.sub(r"[^a-zA-Z0-9]+", "_", csv_path.stem.strip()).strip("_").lower()
            # Pipe single-file fsspec source into `read_csv()` and normalize table name.
            reader = (
                # Wrap local directory as `file://` URI and filter to this exact CSV filename.
                filesystem(bucket_url=csv_path.parent.resolve().as_uri(), file_glob=csv_path.name)
                | read_csv()
            ).with_name(tbl_name)
            # Apply `replace` disposition and header normalization before batching.
            reader.apply_hints(write_disposition="replace")
            reader.add_map(_snake_case_dict)
            # Append configured CSV resource and track table name for return metadata.
            resources.append(reader)
            loaded_tables.append(tbl_name)
        # Run all flat-file CSV resources in one batch when at least one `.csv` exists.
        if resources:
            # Execute dlt batch load under active schema contract policy.
            pipeline.run(
                # Load all discovered CSV resources in one dlt package.
                resources,
                schema_contract=resolve_dlt_schema_contract(),
            )

    # Return summary dictionary; `ods_synced=False` triggers ODS->DuckDB mirror if needed.
    return {
        # Report loaded `raw_csv` table names, target mode, and pending ODS sync status.
        "tables": loaded_tables,
        "dataset": "raw_csv",
        "destination": config.ingestion_target,
        "ods_synced": False,
    }


def register_csv_connector() -> None:
    """Register the Workday RaaS / Populi CSV connector on the campus router."""
    register_campus_connector("csv", run_csv_sis_connector)
