"""Typed control-plane bootstrapper, health probes, and console provisioning runner (`eduoss-bootstrap`)."""

from __future__ import annotations

import argparse
import base64
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import requests
from minio import Minio
from minio.commonconfig import ENABLED
from minio.versioningconfig import VersioningConfig

REPO_ROOT = Path(__file__).resolve().parents[2]

from eduoss.core.env import is_production_env as is_production_env
from eduoss.core.env import resolve_ods_topology
from eduoss.core.secrets import get_secret as _resolve_secret
from eduoss.core.clients import create_http_session, connect_duckdb, get_http_session

MINIO_REQUIRED_BUCKETS: tuple[str, ...] = (
    "lakehouse-bronze",
    "lakehouse-silver",
    "lakehouse-gold",
    "lakehouse-backups",
    "lakehouse-ml-features",
    "lakehouse-ml-models",
    "lakehouse-statutory-filings",
    "lakehouse-itsm-archive",
)
MINIO_WORM_BUCKETS: frozenset[str] = frozenset(
    {
        "lakehouse-statutory-filings",
        "lakehouse-itsm-archive",
    }
)
MINIO_VERSIONED_BUCKETS: tuple[str, ...] = (
    "lakehouse-gold",
    "lakehouse-backups",
    "lakehouse-ml-features",
    "lakehouse-ml-models",
    "lakehouse-statutory-filings",
    "lakehouse-itsm-archive",
)
LAKEHOUSE_REQUIRED_TABLES: frozenset[tuple[str, str]] = frozenset(
    {
        ("raw_sis", "sis_financial_aid_events"),
        ("raw_external", "nsc_student_tracker"),
        ("main_gold", "mart_cds_enrollment_admissions"),
        ("main_semantic", "sem_enrollment_kpis"),
    }
)


def should_skip_synthetic_sis(repo_root: Path = REPO_ROOT) -> bool:
    """Return True when synthetic SIS data must be skipped (production, standup, campus mode, or initialized marker)."""
    source_mode = os.getenv("SOURCE_MODE", "synthetic").strip().lower()
    marker = repo_root / "data" / ".campus_initialized"
    return is_production_env() or source_mode == "campus" or marker.is_file()


def ensure_minio_buckets() -> None:
    """Create all Medallion/ML MinIO buckets and enable versioning on Gold/ML/Backup buckets."""
    endpoint = os.getenv("MINIO_ENDPOINT", "http://minio:9000").replace("https://", "").replace("http://", "").rstrip("/")
    secure = os.getenv("MINIO_ENDPOINT", "").startswith("https://")
    # Connect to internal MinIO endpoint with root bootstrap credentials.
    client = Minio(
        endpoint or "minio:9000",
        access_key=_resolve_secret("MINIO_ROOT_USER", "minioadmin"),
        # Fall back to local dev secret only when `MINIO_ROOT_PASSWORD` is unset.
        secret_key=_resolve_secret("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        secure=secure,
    )
    # Idempotently create all required lakehouse, ML, statutory, and ITSM archive buckets.
    for bucket in MINIO_REQUIRED_BUCKETS:
        if not client.bucket_exists(bucket):
            # Enable S3 Object Lock WORM at bucket creation for immutable vault/archive classes.
            client.make_bucket(bucket, object_lock=(bucket in MINIO_WORM_BUCKETS))
    # Enable S3 versioning on Gold, backup, ML, statutory, and ITSM archive buckets.
    for bucket in MINIO_VERSIONED_BUCKETS:
        client.set_bucket_versioning(bucket, VersioningConfig(ENABLED))


def check_lakehouse_complete(duckdb_path: str = "/app/data/university_lakehouse.duckdb") -> bool:
    """Return True when the lakehouse DuckDB file contains all expected Bronze/Gold/Semantic tables.

    Args:
        duckdb_path: Path to the unified DuckDB warehouse file.

    Returns:
        True if the file exists and includes every required `(schema, table)` entry.
    """
    if not Path(duckdb_path).is_file():
        return False
    con = connect_duckdb(duckdb_path, read_only=True)
    # Query `information_schema.tables` and verify required tables are a subset.
    try:
        # Collect `(schema, table)` tuples from DuckDB catalog.
        have = {
            (str(row[0]), str(row[1]))
            # Read table schema and table name pairs from DuckDB information_schema.
            for row in con.execute("SELECT table_schema, table_name FROM information_schema.tables").fetchall()
        }
        # Confirm every required table pair is present in the warehouse catalog.
        return LAKEHOUSE_REQUIRED_TABLES <= have
    finally:
        con.close()


_PROBE_TIMEOUT_S = 30


def check_superset_ready() -> bool:
    """Return True when Superset login succeeds and the certified dashboard exists.

    Returns:
        True when Superset responds to login and returns the certified executive dashboard.
    """
    try:
        resp = get_http_session().post(
            "http://superset:8088/api/v1/security/login",
            json={
                # Authenticate using DB provider and admin credentials.
                "username": os.getenv("SUPERSET_USER", "admin"),
                "password": _resolve_secret("SUPERSET_PASSWORD", "admin"),
                "provider": "db",
            },
            # Use 30s probe timeout for initial Superset worker warmup.
            timeout=_PROBE_TIMEOUT_S,
        )
        # Abort probe immediately if login failed or JWT token is missing.
        if not resp.ok:
            return False
        # Extract JWT access token and fail fast when payload omits it.
        tok = resp.json().get("access_token", "")
        if not tok:
            return False
        # Verify the Certified dashboard slug exists in Superset metadata.
        dash = get_http_session().get(
            "http://superset:8088/api/v1/dashboard/eduoss-executive-command-center",
            # Pass Bearer JWT header for authenticated dashboard lookup.
            headers={"Authorization": f"Bearer {tok}"},
            timeout=_PROBE_TIMEOUT_S,
        )
        return bool(dash.ok)
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        # Log transient startup failures to stderr without crashing probe runner.
        print(f"check_superset_ready probe incomplete: {exc}", file=sys.stderr)
        return False


def check_openmetadata_ready() -> bool:
    """Return True when OpenMetadata has >= 50 cataloged tables and >= 50 indexed search hits.

    Returns:
        True if OpenMetadata authentication, table count, and search index checks succeed.
    """
    pw = base64.b64encode(_resolve_secret("OPENMETADATA_ADMIN_PASSWORD", "admin").encode("utf-8")).decode("ascii")
    tok = ""
    try:
        # Try default OpenMetadata seed admin emails across bootstrap profiles.
        for email in ("admin@open-metadata.org", "admin@localhost", "admin@eduoss.local"):
            res = get_http_session().post(
                "http://openmetadata-server:8585/api/v1/users/login",
                # Supply candidate seed email + base64-encoded default password.
                json={"email": email, "password": pw},
                timeout=_PROBE_TIMEOUT_S,
            )
            # Capture first valid JWT accessToken and break loop.
            if res.ok:
                tok = str(res.json().get("accessToken") or "")
                if tok:
                    break
        # Abort probe when none of the candidate admin emails authenticated.
        if not tok:
            return False
        # Verify at least 50 cataloged tables exist in OpenMetadata relational store.
        hdrs = {"Authorization": f"Bearer {tok}"}
        tot = get_http_session().get(
            # Fetch minimal 1-row page solely to read `paging.total` count.
            "http://openmetadata-server:8585/api/v1/tables?limit=1",
            headers=hdrs,
            timeout=_PROBE_TIMEOUT_S,
        ).json()["paging"]["total"]
        # Require minimum expected catalog table count before querying search index.
        if int(tot) < 50:
            return False
        # Also confirm OpenMetadata search index has synced >= 50 table documents.
        hits = get_http_session().get(
            "http://openmetadata-server:8585/api/v1/search/query?q=*&index=table_search_index&from=0&size=1",
            # Authenticate search index probe with JWT Bearer header.
            headers=hdrs,
            timeout=_PROBE_TIMEOUT_S,
        ).json()["hits"]["total"]["value"]
        # Return True only when search indexing matches catalog population.
        return int(hits) >= 50
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        # Emit diagnostic probe error to stderr and return False to retry.
        print(f"check_openmetadata_ready probe incomplete: {exc}", file=sys.stderr)
        return False


REQUIRED_FRAPPE_SEED_RESOURCES: tuple[str, ...] = (
    "HD Team/ir-core-analytics",
    "HD Ticket Template/Default",
    "Kanban Board/EduOSS Kanban",
    "Workspace/EduOSS Hub",
)

def check_frappe_seeded() -> bool:
    """Return True when Frappe Helpdesk has core team, Default template, Kanban board, and EduOSS Hub seeded.

    Returns:
        True when Administrator login succeeds and all required Frappe seed resources exist.
    """
    sess = requests.Session()
    try:
        login = sess.post(
            "http://frappe-frontend:8080/api/method/login",
            # Post Administrator credentials to acquire Frappe session cookie.
            data={
                "usr": os.getenv("FRAPPE_USER", "Administrator"),
                "pwd": _resolve_secret("FRAPPE_PASSWORD", "admin"),
            },
            timeout=_PROBE_TIMEOUT_S,
        )
        # Fail fast if Frappe login returns non-2xx.
        if not login.ok:
            return False
        # Verify core team, Kanban board, and EduOSS Hub Workspace are all present.
        for resource in REQUIRED_FRAPPE_SEED_RESOURCES:
            probe = sess.get(
                f"http://frappe-frontend:8080/api/resource/{resource}",
                timeout=_PROBE_TIMEOUT_S,
            )
            # Trigger full seeding whenever any required Frappe workspace/board is missing.
            if not probe.ok:
                return False
        return True
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        # Log transient Frappe startup errors to stderr and return False.
        print(f"check_frappe_seeded probe incomplete: {exc}", file=sys.stderr)
        return False


def check_mlflow_ready(
    models: tuple[str, ...] = ("gateway_dfw_risk_xgboost", "student_retention_lifecycle_xgboost"),
) -> bool:
    """Return True when MLflow Model Registry contains all baseline registered models.

    Args:
        models: Tuple of registered model names that must exist in MLflow.

    Returns:
        True when every baseline model resolves via MLflow's REST registry API.
    """
    # Open a zero-retry HTTP session with bounded connect/read timeouts for readiness polling.
    sess = create_http_session(retries=0, default_timeout=(2.0, _PROBE_TIMEOUT_S))
    try:
        # Query MLflow REST registry for each required baseline model name.
        for model_name in models:
            resp = sess.get(
                "http://mlflow:5000/mlflow/api/2.0/mlflow/registered-models/get",
                # Supply registered model name query parameter.
                params={"name": model_name},
                timeout=_PROBE_TIMEOUT_S,
            )
            # Fail readiness probe immediately if any expected registered model is absent.
            if not resp.ok or resp.json().get("registered_model", {}).get("name") != model_name:
                return False
        # Confirm all required baseline models resolved cleanly.
        return True
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return False
    finally:
        # Always release underlying HTTP socket pool after probing.
        sess.close()


def sync_tabularis_instance(
    base: str,
    user_email: str,
    specs: list[dict[str, Any]],
    *,
    base_url: str,
    proxy_secret: str,
    session_factory: Any | None = None,
) -> None:
    """Sync managed Tabularis DB connections and enforce default light theme on an instance.

    Args:
        base: Internal Tabularis HTTP base URL.
        user_email: Trusted proxy user email presented via `X-Tabularis-User`.
        specs: Declarative Tabularis connection specifications to synchronize.
        base_url: Public portal origin used for `Host`, `Origin`, and `Referer` headers.
        proxy_secret: Shared `X-Tabularis-Proxy-Secret` header value.
        session_factory: Optional callable returning a custom HTTP session for testing.
    """
    host_hdr = urlparse(base_url).netloc or "localhost"
    sess = session_factory() if session_factory is not None else requests.Session()
    # Attach trusted proxy identity, secret, and origin headers onto session.
    sess.headers.update(
        {
            "Host": host_hdr,
            "Origin": base_url,
            # Point Referer to `/dba/` and inject trusted Tabularis proxy headers.
            "Referer": f"{base_url}/dba/",
            "X-Forwarded-Proto": "https",
            "X-Tabularis-User": user_email,
            # Authenticate internal sync via `X-Tabularis-Proxy-Secret` and internal IP.
            "X-Tabularis-Proxy-Secret": proxy_secret,
            "X-Forwarded-For": "172.18.0.1",
        }
    )
    # Fetch session CSRF token and bind cookie header for RPC calls.
    sess_resp = sess.get(f"{base}/api/v1/session", timeout=10)
    sess_resp.raise_for_status()
    csrf = str(sess_resp.json().get("csrfToken") or "")
    cookie_hdr = "; ".join(f"{c.name}={c.value}" for c in sess.cookies)
    # Assemble CSRF + session cookie headers required by Tabularis RPC endpoints.
    rpc: dict[str, str] = {"x-tabularis-csrf": csrf}
    if cookie_hdr:
        rpc["Cookie"] = cookie_hdr

    # Fetch existing connections; prune stale, duplicate, drifted, or legacy `provisioned-*` entries.
    existing = sess.post(f"{base}/api/v1/rpc/get_connections_with_groups", headers=rpc, timeout=10)
    existing.raise_for_status()
    # Index desired connection specs by name so `read_only` drift can be detected.
    specs_by_name = {str(spec["name"]): spec for spec in specs}
    # Track already-kept connection names so duplicates are pruned cleanly.
    seen: set[str] = set()
    for conn in existing.json().get("data", {}).get("connections", []):
        if not isinstance(conn, dict):
            continue
        # Delete unauthorized, duplicate, drifted, or legacy `provisioned-*` connection entries.
        cname = str(conn.get("name") or "")
        cid = str(conn.get("id") or "")
        # Compare persisted `read_only` flag against desired spec to self-heal upgraded volumes.
        desired = specs_by_name.get(cname)
        raw_cur = conn.get("params")
        cur_params: dict[str, Any] = raw_cur if isinstance(raw_cur, dict) else {}
        # Extract desired params safely and detect any drift in the read_only access mode.
        raw_des = desired.get("params") if isinstance(desired, dict) else None
        des_params: dict[str, Any] = raw_des if isinstance(raw_des, dict) else {}
        ro_mismatch = desired is not None and bool(cur_params.get("read_only", False)) != bool(des_params.get("read_only", False))
        # Issue RPC delete when connection is stale, duplicate, legacy `provisioned-*`, or drifted.
        if cname not in specs_by_name or cname in seen or cid.startswith("provisioned-") or ro_mismatch:
            sess.post(f"{base}/api/v1/rpc/delete_connection", headers=rpc, json={"id": cid}, timeout=10)
        else:
            seen.add(cname)

    # Create any missing managed connection specs.
    for spec in specs:
        if str(spec["name"]) not in seen:
            sess.post(f"{base}/api/v1/rpc/save_connection", headers=rpc, json=spec, timeout=10).raise_for_status()

    # Enforce explicit `tabularis-light` theme without OS dark-mode follow.
    cfg_resp = sess.post(f"{base}/api/v1/rpc/get_config", headers=rpc, json={}, timeout=10)
    if cfg_resp.ok:
        cfg_data = cfg_resp.json().get("data") or {}
        # Save `tabularis-light` when theme is unset or `followSystemTheme` is enabled.
        if not cfg_data.get("theme") or cfg_data.get("followSystemTheme") is not False:
            # Persist explicit light-theme preference onto Tabularis user config.
            sess.post(
                f"{base}/api/v1/rpc/save_config",
                headers=rpc,
                # Disable OS dark-mode synchronization so Tabularis matches portal theme.
                json={"config": {"theme": "tabularis-light", "followSystemTheme": False}},
                timeout=10,
            )


@dataclass(frozen=True)
class TabularisCapabilities:
    """Declarative capability policy for provisioned Tabularis connections."""

    allow_oltp_write: bool = False
    allow_oltp_sandbox_create: bool = False
    allow_bi_parquet_export: bool = True


def build_tabularis_connection_specs(
    role: Literal["admin", "analyst"],
    *,
    pg_db: str,
    pg_user: str = "sis_admin",
    pg_pw: str = "",
    analyst_user: str = "ir_analyst_user",
    analyst_pw: str = "test_analyst_pw",
    capabilities: TabularisCapabilities | None = None,
    include_postgres: bool = True,
    include_pgbouncer: bool = True,
    pg_host: str = "sis-postgres",
    pg_port: int = 5432,
    pgbouncer_host: str = "sis-pgbouncer",
) -> list[dict[str, Any]]:
    """Build declarative Tabularis connection specs for Admin or IR-Analyst instances.

    Args:
        role: Target Tabularis persona (`admin` or `analyst`).
        pg_db: OLTP Postgres database name.
        pg_user: Direct DBA username used when `allow_oltp_write` is enabled.
        pg_pw: Direct DBA password.
        analyst_user: Scoped RLS analyst database user for PgBouncer.
        analyst_pw: Scoped RLS analyst database password.
        capabilities: Optional explicit `TabularisCapabilities` policy override.
        include_postgres: Whether PostgreSQL connections are enabled in this topology.
        include_pgbouncer: Whether local PgBouncer pooled connection is included.
        pg_host: Direct PostgreSQL hostname.
        pg_port: Direct PostgreSQL port.
        pgbouncer_host: PgBouncer hostname for analyst RLS connections.

    Returns:
        List of Tabularis connection specification dictionaries.
    """
    caps = capabilities or TabularisCapabilities(allow_oltp_write=(role == "admin"))
    if role == "analyst" and caps.allow_oltp_write:
        raise ValueError("Analyst Tabularis specs must never enable direct OLTP write privileges.")

    # Route IR analyst queries through PgBouncer under RLS with read-only enforced by default.
    pg_analyst_spec: dict[str, Any] = {
        "name": "EduOSS OLTP — IR Analyst (PgBouncer)",
        "params": {
            # Connect over the internal PgBouncer transaction pooler rather than direct Postgres.
            "driver": "postgresql",
            "host": pgbouncer_host,
            "port": 5432,
            # Bind database name and least-privilege analyst role credentials.
            "database": pg_db,
            "username": analyst_user,
            # Supply scoped analyst credentials and enforce read_only unless sandbox create is enabled.
            "password": analyst_pw,
            "read_only": not caps.allow_oltp_sandbox_create,
        },
    }
    # Attach the DuckDB Gold/Semantic BI catalog pointing at the ephemeral mirrored snapshot.
    duckdb_bi_spec: dict[str, Any] = {
        "name": "EduOSS Gold/Semantic BI (DuckDB)",
        "params": {
            # Point Tabularis's DuckDB driver at the writable mirror of the read-only BI snapshot.
            "driver": "duckdb",
            "database": "/data/db/university_lakehouse_bi.duckdb",
            # tabularis-duckdb-plugin v0.4.0 rejects protected read_only queries (409);
            # /ro-data/university_lakehouse_bi.duckdb is mounted :ro and mirrored ephemerally.
            "read_only": False,
        },
    }
    # Attach the policy-governed Analyst Silver/Snapshots DuckDB mirror for individual-level handoffs.
    duckdb_analyst_spec: dict[str, Any] = {
        "name": "EduOSS Analyst Silver/Snapshots (DuckDB)",
        "params": {
            # Point Tabularis at the writable ephemeral mirror of the read-only Analyst DuckDB.
            "driver": "duckdb",
            "database": "/data/db/university_lakehouse_analyst.duckdb",
            "read_only": False,
        },
    }
    # Include a direct read-write Postgres admin connection strictly for authorized admin roles.
    specs: list[dict[str, Any]] = []
    if include_postgres and role == "admin" and caps.allow_oltp_write:
        # Append direct PostgreSQL DBA connection bypassing PgBouncer for schema administration.
        specs.append(
            {
                "name": "EduOSS OLTP — DBA Admin (Postgres Direct)",
                "params": {
                    # Connect directly to sis-postgres bypassing PgBouncer for DBA maintenance.
                    "driver": "postgresql",
                    "host": pg_host,
                    "port": pg_port,
                    "database": pg_db,
                    # Bind DBA credentials with read_only disabled for schema/DDL administration.
                    "username": pg_user,
                    "password": pg_pw,
                    "read_only": False,
                },
            }
        )
    # Attach RLS-scoped PgBouncer connection when both Postgres and local PgBouncer are present.
    if include_postgres and include_pgbouncer:
        specs.append(pg_analyst_spec)
    # Attach read-only BI and optional Analyst DuckDB snapshots when permitted by capability policy.
    if caps.allow_bi_parquet_export or role == "admin":
        specs.append(duckdb_bi_spec)
        # Attach the Analyst Silver/Snapshots DuckDB connection unless explicitly disabled via env.
        if os.getenv("EDUOSS_ANALYST_ENABLE_SUPERSET_DB", "true").strip().lower() not in {"0", "false", "no"}:
            specs.append(duckdb_analyst_spec)
    return specs


def provision_tabularis_from_env() -> None:
    """Provision both Admin and IR-Analyst Tabularis instances from environment variables."""
    # Resolve ODS topology to decide whether local or external PostgreSQL connections are included.
    ods_topo = resolve_ods_topology(os.environ)
    uses_local = bool(ods_topo["uses_local_postgres"])
    is_ext_pg = bool(ods_topo["is_external_postgres"])
    include_pg = uses_local or is_ext_pg
    # Read ODS connection parameters with fallback to local `SIS_POSTGRES_*` defaults.
    pg_host = str(ods_topo["ods_host"] or "sis-postgres")
    pg_port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or os.getenv("SIS_POSTGRES_PORT", "5432") or "5432")
    pg_db = os.getenv("ODS_POSTGRES_DB", "").strip() or os.getenv("SIS_POSTGRES_DB", "sis_oltp")
    pg_user = os.getenv("ODS_POSTGRES_USER", "").strip() or os.getenv("SIS_POSTGRES_USER", "sis_admin")
    # Resolve ODS password and Tabularis public URL / reverse-proxy authentication secret.
    pg_pw = _resolve_secret("ODS_POSTGRES_PASSWORD", "") or _resolve_secret("SIS_POSTGRES_PASSWORD", "change_me_local_oltp")
    base_url = os.getenv("TABULARIS_PUBLIC_URL", "https://localhost")
    proxy_secret = _resolve_secret("TABULARIS_WEB_PROXY_SECRET", "change_me_tabularis_proxy_secret_32chars")

    # Build declarative Admin (full DBM) specs with direct OLTP write and BI Parquet export enabled.
    adm_specs = build_tabularis_connection_specs(
        "admin",
        pg_db=pg_db,
        pg_user=pg_user,
        # Forward DBA password and explicit full-privilege admin capability policy.
        pg_pw=pg_pw,
        capabilities=TabularisCapabilities(allow_oltp_write=True, allow_bi_parquet_export=True),
        # Toggle Postgres and PgBouncer specs based on resolved local/external ODS topology.
        include_postgres=include_pg,
        include_pgbouncer=uses_local,
        pg_host=pg_host,
        pg_port=pg_port,
    )
    # Build least-privilege Analyst specs (PgBouncer RLS + ephemeral BI DuckDB, zero OLTP write).
    analyst_specs = build_tabularis_connection_specs(
        "analyst",
        pg_db=pg_db,
        capabilities=TabularisCapabilities(allow_oltp_write=False, allow_bi_parquet_export=True),
        # Only attach PgBouncer analyst spec when local PostgreSQL ODS is running.
        include_postgres=uses_local,
        include_pgbouncer=uses_local,
    )
    # Sync Admin Tabularis first, then Analyst Tabularis.
    sync_tabularis_instance(
        "http://tabularis:8080",
        "admin@eduoss.local",
        adm_specs,
        # Forward public origin and shared proxy secret.
        base_url=base_url,
        proxy_secret=proxy_secret,
    )
    # Sync read-only Analyst Tabularis instance with restricted connection list.
    sync_tabularis_instance(
        "http://tabularis-analyst:8080",
        "ir_analyst@eduoss.local",
        analyst_specs,
        # Forward public origin and shared proxy secret.
        base_url=base_url,
        proxy_secret=proxy_secret,
    )


def _run_repo_script(relative_path: str, extra_args: list[str] | None = None) -> None:
    """Execute a repository provisioning script cleanly under the active Python interpreter."""
    script_path = REPO_ROOT / relative_path
    cmd = [sys.executable, str(script_path), *(extra_args or [])]
    subprocess.run(cmd, cwd=REPO_ROOT, check=True)


def run_seed_sis(scale: str = "full", seed: int = 42) -> None:
    """Load synthetic SIS fixtures unless production/standup/campus mode disables Layer 3 demo data.

    Args:
        scale: Dataset scale preset (`ci` or `full`).
        seed: Deterministic random seed for synthetic fixture generation.
    """
    if should_skip_synthetic_sis():
        print("Skipping synthetic SIS seeding (production/standup/campus mode active).")
        return
    # Execute deterministic synthetic SIS loader with requested scale and RNG seed.
    _run_repo_script(
        "01-oltp-olap-and-dba/scripts/load_synthetic_sis.py",
        ["--scale", scale, "--seed", str(seed)],
    )


def run_build_snapshots() -> None:
    """Build read-only L1/L2 BI and Analyst DuckDB snapshots from the unified lakehouse."""
    # Ensure the Phase 4 package root is importable for the Superset snapshot builders.
    bi_root = str(REPO_ROOT / "04-bi-and-analytics")
    if bi_root not in sys.path:
        sys.path.insert(0, bi_root)
    # Import snapshot materializers lazily after sys.path configuration.
    from superset.duckdb_snapshots import (
        build_analyst_duckdb_snapshot,
        build_bi_duckdb_snapshot,
        materialize_workspace_sql_exports,
    )

    # Rebuild both the Superset BI snapshot and the restricted IR Analyst snapshot.
    build_bi_duckdb_snapshot()
    build_analyst_duckdb_snapshot()
    materialize_workspace_sql_exports()


def warm_frappe_workers() -> None:
    """Pre-warm both Frappe Gunicorn workers' TextBlob/RediSearch and HD Ticket Template caches."""
    # Authenticate once against internal Frappe frontend before warming both workers concurrently.
    base_url = os.getenv("FRAPPE_URL", "http://frappe-frontend:8080").rstrip("/")
    sess = requests.Session()
    try:
        # Acquire Administrator session cookie for authenticated API warm-up probes.
        login = sess.post(
            f"{base_url}/api/method/login",
            data={
                # Authenticate using Frappe admin credentials from secrets or env.
                "usr": os.getenv("FRAPPE_USER", "Administrator"),
                "pwd": _resolve_secret("FRAPPE_PASSWORD", "admin"),
            },
            timeout=10,
        )
        # Skip warm-up gracefully if Frappe login is temporarily unavailable.
        if not login.ok:
            return

        def _warm_one(_: int) -> None:
            """Trigger one Frappe worker warm-up pair against article search and ticket templates.

            Args:
                _: Unused worker index from `ThreadPoolExecutor.map`.
            """
            try:
                sess.post(f"{base_url}/api/method/helpdesk.api.article.search", json={"query": "census"}, timeout=20)
                # Populate HD Ticket Template Default metadata cache in the worker process.
                sess.post(
                    f"{base_url}/api/method/helpdesk.helpdesk.doctype.hd_ticket_template.api.get_one",
                    # Request the Default template name with a 15s warm-up timeout.
                    json={"name": "Default"},
                    timeout=15,
                )
            except requests.RequestException:
                pass

        # Dispatch two concurrent warm-up requests so both Gunicorn workers load TextBlob/caches.
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(_warm_one, range(2)))
    except requests.RequestException:
        pass


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for container bootstrap and readiness subcommands.

    Args:
        argv: Optional CLI argument list overriding `sys.argv[1:]`.

    Returns:
        Exit code `0` on success or `1` when a readiness check or dispatch fails.
    """
    parser = argparse.ArgumentParser(description="Run typed EduOSS control-plane bootstrap & probe commands.")
    parser.add_argument(
        "command",
        # Supported container bootstrap and readiness subcommands.
        choices=(
            # MinIO bucket & IAM provisioning plus lakehouse completeness check.
            "ensure-minio",
            "provision-minio-iam",
            "check-lakehouse",
            # Synthetic SIS seeding and L1/L2 DuckDB snapshot generation.
            "seed-sis",
            "build-snapshots",
            # Superset and OpenMetadata readiness probes and blueprint seeders.
            "check-superset",
            "seed-superset",
            "check-openmetadata",
            "seed-openmetadata",
            # MLmodel metadata sync and Frappe Helpdesk readiness/seed verbs.
            "sync-openmetadata-mlmodels",
            "check-frappe",
            "seed-frappe",
            # OIDC Social Login Key, Email-to-Ticket relay, and worker pre-warm verbs.
            "configure-frappe-oidc",
            "configure-frappe-email",
            "warm-frappe",
            # MLflow baseline model readiness check and Tabularis connection sync.
            "check-mlflow",
            "provision-tabularis",
        ),
    )
    # Register synthetic SIS flags consumed by the `seed-sis` subcommand.
    parser.add_argument("--scale", choices=("ci", "full"), default="full", help="Synthetic SIS scale for seed-sis")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed for seed-sis")
    args = parser.parse_args(argv)
    # Dispatch MinIO bucket creation and scoped IAM provisioning subcommands.
    if args.command == "ensure-minio":
        ensure_minio_buckets()
        return 0
    # Apply scoped least-privilege MinIO IAM service account policies.
    if args.command == "provision-minio-iam":
        subprocess.run([sys.executable, "-m", "eduoss.ops.minio_iam", "--apply"], cwd=REPO_ROOT, check=True)
        return 0
    # Return exit code 0 when lakehouse DuckDB catalog contains all required schemas.
    if args.command == "check-lakehouse":
        return 0 if check_lakehouse_complete() else 1
    # Seed synthetic SIS records (automatically skipped in production/campus mode).
    if args.command == "seed-sis":
        run_seed_sis(scale=args.scale, seed=args.seed)
        return 0
    # Build read-only L1/L2 BI and Analyst DuckDB snapshots.
    if args.command == "build-snapshots":
        run_build_snapshots()
        return 0
    # Probe Apache Superset login and certified executive dashboard readiness.
    if args.command == "check-superset":
        return 0 if check_superset_ready() else 1
    # Seed Apache Superset roles, RLS rules, datasets, charts, and certified dashboard.
    if args.command == "seed-superset":
        _run_repo_script("04-bi-and-analytics/superset/bootstrap_superset.py")
        return 0
    # Probe OpenMetadata table catalog count and OpenSearch index readiness.
    if args.command == "check-openmetadata":
        return 0 if check_openmetadata_ready() else 1
    # Load OpenMetadata glossary, FERPA/sensitivity tags, lineage, and DQ results.
    if args.command == "seed-openmetadata":
        _run_repo_script("03-data-governance/scripts/load_openmetadata_governance.py")
        return 0
    # Sync MLflow model entries into OpenMetadata without reloading full table lineage.
    if args.command == "sync-openmetadata-mlmodels":
        _run_repo_script("03-data-governance/scripts/load_openmetadata_governance.py", ["--mlmodels-only"])
        return 0
    # Probe Frappe Helpdesk for required teams, templates, Kanban board, and workspace.
    if args.command == "check-frappe":
        return 0 if check_frappe_seeded() else 1
    # Seed Frappe Helpdesk teams, SLAs, intake fields, Kanban v2, KB, and Hub.
    if args.command == "seed-frappe":
        _run_repo_script("05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py")
        return 0
    # Register Frappe OIDC Social Login Key for Dex or campus IdP SSO.
    if args.command == "configure-frappe-oidc":
        _run_repo_script("05-service-delivery-and-pm/ticketing/configure_oidc.py")
        return 0
    # Configure Frappe Email-to-Ticket account and pre-warm Gunicorn search workers.
    if args.command == "configure-frappe-email":
        _run_repo_script("05-service-delivery-and-pm/ticketing/configure_email.py")
        return 0
    # Pre-warm both Gunicorn workers' RediSearch/TextBlob & Default template caches.
    if args.command == "warm-frappe":
        warm_frappe_workers()
        return 0
    # Verify MLflow Model Registry baseline and provision Tabularis connections.
    if args.command == "check-mlflow":
        return 0 if check_mlflow_ready() else 1
    # Sync Admin and Analyst Tabularis Web DBM managed connections.
    if args.command == "provision-tabularis":
        provision_tabularis_from_env()
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
