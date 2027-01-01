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
    client = Minio(
        endpoint or "minio:9000",
        access_key=_resolve_secret("MINIO_ROOT_USER", "minioadmin"),
        secret_key=_resolve_secret("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        secure=secure,
    )
    for bucket in MINIO_REQUIRED_BUCKETS:
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket, object_lock=(bucket in MINIO_WORM_BUCKETS))
    for bucket in MINIO_VERSIONED_BUCKETS:
        client.set_bucket_versioning(bucket, VersioningConfig(ENABLED))


def check_lakehouse_complete(duckdb_path: str = "/app/data/university_lakehouse.duckdb") -> bool:
    """Return True when the lakehouse DuckDB file contains all expected Bronze/Gold/Semantic tables."""
    if not Path(duckdb_path).is_file():
        return False
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        have = {
            (str(row[0]), str(row[1]))
            for row in con.execute("SELECT table_schema, table_name FROM information_schema.tables").fetchall()
        }
        return LAKEHOUSE_REQUIRED_TABLES <= have
    finally:
        con.close()


_PROBE_TIMEOUT_S = 30


def check_superset_ready() -> bool:
    """Return True when Superset login succeeds and the certified dashboard exists."""
    try:
        resp = get_http_session().post(
            "http://superset:8088/api/v1/security/login",
            json={
                "username": os.getenv("SUPERSET_USER", "admin"),
                "password": _resolve_secret("SUPERSET_PASSWORD", "admin"),
                "provider": "db",
            },
            timeout=_PROBE_TIMEOUT_S,
        )
        if not resp.ok:
            return False
        tok = resp.json().get("access_token", "")
        if not tok:
            return False
        dash = get_http_session().get(
            "http://superset:8088/api/v1/dashboard/eduoss-executive-command-center",
            headers={"Authorization": f"Bearer {tok}"},
            timeout=_PROBE_TIMEOUT_S,
        )
        return bool(dash.ok)
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        print(f"check_superset_ready probe incomplete: {exc}", file=sys.stderr)
        return False


def check_openmetadata_ready() -> bool:
    """Return True when OpenMetadata has >= 50 cataloged tables and >= 50 indexed search hits."""
    pw = base64.b64encode(_resolve_secret("OPENMETADATA_ADMIN_PASSWORD", "admin").encode("utf-8")).decode("ascii")
    tok = ""
    try:
        for email in ("admin@open-metadata.org", "admin@localhost", "admin@eduoss.local"):
            res = get_http_session().post(
                "http://openmetadata-server:8585/api/v1/users/login",
                json={"email": email, "password": pw},
                timeout=_PROBE_TIMEOUT_S,
            )
            if res.ok:
                tok = str(res.json().get("accessToken") or "")
                if tok:
                    break
        if not tok:
            return False
        hdrs = {"Authorization": f"Bearer {tok}"}
        tot = get_http_session().get(
            "http://openmetadata-server:8585/api/v1/tables?limit=1",
            headers=hdrs,
            timeout=_PROBE_TIMEOUT_S,
        ).json()["paging"]["total"]
        if int(tot) < 50:
            return False
        hits = get_http_session().get(
            "http://openmetadata-server:8585/api/v1/search/query?q=*&index=table_search_index&from=0&size=1",
            headers=hdrs,
            timeout=_PROBE_TIMEOUT_S,
        ).json()["hits"]["total"]["value"]
        return int(hits) >= 50
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        print(f"check_openmetadata_ready probe incomplete: {exc}", file=sys.stderr)
        return False


REQUIRED_FRAPPE_SEED_RESOURCES: tuple[str, ...] = (
    "HD Team/ir-core-analytics",
    "HD Ticket Template/Default",
    "Kanban Board/EduOSS Kanban",
    "Workspace/EduOSS Hub",
)

def check_frappe_seeded() -> bool:
    """Return True when Frappe Helpdesk has core team, Default template, Kanban board, and EduOSS Hub seeded."""
    sess = requests.Session()
    try:
        login = sess.post(
            "http://frappe-frontend:8080/api/method/login",
            data={
                "usr": os.getenv("FRAPPE_USER", "Administrator"),
                "pwd": _resolve_secret("FRAPPE_PASSWORD", "admin"),
            },
            timeout=_PROBE_TIMEOUT_S,
        )
        if not login.ok:
            return False
        for resource in REQUIRED_FRAPPE_SEED_RESOURCES:
            probe = sess.get(
                f"http://frappe-frontend:8080/api/resource/{resource}",
                timeout=_PROBE_TIMEOUT_S,
            )
            if not probe.ok:
                return False
        return True
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        print(f"check_frappe_seeded probe incomplete: {exc}", file=sys.stderr)
        return False


def check_mlflow_ready(
    models: tuple[str, ...] = ("gateway_dfw_risk_xgboost", "student_retention_lifecycle_xgboost"),
) -> bool:
    """Return True when MLflow Model Registry contains all baseline registered models."""
    sess = create_http_session(retries=0, default_timeout=(2.0, _PROBE_TIMEOUT_S))
    try:
        for model_name in models:
            resp = sess.get(
                "http://mlflow:5000/mlflow/api/2.0/mlflow/registered-models/get",
                params={"name": model_name},
                timeout=_PROBE_TIMEOUT_S,
            )
            if not resp.ok or resp.json().get("registered_model", {}).get("name") != model_name:
                return False
        return True
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return False
    finally:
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
    """Sync managed Tabularis DB connections and enforce default light theme on an instance."""
    host_hdr = urlparse(base_url).netloc or "localhost"
    sess = session_factory() if session_factory is not None else requests.Session()
    sess.headers.update(
        {
            "Host": host_hdr,
            "Origin": base_url,
            "Referer": f"{base_url}/dba/",
            "X-Forwarded-Proto": "https",
            "X-Tabularis-User": user_email,
            "X-Tabularis-Proxy-Secret": proxy_secret,
            "X-Forwarded-For": "172.18.0.1",
        }
    )
    sess_resp = sess.get(f"{base}/api/v1/session", timeout=10)
    sess_resp.raise_for_status()
    csrf = str(sess_resp.json().get("csrfToken") or "")
    cookie_hdr = "; ".join(f"{c.name}={c.value}" for c in sess.cookies)
    rpc: dict[str, str] = {"x-tabularis-csrf": csrf}
    if cookie_hdr:
        rpc["Cookie"] = cookie_hdr

    existing = sess.post(f"{base}/api/v1/rpc/get_connections_with_groups", headers=rpc, timeout=10)
    existing.raise_for_status()
    specs_by_name = {str(spec["name"]): spec for spec in specs}
    seen: set[str] = set()
    for conn in existing.json().get("data", {}).get("connections", []):
        if not isinstance(conn, dict):
            continue
        cname = str(conn.get("name") or "")
        cid = str(conn.get("id") or "")
        desired = specs_by_name.get(cname)
        raw_cur = conn.get("params")
        cur_params: dict[str, Any] = raw_cur if isinstance(raw_cur, dict) else {}
        raw_des = desired.get("params") if isinstance(desired, dict) else None
        des_params: dict[str, Any] = raw_des if isinstance(raw_des, dict) else {}
        ro_mismatch = desired is not None and bool(cur_params.get("read_only", False)) != bool(des_params.get("read_only", False))
        if cname not in specs_by_name or cname in seen or cid.startswith("provisioned-") or ro_mismatch:
            sess.post(f"{base}/api/v1/rpc/delete_connection", headers=rpc, json={"id": cid}, timeout=10)
        else:
            seen.add(cname)

    for spec in specs:
        if str(spec["name"]) not in seen:
            sess.post(f"{base}/api/v1/rpc/save_connection", headers=rpc, json=spec, timeout=10).raise_for_status()

    cfg_resp = sess.post(f"{base}/api/v1/rpc/get_config", headers=rpc, json={}, timeout=10)
    if cfg_resp.ok:
        cfg_data = cfg_resp.json().get("data") or {}
        if not cfg_data.get("theme") or cfg_data.get("followSystemTheme") is not False:
            sess.post(
                f"{base}/api/v1/rpc/save_config",
                headers=rpc,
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
    """Build declarative Tabularis connection specs for Admin or IR-Analyst instances."""
    caps = capabilities or TabularisCapabilities(allow_oltp_write=(role == "admin"))
    if role == "analyst" and caps.allow_oltp_write:
        raise ValueError("Analyst Tabularis specs must never enable direct OLTP write privileges.")

    pg_analyst_spec: dict[str, Any] = {
        "name": "EduOSS OLTP — IR Analyst (PgBouncer)",
        "params": {
            "driver": "postgresql",
            "host": pgbouncer_host,
            "port": 5432,
            "database": pg_db,
            "username": analyst_user,
            "password": analyst_pw,
            "read_only": not caps.allow_oltp_sandbox_create,
        },
    }
    duckdb_bi_spec: dict[str, Any] = {
        "name": "EduOSS Gold/Semantic BI (DuckDB)",
        "params": {
            "driver": "duckdb",
            "database": "/data/db/university_lakehouse_bi.duckdb",
            # tabularis-duckdb-plugin v0.4.0 rejects protected read_only queries (409);
            # /ro-data/university_lakehouse_bi.duckdb is mounted :ro and mirrored ephemerally.
            "read_only": False,
        },
    }
    duckdb_analyst_spec: dict[str, Any] = {
        "name": "EduOSS Analyst Silver/Snapshots (DuckDB)",
        "params": {
            "driver": "duckdb",
            "database": "/data/db/university_lakehouse_analyst.duckdb",
            "read_only": False,
        },
    }
    specs: list[dict[str, Any]] = []
    if include_postgres and role == "admin" and caps.allow_oltp_write:
        specs.append(
            {
                "name": "EduOSS OLTP — DBA Admin (Postgres Direct)",
                "params": {
                    "driver": "postgresql",
                    "host": pg_host,
                    "port": pg_port,
                    "database": pg_db,
                    "username": pg_user,
                    "password": pg_pw,
                    "read_only": False,
                },
            }
        )
    if include_postgres and include_pgbouncer:
        specs.append(pg_analyst_spec)
    if caps.allow_bi_parquet_export or role == "admin":
        specs.append(duckdb_bi_spec)
        if os.getenv("EDUOSS_ANALYST_ENABLE_SUPERSET_DB", "true").strip().lower() not in {"0", "false", "no"}:
            specs.append(duckdb_analyst_spec)
    return specs


def provision_tabularis_from_env() -> None:
    """Provision both Admin and IR-Analyst Tabularis instances from environment variables."""
    ods_topo = resolve_ods_topology(os.environ)
    uses_local = bool(ods_topo["uses_local_postgres"])
    is_ext_pg = bool(ods_topo["is_external_postgres"])
    include_pg = uses_local or is_ext_pg
    pg_host = str(ods_topo["ods_host"] or "sis-postgres")
    pg_port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or os.getenv("SIS_POSTGRES_PORT", "5432") or "5432")
    pg_db = os.getenv("ODS_POSTGRES_DB", "").strip() or os.getenv("SIS_POSTGRES_DB", "sis_oltp")
    pg_user = os.getenv("ODS_POSTGRES_USER", "").strip() or os.getenv("SIS_POSTGRES_USER", "sis_admin")
    pg_pw = _resolve_secret("ODS_POSTGRES_PASSWORD", "") or _resolve_secret("SIS_POSTGRES_PASSWORD", "change_me_local_oltp")
    base_url = os.getenv("TABULARIS_PUBLIC_URL", "https://localhost")
    proxy_secret = _resolve_secret("TABULARIS_WEB_PROXY_SECRET", "change_me_tabularis_proxy_secret_32chars")

    adm_specs = build_tabularis_connection_specs(
        "admin",
        pg_db=pg_db,
        pg_user=pg_user,
        pg_pw=pg_pw,
        capabilities=TabularisCapabilities(allow_oltp_write=True, allow_bi_parquet_export=True),
        include_postgres=include_pg,
        include_pgbouncer=uses_local,
        pg_host=pg_host,
        pg_port=pg_port,
    )
    analyst_specs = build_tabularis_connection_specs(
        "analyst",
        pg_db=pg_db,
        capabilities=TabularisCapabilities(allow_oltp_write=False, allow_bi_parquet_export=True),
        include_postgres=uses_local,
        include_pgbouncer=uses_local,
    )
    sync_tabularis_instance(
        "http://tabularis:8080",
        "admin@eduoss.local",
        adm_specs,
        base_url=base_url,
        proxy_secret=proxy_secret,
    )
    sync_tabularis_instance(
        "http://tabularis-analyst:8080",
        "ir_analyst@eduoss.local",
        analyst_specs,
        base_url=base_url,
        proxy_secret=proxy_secret,
    )


def _run_repo_script(relative_path: str, extra_args: list[str] | None = None) -> None:
    """Execute a repository provisioning script cleanly under the active Python interpreter."""
    script_path = REPO_ROOT / relative_path
    cmd = [sys.executable, str(script_path), *(extra_args or [])]
    subprocess.run(cmd, cwd=REPO_ROOT, check=True)


def run_seed_sis(scale: str = "full", seed: int = 42) -> None:
    """Load synthetic SIS fixtures unless production/standup/campus mode disables Layer 3 demo data."""
    if should_skip_synthetic_sis():
        print("Skipping synthetic SIS seeding (production/standup/campus mode active).")
        return
    _run_repo_script(
        "01-oltp-olap-and-dba/scripts/load_synthetic_sis.py",
        ["--scale", scale, "--seed", str(seed)],
    )


def run_build_snapshots() -> None:
    """Build read-only L1/L2 BI and Analyst DuckDB snapshots from the unified lakehouse."""
    bi_root = str(REPO_ROOT / "04-bi-and-analytics")
    if bi_root not in sys.path:
        sys.path.insert(0, bi_root)
    from superset.duckdb_snapshots import (
        build_analyst_duckdb_snapshot,
        build_bi_duckdb_snapshot,
        materialize_workspace_sql_exports,
    )

    build_bi_duckdb_snapshot()
    build_analyst_duckdb_snapshot()
    materialize_workspace_sql_exports()


def warm_frappe_workers() -> None:
    """Pre-warm both Frappe Gunicorn workers' TextBlob/RediSearch and HD Ticket Template caches."""
    base_url = os.getenv("FRAPPE_URL", "http://frappe-frontend:8080").rstrip("/")
    sess = requests.Session()
    try:
        login = sess.post(
            f"{base_url}/api/method/login",
            data={
                "usr": os.getenv("FRAPPE_USER", "Administrator"),
                "pwd": _resolve_secret("FRAPPE_PASSWORD", "admin"),
            },
            timeout=10,
        )
        if not login.ok:
            return

        def _warm_one(_: int) -> None:
            try:
                sess.post(f"{base_url}/api/method/helpdesk.api.article.search", json={"query": "census"}, timeout=20)
                sess.post(
                    f"{base_url}/api/method/helpdesk.helpdesk.doctype.hd_ticket_template.api.get_one",
                    json={"name": "Default"},
                    timeout=15,
                )
            except requests.RequestException:
                pass

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(_warm_one, range(2)))
    except requests.RequestException:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run typed EduOSS control-plane bootstrap & probe commands.")
    parser.add_argument(
        "command",
        choices=(
            "ensure-minio",
            "provision-minio-iam",
            "check-lakehouse",
            "seed-sis",
            "build-snapshots",
            "check-superset",
            "seed-superset",
            "check-openmetadata",
            "seed-openmetadata",
            "sync-openmetadata-mlmodels",
            "check-frappe",
            "seed-frappe",
            "configure-frappe-oidc",
            "configure-frappe-email",
            "warm-frappe",
            "check-mlflow",
            "provision-tabularis",
        ),
    )
    parser.add_argument("--scale", choices=("ci", "full"), default="full", help="Synthetic SIS scale for seed-sis")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed for seed-sis")
    args = parser.parse_args(argv)
    if args.command == "ensure-minio":
        ensure_minio_buckets()
        return 0
    if args.command == "provision-minio-iam":
        subprocess.run([sys.executable, "-m", "eduoss.services.minio_iam", "--apply"], cwd=REPO_ROOT, check=True)
        return 0
    if args.command == "check-lakehouse":
        return 0 if check_lakehouse_complete() else 1
    if args.command == "seed-sis":
        run_seed_sis(scale=args.scale, seed=args.seed)
        return 0
    if args.command == "build-snapshots":
        run_build_snapshots()
        return 0
    if args.command == "check-superset":
        return 0 if check_superset_ready() else 1
    if args.command == "seed-superset":
        _run_repo_script("04-bi-and-analytics/superset/bootstrap_superset.py")
        return 0
    if args.command == "check-openmetadata":
        return 0 if check_openmetadata_ready() else 1
    if args.command == "seed-openmetadata":
        _run_repo_script("03-data-governance/scripts/load_openmetadata_governance.py")
        return 0
    if args.command == "sync-openmetadata-mlmodels":
        _run_repo_script("03-data-governance/scripts/load_openmetadata_governance.py", ["--mlmodels-only"])
        return 0
    if args.command == "check-frappe":
        return 0 if check_frappe_seeded() else 1
    if args.command == "seed-frappe":
        _run_repo_script("05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py")
        return 0
    if args.command == "configure-frappe-oidc":
        _run_repo_script("05-service-delivery-and-pm/ticketing/configure_oidc.py")
        return 0
    if args.command == "configure-frappe-email":
        _run_repo_script("05-service-delivery-and-pm/ticketing/configure_email.py")
        return 0
    if args.command == "warm-frappe":
        warm_frappe_workers()
        return 0
    if args.command == "check-mlflow":
        return 0 if check_mlflow_ready() else 1
    if args.command == "provision-tabularis":
        provision_tabularis_from_env()
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
