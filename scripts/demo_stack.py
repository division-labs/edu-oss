#!/usr/bin/env python3
"""One-command turnkey Portal + Dex OIDC demo stack launcher (`make demo-up`, `make down`)."""

from __future__ import annotations

import argparse
import io
import ipaddress
import json
import os
import platform
import shutil
import re
import socket
import subprocess
import sys
import time
import urllib.request
import warnings
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.console_ui import StepProgress
from scripts.provision_schema import (
    ProfileName,
    load_provision_config,
    provision_to_env_overrides,
    resolve_profiles,
)
from scripts.runtime_env import (
    ALL_PROD_PROFILES,
    cleanup_managed_user_workspaces,
    compose_cmd,
    detect_nvidia_gpu_and_runtime,
    parse_env_file,
    resolve_local_ca_verify,
    resolve_ollama_topology,
    uses_local_postgres_ods,
)
from scripts.runtime_env import (
    docker_exec as _docker_exec,
)
from scripts.runtime_env import (
    wait_for_container_healthy as _wait_for_container_healthy,
)
from scripts.runtime_env import (
    wait_for_exited_zero as _wait_for_exited_zero,
)
from scripts.stop_stack import stop_compose_stacks
from scripts.transition_standup import export_caddy_root_ca

DEMO_PROJECT = "eduoss_demo"
DEMO_PROFILES = ("ods", "demo-auth", "admin", "ide", "mail-demo")
PROD_COMPOSE_FILE = "deploy/docker-compose.prod.yml"
DEV_COMPOSE_FILE = "deploy/docker-compose.dev.yml"
DEFAULT_DEMO_TLS_DIR = Path.home() / ".eduoss" / "demo-tls"
_DEMO_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})


def resolve_lan_hostname() -> str:
    """Resolve a lowercase RFC 3986 `.local` mDNS hostname for cross-device LAN development."""
    raw = ""
    if sys.platform == "darwin":
        res = subprocess.run(
            ["scutil", "--get", "LocalHostName"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            raw = res.stdout.strip()
    if not raw:
        raw = socket.gethostname().split(".", 1)[0].strip()
    cleaned = re.sub(r"[^a-z0-9-]", "-", raw.lower()).strip("-") or "localhost"
    return cleaned if cleaned == "localhost" else f"{cleaned}.local"


def sync_demo_localhost_redirect(domain: str, *, tls_dir: Path | None = None) -> Path:
    """Maintain a demo-only `localhost -> https://<domain>` redirect when bound to a non-loopback host."""
    target = (tls_dir or DEFAULT_DEMO_TLS_DIR).expanduser().resolve()
    sites_dir = target / "demo-sites"
    sites_dir.mkdir(parents=True, exist_ok=True)
    redir_file = sites_dir / "localhost-redirect.caddy"
    norm = domain.strip().lower()
    if norm and norm not in _DEMO_LOOPBACK_HOSTS:
        redir_file.write_text(
            "localhost {\n"
            "\ttls internal\n"
            f"\tredir https://{norm}{{uri}} temporary\n"
            "}\n",
            encoding="utf-8",
        )
        if os.name != "nt":
            os.chmod(redir_file, 0o644)
    elif redir_file.exists():
        redir_file.unlink()
    return redir_file


def build_demo_env(
    env_map: dict[str, str],
    extra_profiles: tuple[str, ...] = (),
    config_overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    """Merge .env + host environment + --config overrides with turnkey Portal + Dex OIDC defaults."""
    merged = {**env_map, **os.environ, **(config_overrides or {})}
    domain = (merged.get("EDUOSS_DOMAIN") or "localhost").strip().lower() or "localhost"
    profiles: list[str] = []
    raw_profiles = merged.get("COMPOSE_PROFILES", "")
    default_profiles = extra_profiles if extra_profiles else DEMO_PROFILES
    for item in [*raw_profiles.split(","), *default_profiles]:
        cleaned = item.strip()
        if cleaned and cleaned not in profiles:
            profiles.append(cleaned)
    if not profiles:
        profiles = list(DEMO_PROFILES)

    tls_mode = (merged.get("EDUOSS_TLS_MODE") or "internal").strip() or "internal"
    base_url = (merged.get("EDUOSS_BASE_URL") or f"https://{domain}").rstrip("/")
    oidc_client_id = (merged.get("OIDC_CLIENT_ID") or "eduoss-portal").strip() or "eduoss-portal"
    eduoss_env = (merged.get("EDUOSS_ENV") or "demo").strip() or "demo"
    sec_profile = (
        merged.get("EDUOSS_SECURITY_PROFILE") or ("standup" if eduoss_env == "production" else "demo")
    ).strip() or "demo"
    is_dev_or_demo = eduoss_env != "production" and sec_profile != "standup"
    oidc_secret = (
        merged.get("OIDC_CLIENT_SECRET")
        or ("change_me_oidc_client_secret" if is_dev_or_demo else "")
    ).strip()
    source_mode = (merged.get("SOURCE_MODE") or "synthetic").strip() or "synthetic"
    source_erp = merged["SOURCE_ERP"].strip() if "SOURCE_ERP" in merged else ""
    ingestion_target = (merged.get("INGESTION_TARGET") or "postgres_ods").strip() or "postgres_ods"
    ingestion_tier = (merged.get("INGESTION_TIER") or "3").strip() or "3"
    local_ods_needed = uses_local_postgres_ods(
        {**merged, "SOURCE_MODE": source_mode, "INGESTION_TARGET": ingestion_target}
    )
    if local_ods_needed and "ods" not in profiles:
        profiles.insert(0, "ods")
    elif not local_ods_needed and "ods" in profiles:
        profiles = [p for p in profiles if p != "ods"]
    oidc_issuer_url = (merged.get("OIDC_ISSUER_URL") or f"{base_url}/dex").strip()
    is_dex_issuer = oidc_issuer_url.rstrip("/").endswith("/dex") or "://dex:" in oidc_issuer_url

    raw_sis_host = (merged.get("SIS_POSTGRES_HOST") or "").strip()
    effective_sis_host = (
        "sis-postgres"
        if raw_sis_host.lower() in {"", "127.0.0.1", "localhost", "::1"}
        else raw_sis_host
    )
    raw_ods_host = (merged.get("ODS_POSTGRES_HOST") or "").strip()
    effective_ods_host = (
        "sis-postgres"
        if raw_ods_host.lower() in {"127.0.0.1", "localhost", "::1"}
        else raw_ods_host
    )

    defaults = {
        "SIS_POSTGRES_HOST": effective_sis_host,
        "ODS_POSTGRES_HOST": effective_ods_host,
        "EDUOSS_ENV": eduoss_env,
        "EDUOSS_SECURITY_PROFILE": sec_profile,
        "EDUOSS_ML_ENABLED": "true" if "ml" in profiles else "false",
        "EDUOSS_REQUIRE_MFA": (merged.get("EDUOSS_REQUIRE_MFA") or ("true" if sec_profile == "standup" else "false")).strip(),
        "TABULARIS_ANALYST_ALLOW_HIGH_RISK": (
            merged.get("TABULARIS_ANALYST_ALLOW_HIGH_RISK") or ("false" if sec_profile == "standup" else "true")
        ).strip(),
        "COMPOSE_PROFILES": ",".join(profiles),
        "SOURCE_MODE": source_mode,
        "SOURCE_ERP": source_erp,
        "INGESTION_TARGET": ingestion_target,
        "INGESTION_TIER": ingestion_tier,
        "EDUOSS_DOMAIN": domain,
        "EDUOSS_SITE_ADDRESS": (merged.get("EDUOSS_SITE_ADDRESS") or domain).strip() or domain,
        "EDUOSS_TLS_MODE": tls_mode,
        "EDUOSS_BASE_URL": base_url,
        "EDUOSS_PULL_POLICY": (merged.get("EDUOSS_PULL_POLICY") or "missing").strip() or "missing",
        "EDUOSS_OLLAMA_UPSTREAM": (
            merged.get("EDUOSS_OLLAMA_UPSTREAM")
            or ("ollama:11434" if "gpu" in profiles else "host.docker.internal:11434")
        ).strip(),
        "EDUOSS_ALLOW_CPU_FALLBACK": (merged.get("EDUOSS_ALLOW_CPU_FALLBACK") or "true").strip(),
        "OIDC_ISSUER_URL": oidc_issuer_url,
        "OIDC_CLIENT_ID": oidc_client_id,
        "OIDC_CLIENT_SECRET": oidc_secret,
        "OAUTH2_PROXY_SKIP_OIDC_DISCOVERY": (
            merged.get("OAUTH2_PROXY_SKIP_OIDC_DISCOVERY") or ("true" if is_dex_issuer else "false")
        ).strip(),
        "OAUTH2_PROXY_LOGIN_URL": (
            merged.get("OAUTH2_PROXY_LOGIN_URL") or (f"{base_url}/dex/auth" if is_dex_issuer else "")
        ).strip(),
        "OAUTH2_PROXY_REDEEM_URL": (
            merged.get("OAUTH2_PROXY_REDEEM_URL") or ("http://dex:5556/dex/token" if is_dex_issuer else "")
        ).strip(),
        "OAUTH2_PROXY_OIDC_JWKS_URL": (
            merged.get("OAUTH2_PROXY_OIDC_JWKS_URL") or ("http://dex:5556/dex/keys" if is_dex_issuer else "")
        ).strip(),
        "OAUTH2_PROXY_REDIRECT_URL": (merged.get("OAUTH2_PROXY_REDIRECT_URL") or f"{base_url}/oauth2/callback").strip(),
        "OAUTH2_PROXY_APPROVAL_PROMPT": (merged.get("OAUTH2_PROXY_APPROVAL_PROMPT") or "auto").strip(),
        "OAUTH2_PROXY_SSL_INSECURE_SKIP_VERIFY": (
            merged.get("OAUTH2_PROXY_SSL_INSECURE_SKIP_VERIFY") or ("true" if tls_mode == "internal" else "false")
        ).strip(),
        "COOKBOOK_PUBLIC_URL": (merged.get("COOKBOOK_PUBLIC_URL") or f"{base_url}/cookbook").strip(),
        "SUPERSET_PUBLIC_URL": (merged.get("SUPERSET_PUBLIC_URL") or f"{base_url}/superset").strip(),
        "FRAPPE_PUBLIC_URL": (merged.get("FRAPPE_PUBLIC_URL") or f"{base_url}/helpdesk").strip(),
        "OPENMETADATA_PUBLIC_URL": (merged.get("OPENMETADATA_PUBLIC_URL") or f"{base_url}/governance").strip(),
        "DAGSTER_PUBLIC_URL": (merged.get("DAGSTER_PUBLIC_URL") or f"{base_url}/dagster").strip(),
        "EDUAI_PUBLIC_URL": (merged.get("EDUAI_PUBLIC_URL") or f"{base_url}/eduai").strip(),
        "TABULARIS_PUBLIC_URL": (merged.get("TABULARIS_PUBLIC_URL") or base_url).strip(),
        "TABULARIS_ALLOWED_ORIGINS": (merged.get("TABULARIS_ALLOWED_ORIGINS") or base_url).strip(),
        "TABULARIS_WEB_PROXY_SECRET": (
            merged.get("TABULARIS_WEB_PROXY_SECRET")
            or ("change_me_tabularis_proxy_secret_32chars" if is_dev_or_demo else "")
        ).strip(),
        "TABULARIS_PROVISIONING_TOKEN": (
            merged.get("TABULARIS_PROVISIONING_TOKEN")
            or ("change_me_tabularis_provisioning_token_32chars" if is_dev_or_demo else "")
        ).strip(),
    }
    if is_dev_or_demo:
        defaults.update(
            {
                "SIS_POSTGRES_PASSWORD": (merged.get("SIS_POSTGRES_PASSWORD") or "change_me_local_oltp").strip(),
                "MINIO_ROOT_PASSWORD": (merged.get("MINIO_ROOT_PASSWORD") or "change_me_local_minio").strip(),
                "SUPERSET_DB_PASSWORD": (merged.get("SUPERSET_DB_PASSWORD") or "change_me_superset_db").strip(),
                "SUPERSET_SECRET_KEY": (merged.get("SUPERSET_SECRET_KEY") or "change_me_superset_secret_key").strip(),
                "SUPERSET_PASSWORD": (merged.get("SUPERSET_PASSWORD") or "admin").strip(),
                "FRAPPE_DB_ROOT_PASSWORD": (merged.get("FRAPPE_DB_ROOT_PASSWORD") or "admin").strip(),
                "FRAPPE_PASSWORD": (merged.get("FRAPPE_PASSWORD") or "admin").strip(),
                "OM_DB_PASSWORD": (merged.get("OM_DB_PASSWORD") or "openmetadata_local_pw").strip(),
                "MLFLOW_DB_PASSWORD": (merged.get("MLFLOW_DB_PASSWORD") or "change_me_mlflow_db").strip(),
                "TABULARIS_SECRET_KEY": (merged.get("TABULARIS_SECRET_KEY") or "change_me_tabularis_secret_key_16").strip(),
                "BACKUP_GPG_PASSPHRASE": (merged.get("BACKUP_GPG_PASSPHRASE") or "change_me_backup_gpg_passphrase").strip(),
                "KEYCLOAK_ADMIN_PASSWORD": (merged.get("KEYCLOAK_ADMIN_PASSWORD") or "change_me_keycloak_admin").strip(),
                "OAUTH2_PROXY_COOKIE_SECRET": (
                    merged.get("OAUTH2_PROXY_COOKIE_SECRET") or "Y2hhbmdlX21lXzMyX2J5dGVfY29va2llX3NlY3JldCE="
                ).strip(),
                "MINIO_BRONZE_WRITER_ACCESS_KEY": (merged.get("MINIO_BRONZE_WRITER_ACCESS_KEY") or "eduoss-bronze-writer").strip(),
                "MINIO_BRONZE_WRITER_SECRET_KEY": (merged.get("MINIO_BRONZE_WRITER_SECRET_KEY") or "demo_bronze_writer_secret_2026").strip(),
                "MINIO_GOLD_READER_ACCESS_KEY": (merged.get("MINIO_GOLD_READER_ACCESS_KEY") or "eduoss-gold-reader").strip(),
                "MINIO_GOLD_READER_SECRET_KEY": (merged.get("MINIO_GOLD_READER_SECRET_KEY") or "demo_gold_reader_secret_2026").strip(),
                "MINIO_GOLD_WRITER_ACCESS_KEY": (merged.get("MINIO_GOLD_WRITER_ACCESS_KEY") or "eduoss-gold-writer").strip(),
                "MINIO_GOLD_WRITER_SECRET_KEY": (merged.get("MINIO_GOLD_WRITER_SECRET_KEY") or "demo_gold_writer_secret_2026").strip(),
                "MINIO_BACKUP_WRITER_ACCESS_KEY": (merged.get("MINIO_BACKUP_WRITER_ACCESS_KEY") or "eduoss-backup-writer").strip(),
                "MINIO_BACKUP_WRITER_SECRET_KEY": (merged.get("MINIO_BACKUP_WRITER_SECRET_KEY") or "demo_backup_writer_secret_2026").strip(),
                "MINIO_ML_PIPELINE_ACCESS_KEY": (merged.get("MINIO_ML_PIPELINE_ACCESS_KEY") or "eduoss-ml-pipeline").strip(),
                "MINIO_ML_PIPELINE_SECRET_KEY": (merged.get("MINIO_ML_PIPELINE_SECRET_KEY") or "demo_ml_pipeline_secret_2026").strip(),
            }
        )
    merged.update(defaults)
    return merged


def _load_env_file(repo_root: Path) -> dict[str, str]:
    return parse_env_file(repo_root / ".env")


def _compose_cmd(
    repo_root: Path,
    profiles: tuple[str, ...] = DEMO_PROFILES,
    project: str = DEMO_PROJECT,
    extra_compose_files: tuple[str, ...] = (),
) -> list[str]:
    return compose_cmd(
        repo_root,
        PROD_COMPOSE_FILE,
        profiles=profiles,
        project=project,
        extra_compose_files=extra_compose_files,
    )


def _container_name(service: str, project: str = DEMO_PROJECT) -> str:
    return f"{project}-{service}-1"


def _bootstrap_compose_files(repo_root: Path, dev_mount: bool = False) -> tuple[str, ...]:
    if dev_mount and (repo_root / DEV_COMPOSE_FILE).is_file():
        return (DEV_COMPOSE_FILE,)
    return ()


def _run_bootstrap(
    repo_root: Path,
    env: dict[str, str],
    args: list[str],
    *,
    env_vars: dict[str, str] | None = None,
    check: bool = True,
    dev_mount: bool = False,
    ui: StepProgress | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute an ephemeral `eduoss-bootstrap` job container on `eduoss_data_internal` and auto-remove."""
    cmd = [
        *_compose_cmd(
            repo_root,
            profiles=("bootstrap",),
            extra_compose_files=_bootstrap_compose_files(repo_root, dev_mount=dev_mount),
        ),
        "run",
        "--rm",
        "--no-deps",
    ]
    for key, val in (env_vars or {}).items():
        cmd.extend(["-e", f"{key}={val}"])
    cmd.extend(["bootstrap", *args])
    if ui is not None:
        return ui.run(cmd, cwd=repo_root, env=env, check=check)
    return subprocess.run(cmd, cwd=repo_root, env=env, text=True, check=check)


def _stage_a_services(
    active_profiles: tuple[str, ...],
    mem_gib: float | None,
    *,
    include_local_ods: bool = True,
) -> list[str]:
    """Return Stage A services; on >=10 GiB VMs pre-start slow non-DuckDB DB/init services concurrently."""
    services = ["sis-postgres", "minio", "dagster-webserver"] if include_local_ods else ["minio", "dagster-webserver"]
    if mem_gib is None or mem_gib >= 10.0:
        services.extend(
            [
                "superset-db",
                "openmetadata-mysql",
                "openmetadata-elasticsearch",
                "frappe-mariadb",
                "frappe-redis-cache",
                "frappe-redis-queue",
                "frappe-create-site",
                "dex",
            ]
        )
        if "ml" in active_profiles:
            services.append("mlflow-db")
    return services


def _get_docker_mem_gib() -> float | None:
    res = subprocess.run(
        ["docker", "info", "--format", "{{.MemTotal}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return None
    raw = res.stdout.strip()
    try:
        mem_bytes = int(raw)
    except ValueError:
        return None
    return mem_bytes / (1024**3) if mem_bytes > 0 else None


def _recommended_duckdb_mem_limit(mem_gib: float | None, configured: str | None = None) -> str:
    if configured and configured.strip():
        return configured.strip()
    if mem_gib is not None:
        if mem_gib < 5.5:
            return "900MB"
        if mem_gib < 9.5:
            return "1200MB"
    return "1500MB"


def _seed_demo_if_needed(
    repo_root: Path,
    env: dict[str, str],
    scale: str,
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> bool:
    pg_ctr = _container_name("sis-postgres")
    app_ctr = _container_name("dagster-webserver")

    pg_user = env.get("SIS_POSTGRES_USER", "sis_admin")
    pg_pw_file = (env.get("SIS_POSTGRES_PASSWORD_FILE") or "").strip()
    pg_pw = (
        Path(pg_pw_file).read_text(encoding="utf-8").strip()
        if (pg_pw_file and Path(pg_pw_file).is_file())
        else env.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp")
    )
    pg_db = env.get("SIS_POSTGRES_DB", "sis_oltp")
    pg_env = {"PGPASSWORD": pg_pw}
    duckdb_mem_limit = env.get("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB")
    elt_env = {
        "EDUOSS_DUCKDB_MEM_LIMIT": duckdb_mem_limit,
        "EDUOSS_DBT_THREADS": env.get("EDUOSS_DBT_THREADS", "2"),
    }
    skip_synthetic = (
        env.get("EDUOSS_ENV", "demo").strip().lower() == "production"
        or env.get("EDUOSS_SECURITY_PROFILE", "demo").strip().lower() == "standup"
        or env.get("SOURCE_MODE", "synthetic").strip().lower() == "campus"
        or (repo_root / "data" / ".campus_initialized").is_file()
    )

    def _provision_minio_and_check_state() -> tuple[int, bool]:
        if ui is not None:
            ui.update("Creating MinIO buckets & scoped IAM accounts")
        elif ui is None:
            print("==> [2/5] Ensuring MinIO buckets & scoped IAM service accounts, checking Postgres SIS state...")
        minio_pw_file = (env.get("MINIO_ROOT_PASSWORD_FILE") or "").strip()
        minio_root_pw = (
            Path(minio_pw_file).read_text(encoding="utf-8").strip()
            if (minio_pw_file and Path(minio_pw_file).is_file())
            else env.get("MINIO_ROOT_PASSWORD", "change_me_local_minio")
        )
        minio_admin_env = {
            "MINIO_ROOT_USER": env.get("MINIO_ROOT_USER", "minioadmin"),
            "MINIO_ROOT_PASSWORD": minio_root_pw,
            "MINIO_BRONZE_WRITER_ACCESS_KEY": env.get("MINIO_BRONZE_WRITER_ACCESS_KEY", ""),
            "MINIO_BRONZE_WRITER_SECRET_KEY": env.get("MINIO_BRONZE_WRITER_SECRET_KEY", ""),
            "MINIO_GOLD_READER_ACCESS_KEY": env.get("MINIO_GOLD_READER_ACCESS_KEY", ""),
            "MINIO_GOLD_READER_SECRET_KEY": env.get("MINIO_GOLD_READER_SECRET_KEY", ""),
            "MINIO_GOLD_WRITER_ACCESS_KEY": env.get("MINIO_GOLD_WRITER_ACCESS_KEY", ""),
            "MINIO_GOLD_WRITER_SECRET_KEY": env.get("MINIO_GOLD_WRITER_SECRET_KEY", ""),
            "MINIO_BACKUP_WRITER_ACCESS_KEY": env.get("MINIO_BACKUP_WRITER_ACCESS_KEY", ""),
            "MINIO_BACKUP_WRITER_SECRET_KEY": env.get("MINIO_BACKUP_WRITER_SECRET_KEY", ""),
            "MINIO_ML_PIPELINE_ACCESS_KEY": env.get("MINIO_ML_PIPELINE_ACCESS_KEY", ""),
            "MINIO_ML_PIPELINE_SECRET_KEY": env.get("MINIO_ML_PIPELINE_SECRET_KEY", ""),
        }
        _run_bootstrap(repo_root, env, ["ensure-minio"], env_vars=minio_admin_env, dev_mount=dev_mount, ui=ui)
        _run_bootstrap(
            repo_root,
            env,
            ["provision-minio-iam"],
            env_vars=minio_admin_env,
            check=False,
            dev_mount=dev_mount,
            ui=ui,
        )

        if skip_synthetic or not uses_local_postgres_ods(env):
            p_count = 0
        else:
            cnt_res = subprocess.run(
                [
                    "docker",
                    "exec",
                    "-e",
                    f"PGPASSWORD={pg_pw}",
                    pg_ctr,
                    "psql",
                    "-U",
                    pg_user,
                    "-d",
                    pg_db,
                    "-tAc",
                    "SELECT COUNT(*) FROM sis_person_identity;",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            p_count = int(cnt_res.stdout.strip() or "0") if cnt_res.returncode == 0 else 0
        lakehouse_db = repo_root / "data" / "university_lakehouse.duckdb"
        lh_complete = False
        if lakehouse_db.exists():
            chk = _run_bootstrap(repo_root, env, ["check-lakehouse"], check=False, dev_mount=dev_mount)
            lh_complete = chk.returncode == 0
        return p_count, lh_complete

    if ui is not None:
        with ui.step("Provisioning MinIO buckets & checking SIS state", done_label="MinIO & SIS state verified"):
            person_count, lakehouse_complete = _provision_minio_and_check_state()
    else:
        person_count, lakehouse_complete = _provision_minio_and_check_state()

    bi_db = repo_root / "data" / "bi" / "university_lakehouse_bi.duckdb"
    analyst_db = repo_root / "data" / "analyst" / "university_lakehouse_analyst.duckdb"
    fresh_seed = (not skip_synthetic and person_count == 0) or (not skip_synthetic and not lakehouse_complete)

    def _run_seed_or_snapshot() -> None:
        if fresh_seed:
            if ui is None:
                print(
                    f"==> [3/5] Seeding synthetic SIS (--scale {scale}), applying RLS/RBAC, and running dlt + dbt build (DuckDB limit={duckdb_mem_limit})..."
                )
            if person_count == 0:
                if ui is not None:
                    ui.update(f"Loading synthetic SIS (--scale {scale})")
                _run_bootstrap(
                    repo_root,
                    env,
                    ["seed-sis", "--scale", scale, "--seed", "42"],
                    dev_mount=dev_mount,
                    ui=ui,
                )
                _docker_exec(
                    pg_ctr,
                    ["psql", "-v", "ON_ERROR_STOP=1", "-U", pg_user, "-d", pg_db],
                    stdin_path=repo_root / "01-oltp-olap-and-dba/sql/rls_policies.sql",
                    env_vars=pg_env,
                    ui=ui,
                )
                dev_users_sql = repo_root / "01-oltp-olap-and-dba/sql/rls_dev_test_users.sql"
                if (
                    dev_users_sql.is_file()
                    and env.get("EDUOSS_ENV", "demo").strip().lower() != "production"
                    and env.get("EDUOSS_SECURITY_PROFILE", "demo").strip().lower() != "standup"
                ):
                    _docker_exec(
                        pg_ctr,
                        ["psql", "-v", "ON_ERROR_STOP=1", "-U", pg_user, "-d", pg_db],
                        stdin_path=dev_users_sql,
                        env_vars=pg_env,
                        ui=ui,
                    )
                _docker_exec(
                    pg_ctr,
                    ["psql", "-v", "ON_ERROR_STOP=1", "-U", pg_user, "-d", pg_db],
                    stdin_path=repo_root / "01-oltp-olap-and-dba/sql/analyst_rbac_roles.sql",
                    env_vars=pg_env,
                    ui=ui,
                )
            if ui is not None:
                ui.update("Running dlt Bronze ingestion")
            _clean_dlt_staging_dirs(repo_root)
            _docker_exec(app_ctr, ["python", "02-elt-and-orchestration/ingestion/dlt_sis_bronze.py"], env_vars=elt_env, ui=ui)
            _docker_exec(app_ctr, ["python", "02-elt-and-orchestration/ingestion/dlt_external_sources.py"], env_vars=elt_env, ui=ui)
            _docker_exec(app_ctr, ["python", "02-elt-and-orchestration/orchestration/assets_public_enrichment.py"], env_vars=elt_env, ui=ui)
            if ui is not None:
                ui.update("Running dbt build across Silver/Gold/Semantic layers")
            _docker_exec(
                app_ctr,
                ["bash", "-lc", "cd /app/02-elt-and-orchestration/university_analytics && (test -d dbt_packages/dbt_utils || dbt deps) && dbt build"],
                env_vars=elt_env,
                ui=ui,
            )
            if ui is not None:
                ui.update("Building L1/L2 BI & Analyst DuckDB snapshots + exporting Gold Parquet to MinIO")
            _run_bootstrap(repo_root, env, ["build-snapshots"], env_vars=elt_env, dev_mount=dev_mount, ui=ui)
            _docker_exec(
                app_ctr,
                [
                    "python",
                    "-c",
                    "import sys; sys.path.insert(0, '/app/02-elt-and-orchestration'); "
                    "from dagster import build_asset_context; "
                    "from orchestration.definitions import gold_marts_to_minio_parquet; "
                    "gold_marts_to_minio_parquet(build_asset_context())",
                ],
                env_vars={
                    **elt_env,
                    "MINIO_ENDPOINT": "http://minio:9000",
                    "MINIO_GOLD_WRITER_ACCESS_KEY": env.get("MINIO_GOLD_WRITER_ACCESS_KEY", ""),
                    "MINIO_GOLD_WRITER_SECRET_KEY": env.get("MINIO_GOLD_WRITER_SECRET_KEY", ""),
                },
                check=False,
                ui=ui,
            )
        elif lakehouse_complete and (not bi_db.exists() or not analyst_db.exists()):
            if ui is None:
                print("==> [3/5] Building L1/L2 BI & Analyst DuckDB snapshots...")
            _run_bootstrap(repo_root, env, ["build-snapshots"], env_vars=elt_env, dev_mount=dev_mount, ui=ui)
        elif ui is None:
            print("==> [3/5] Existing SIS/lakehouse state (or campus/production mode); skipping synthetic seed.")

    if ui is not None:
        seed_label = (
            f"Seeding synthetic SIS (--scale {scale}), dlt & dbt build"
            if fresh_seed
            else (
                "Building BI DuckDB snapshot"
                if (lakehouse_complete and not bi_db.exists())
                else ("Skipping synthetic SIS (campus/production mode)" if skip_synthetic else "Checking existing synthetic SIS & BI DuckDB")
            )
        )
        seed_done = (
            f"Lakehouse seeded & dbt built (--scale {scale})"
            if fresh_seed
            else (
                "BI DuckDB snapshot ready"
                if (lakehouse_complete and not bi_db.exists())
                else ("Campus/production data boundary preserved" if skip_synthetic else "Existing SIS & BI DuckDB verified")
            )
        )
        with ui.step(seed_label, done_label=seed_done):
            _run_seed_or_snapshot()
    else:
        _run_seed_or_snapshot()
    return fresh_seed


def _bootstrap_superset(
    repo_root: Path,
    env: dict[str, str],
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    sup_ctr = _container_name("superset")
    _wait_for_container_healthy(sup_ctr, timeout_s=180)
    sup_env = {
        "SUPERSET_USER": env.get("SUPERSET_USER", "admin"),
        "SUPERSET_PASSWORD": env.get("SUPERSET_PASSWORD", "admin"),
    }
    sup_chk = _run_bootstrap(repo_root, env, ["check-superset"], env_vars=sup_env, check=False, dev_mount=dev_mount)
    if sup_chk.returncode != 0:
        if ui is not None:
            ui.update("Bootstrapping Superset dashboards & RLS")
        _docker_exec(sup_ctr, ["superset", "db", "upgrade"], ui=ui)
        _docker_exec(
            sup_ctr,
            [
                "superset",
                "fab",
                "create-admin",
                "--username",
                env.get("SUPERSET_USER", "admin"),
                "--firstname",
                "Admin",
                "--lastname",
                "User",
                "--email",
                "admin@eduoss.local",
                "--password",
                env.get("SUPERSET_PASSWORD", "admin"),
            ],
            check=False,
            ui=ui,
        )
        _docker_exec(sup_ctr, ["superset", "init"], ui=ui)
        _run_bootstrap(repo_root, env, ["seed-superset"], env_vars=sup_env, dev_mount=dev_mount, ui=ui)


def _bootstrap_openmetadata(
    repo_root: Path,
    env: dict[str, str],
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    app_ctr = _container_name("dagster-webserver")
    om_ctr = _container_name("openmetadata-server")
    _wait_for_container_healthy(om_ctr, timeout_s=240)
    om_chk = _run_bootstrap(repo_root, env, ["check-openmetadata"], check=False, dev_mount=dev_mount)
    if om_chk.returncode != 0:
        if ui is not None:
            ui.update("Loading OpenMetadata governance & lineage")
        _docker_exec(
            app_ctr,
            [
                "bash",
                "-lc",
                "cd /app/02-elt-and-orchestration/university_analytics && test -f target/run_results.json || ((test -d dbt_packages/dbt_utils || dbt deps) && dbt test)",
            ],
            env_vars={"EDUOSS_DUCKDB_MEM_LIMIT": env.get("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB")},
            check=False,
            ui=ui,
        )
        _run_bootstrap(repo_root, env, ["seed-openmetadata"], dev_mount=dev_mount, ui=ui)


def _ensure_frappe_nltk_corpora(frappe_ctr: str) -> None:
    """Populate lightweight NLTK corpora into shared frappe_sites volume (best-effort when online)."""
    chk = subprocess.run(
        ["docker", "exec", frappe_ctr, "test", "-d", "/home/frappe/frappe-bench/sites/nltk_data/corpora/brown"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if chk.returncode == 0:
        return
    try:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as out_zip:
            for subdir, url in (
                ("taggers", "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/taggers/averaged_perceptron_tagger_eng.zip"),
                ("tokenizers", "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/tokenizers/punkt_tab.zip"),
                ("corpora", "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/corpora/brown.zip"),
            ):
                with urllib.request.urlopen(url, timeout=15) as resp:
                    raw = resp.read()
                with zipfile.ZipFile(io.BytesIO(raw)) as src:
                    for info in src.infolist():
                        out_zip.writestr(f"{subdir}/{info.filename}", src.read(info.filename))
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                frappe_ctr,
                "python3",
                "-c",
                "import io, sys, zipfile; zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())).extractall('/home/frappe/frappe-bench/sites/nltk_data')",
            ],
            input=buf.getvalue(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError):
        pass


def _bootstrap_frappe(
    repo_root: Path,
    env: dict[str, str],
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    frappe_init_ctr = _container_name("frappe-create-site")
    frappe_web_ctr = _container_name("frappe-frontend")
    frappe_backend_ctr = _container_name("frappe-backend")
    _wait_for_exited_zero(frappe_init_ctr, timeout_s=420)
    _wait_for_container_healthy(frappe_web_ctr, timeout_s=180)
    _ensure_frappe_nltk_corpora(frappe_backend_ctr)
    fr_env = {
        "FRAPPE_USER": env.get("FRAPPE_USER", "Administrator"),
        "FRAPPE_PASSWORD": env.get("FRAPPE_PASSWORD", "admin"),
    }
    fr_chk = _run_bootstrap(repo_root, env, ["check-frappe"], env_vars=fr_env, check=False, dev_mount=dev_mount)
    if fr_chk.returncode != 0:
        if ui is not None:
            ui.update("Seeding Frappe Helpdesk & Kanban board")
        _run_bootstrap(repo_root, env, ["seed-frappe"], env_vars=fr_env, dev_mount=dev_mount, ui=ui)
    _run_bootstrap(
        repo_root,
        env,
        ["configure-frappe-oidc"],
        check=False,
        env_vars={
            **fr_env,
            "EDUOSS_ENV": env.get("EDUOSS_ENV", "demo"),
            "OIDC_ISSUER_URL": env.get("OIDC_ISSUER_URL", "https://localhost/dex"),
            "OIDC_CLIENT_ID": env.get("OIDC_CLIENT_ID", "eduoss-portal"),
            "OIDC_CLIENT_SECRET": env.get("OIDC_CLIENT_SECRET", "change_me_oidc_client_secret"),
        },
        dev_mount=dev_mount,
        ui=ui,
    )
    if "mail-demo" in env.get("COMPOSE_PROFILES", "").split(",") or env.get("EDUOSS_EMAIL_MODE") in {"mailpit_demo", "campus_relay"}:
        _run_bootstrap(
            repo_root,
            env,
            ["configure-frappe-email"],
            check=False,
            env_vars={
                **fr_env,
                "EDUOSS_EMAIL_MODE": env.get("EDUOSS_EMAIL_MODE", "mailpit_demo"),
                "EMAIL_INTAKE_ADDRESS": env.get("EMAIL_INTAKE_ADDRESS", "ir-helpdesk@eduoss.local"),
            },
            dev_mount=dev_mount,
            ui=ui,
        )
    _run_bootstrap(repo_root, env, ["warm-frappe"], check=False, env_vars=fr_env, dev_mount=dev_mount, ui=ui)


def _bootstrap_tabularis(
    repo_root: Path,
    env: dict[str, str],
    fresh_seed: bool,
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    tab_ctr = _container_name("tabularis")
    tab_analyst_ctr = _container_name("tabularis-analyst")
    if fresh_seed:
        if ui is not None:
            ui.update("Syncing Tabularis DuckDB & connections")
        subprocess.run(
            [*_compose_cmd(repo_root), "up", "-d", "--no-deps", "--force-recreate", "tabularis", "tabularis-analyst"],
            cwd=repo_root,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    _wait_for_container_healthy(tab_ctr, timeout_s=180)
    _docker_exec(tab_ctr, ["/usr/local/bin/eduoss-sync-duckdb.sh"], check=False, ui=ui)
    _wait_for_container_healthy(tab_analyst_ctr, timeout_s=180)
    _docker_exec(tab_analyst_ctr, ["/usr/local/bin/eduoss-sync-duckdb.sh"], check=False, ui=ui)
    _provision_tabularis_connections(repo_root, env, ui=ui, dev_mount=dev_mount)


def _bootstrap_ml(
    repo_root: Path,
    env: dict[str, str],
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> bool:
    """Seed MLflow 3.x Model Registry (Gateway DFW + Retention Lifecycle), GenAI Prompts & RAG baseline."""
    mlflow_ctr = _container_name("mlflow")
    mlflow_probe = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Status}}", mlflow_ctr],
        capture_output=True,
        text=True,
        check=False,
    )
    if mlflow_probe.returncode != 0:
        return False

    _wait_for_container_healthy(mlflow_ctr, timeout_s=180)
    ml_env = {
        "DUCKDB_PATH": "/app/data/bi/university_lakehouse_bi.duckdb",
        "MLFLOW_TRACKING_URI": "http://mlflow:5000/mlflow",
        "MLFLOW_S3_ENDPOINT_URL": "http://minio:9000",
        "MINIO_ENDPOINT": "http://minio:9000",
        "MINIO_ML_PIPELINE_ACCESS_KEY": env.get("MINIO_ML_PIPELINE_ACCESS_KEY", ""),
        "MINIO_ML_PIPELINE_SECRET_KEY": env.get("MINIO_ML_PIPELINE_SECRET_KEY", ""),
    }
    dag_ctr = _container_name("dagster-webserver")
    eduai_ctr = _container_name("eduai")

    ml_chk = _run_bootstrap(repo_root, env, ["check-mlflow"], check=False, dev_mount=dev_mount)
    if ml_chk.returncode != 0:
        if ui is not None:
            ui.update("Seeding MLflow models (Gateway DFW & Retention Lifecycle)")
        with ThreadPoolExecutor(max_workers=2) as ml_pool:
            f_dfw = ml_pool.submit(
                _docker_exec,
                dag_ctr,
                ["python", "/app/04-bi-and-analytics/ml/gateway_dfw_xgboost.py", "--no-write-to-duckdb"],
                env_vars=ml_env,
                check=False,
                ui=ui,
            )
            ret_pq = repo_root / "data" / "exports" / "ml" / "student_retention_lifecycle.parquet"
            f_ret = (
                ml_pool.submit(
                    _docker_exec,
                    dag_ctr,
                    [
                        "python",
                        "/app/04-bi-and-analytics/ml/student_retention_lifecycle_xgboost.py",
                        "--parquet",
                        "/app/data/exports/ml/student_retention_lifecycle.parquet",
                    ],
                    env_vars=ml_env,
                    check=False,
                    ui=ui,
                )
                if ret_pq.is_file()
                else None
            )
            f_dfw.result()
            if f_ret is not None:
                f_ret.result()

    if ui is not None:
        ui.update("Syncing EduAI prompt catalog, agent version & RAG eval baseline into MLflow 3.x")
    _docker_exec(
        eduai_ctr,
        [
            "python",
            "-c",
            "import sys; sys.path.insert(0, '/app/04-bi-and-analytics/ai_assistant'); "
            "from prompt_registry import get_prompt_catalog; "
            "from mlflow_genai import register_eduai_agent_version, sync_catalog_to_mlflow_prompts; "
            "cat = get_prompt_catalog(); "
            "mid = register_eduai_agent_version(cat); "
            "sync_catalog_to_mlflow_prompts(cat, alias='production', agent_model_id=mid)",
        ],
        env_vars={"MLFLOW_TRACKING_URI": "http://mlflow:5000/mlflow"},
        check=False,
        ui=ui,
    )
    if ml_chk.returncode != 0:
        _docker_exec(
            eduai_ctr,
            ["python", "/app/scripts/eval_cookbook_rag.py", "--modes", "fts5", "--mlflow"],
            env_vars={"MLFLOW_TRACKING_URI": "http://mlflow:5000/mlflow"},
            check=False,
            ui=ui,
        )
    return True


def _bootstrap_consoles(
    repo_root: Path,
    env: dict[str, str],
    fresh_seed: bool,
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    if ui is None:
        print("==> [4/5] Bootstrapping Superset, OpenMetadata, Frappe Helpdesk, Tabularis & MLflow in parallel...")
    else:
        ui.update("Bootstrapping Superset, OpenMetadata, Frappe, Tabularis & MLflow in parallel")

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [
            pool.submit(_bootstrap_superset, repo_root, env, ui, dev_mount=dev_mount),
            pool.submit(_bootstrap_openmetadata, repo_root, env, ui, dev_mount=dev_mount),
            pool.submit(_bootstrap_frappe, repo_root, env, ui, dev_mount=dev_mount),
            pool.submit(_bootstrap_tabularis, repo_root, env, fresh_seed, ui, dev_mount=dev_mount),
        ]
        f_ml = pool.submit(_bootstrap_ml, repo_root, env, ui, dev_mount=dev_mount)
        for fut in futures:
            fut.result()
        ml_seeded = bool(f_ml.result())

    if ml_seeded:
        if ui is not None:
            ui.update("Syncing MLflow @champion models into OpenMetadata /mlmodels")
        _run_bootstrap(repo_root, env, ["sync-openmetadata-mlmodels"], check=False, dev_mount=dev_mount, ui=ui)

    if ui is not None:
        ui.update("Verifying EduOSS Cookbook static site")
    _docker_exec(
        _container_name("eduai"),
        ["python", "/app/05-service-delivery-and-pm/ticketing/build_cookbook.py"],
        check=False,
        ui=ui,
    )


def _provision_tabularis_connections(
    repo_root: Path,
    env: dict[str, str],
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    """Provision full Tabularis (Admin) and isolated IR-only Tabularis (Analyst)."""
    _run_bootstrap(
        repo_root,
        env,
        ["provision-tabularis"],
        env_vars={
            "SIS_POSTGRES_DB": env.get("SIS_POSTGRES_DB", "sis_oltp"),
            "SIS_POSTGRES_USER": env.get("SIS_POSTGRES_USER", "sis_admin"),
            "SIS_POSTGRES_PASSWORD": env.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
            "TABULARIS_PUBLIC_URL": env.get("TABULARIS_PUBLIC_URL", "https://localhost"),
            "TABULARIS_WEB_PROXY_SECRET": env.get("TABULARIS_WEB_PROXY_SECRET", "change_me_tabularis_proxy_secret_32chars"),
        },
        check=True,
        dev_mount=dev_mount,
        ui=ui,
    )


def _open_browser(url: str) -> None:
    system = platform.system()
    if system == "Windows":
        startfile = getattr(os, "startfile", None)
        if startfile is not None:
            startfile(url)
    elif system == "Darwin" and shutil.which("open"):
        subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif system == "Linux":
        opener = shutil.which("wslview") or shutil.which("xdg-open")
        if opener:
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _local_image_exists(image_ref: str) -> bool:
    res = subprocess.run(
        ["docker", "image", "inspect", image_ref],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return res.returncode == 0


def _ensure_demo_images(
    repo_root: Path,
    env: dict[str, str],
    profiles: tuple[str, ...],
    *,
    build: bool,
    ui: StepProgress | None = None,
) -> None:
    """Pull prebuilt GHCR & upstream images first; build unique custom images sequentially without tag races."""
    cfg_cmd = [*_compose_cmd(repo_root, profiles=profiles), "config", "--format", "json"]
    cfg_res = subprocess.run(cfg_cmd, cwd=repo_root, env=env, capture_output=True, text=True, check=False)
    services_map: dict[str, dict[str, object]] = {}
    if cfg_res.returncode == 0 and cfg_res.stdout.strip():
        try:
            loaded = json.loads(cfg_res.stdout)
            raw_services = loaded.get("services") if isinstance(loaded, dict) else None
            if isinstance(raw_services, dict):
                services_map = raw_services
        except json.JSONDecodeError:
            services_map = {}

    def _run_cmd(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        if ui is not None:
            return ui.run(cmd, cwd=repo_root, env=env, check=check)
        return subprocess.run(cmd, cwd=repo_root, env=env, check=check, text=True)

    if build:
        seen_imgs: set[str] = set()
        unique_build: list[str] = []
        for svc_name, svc_cfg in services_map.items():
            if not isinstance(svc_cfg, dict) or not svc_cfg.get("build"):
                continue
            img = str(svc_cfg.get("image") or svc_name).strip()
            if img not in seen_imgs:
                seen_imgs.add(img)
                unique_build.append(svc_name)
        if unique_build:
            if ui is None:
                print("==> [0/5] Building unique local custom images: " + ", ".join(unique_build))
            else:
                ui.update("Building " + ", ".join(unique_build))
            _run_cmd([*_compose_cmd(repo_root, profiles=profiles), "build", *unique_build], check=True)
        return

    pull_policy = (env.get("EDUOSS_PULL_POLICY") or "missing").strip().lower() or "missing"
    if pull_policy == "never":
        return

    missing_services: list[str] = []
    for svc_name, svc_cfg in services_map.items():
        if not isinstance(svc_cfg, dict):
            continue
        img = str(svc_cfg.get("image") or "").strip()
        if img and not _local_image_exists(img):
            missing_services.append(svc_name)

    if pull_policy == "always" or missing_services:
        if ui is None:
            print(f"==> [0/5] Pulling prebuilt GHCR & upstream container images (pull_policy={pull_policy})...")
        else:
            ui.update(f"Pulling images (policy={pull_policy})")
        if pull_policy == "always":
            pull_cmd = [*_compose_cmd(repo_root, profiles=profiles), "pull", "--policy", "always"]
            res = _run_cmd(pull_cmd, check=False)
            if res.returncode != 0:
                raise RuntimeError(
                    "Failed to pull latest GHCR/upstream images. "
                    "If GHCR returned unauthorized on a public image, run 'docker logout ghcr.io' and retry."
                )
        else:
            pull_cmd = [*_compose_cmd(repo_root, profiles=profiles), "pull", "--ignore-pull-failures", *missing_services]
            _run_cmd(pull_cmd, check=False)

    seen_fallback_imgs: set[str] = set()
    fallback_build: list[str] = []
    for svc_name, svc_cfg in services_map.items():
        if not isinstance(svc_cfg, dict):
            continue
        img = str(svc_cfg.get("image") or "").strip()
        if svc_cfg.get("build") and img and not _local_image_exists(img) and img not in seen_fallback_imgs:
            seen_fallback_imgs.add(img)
            fallback_build.append(svc_name)
    if fallback_build:
        if ui is None:
            print(
                "   ⚠️  Prebuilt image(s) unavailable from registry; building locally for: "
                + ", ".join(fallback_build)
            )
        else:
            ui.note("Prebuilt image(s) unavailable from registry; building locally for: " + ", ".join(fallback_build))
        _run_cmd([*_compose_cmd(repo_root, profiles=profiles), "build", *fallback_build], check=True)


def _resolve_demo_context(
    repo_root: Path,
    *,
    scale: str = "full",
    dry_run: bool = False,
    config_path: Path | None = None,
    extra_profiles: tuple[str, ...] = (),
    duckdb_memory_limit: str | None = None,
    ollama_model: str | None = None,
    pull_policy: str | None = None,
    host: str | None = None,
) -> tuple[dict[str, str], tuple[str, ...], str, Path | None, float | None]:
    """Load `.env` + provision manifest + hardware-aware profiles without side effects."""
    file_env = _load_env_file(repo_root)
    mem_gib = None if dry_run else _get_docker_mem_gib()
    resolved_cfg_path = config_path
    if resolved_cfg_path is None:
        raw_cfg_env = (file_env.get("PROVISION_CONFIG") or os.environ.get("PROVISION_CONFIG", "")).strip()
        if raw_cfg_env:
            resolved_cfg_path = Path(raw_cfg_env)

    provision_env: dict[str, str] = {}
    provision_profiles: tuple[str, ...] = ()
    effective_scale = scale
    prov_mode = "demo"
    if resolved_cfg_path is not None:
        prov_cfg = load_provision_config(resolved_cfg_path)
        prov_mode = prov_cfg.mode
        provision_env = provision_to_env_overrides(prov_cfg, detected_mem_gib=mem_gib)
        provision_profiles = tuple(p for p in provision_env.get("COMPOSE_PROFILES", "").split(",") if p)
        if scale == "full":
            effective_scale = prov_cfg.runtime.seed_scale

    base_profiles = DEMO_PROFILES if (resolved_cfg_path is None or prov_mode == "demo") else ()
    raw_profiles = [*base_profiles, *provision_profiles, *extra_profiles]
    if resolved_cfg_path is None:
        known_set = frozenset({"ods", "demo-auth", "idp-mfa", "admin", "ide", "ml", "gpu", "decider", "mail-demo"})
        known_profiles: list[ProfileName] = []
        for p in raw_profiles:
            if p in known_set:
                known_profiles.append(cast("ProfileName", p))
        resolved_profiles = resolve_profiles(known_profiles, detected_mem_gib=mem_gib)
        merged_profiles = tuple(dict.fromkeys([*resolved_profiles, *raw_profiles]))
    else:
        merged_profiles = tuple(dict.fromkeys(raw_profiles))
    host_clean = (host or "").strip().lower()
    if host_clean in {"lan", "auto"}:
        host_clean = resolve_lan_hostname()
    if host_clean:
        provision_env = {
            **provision_env,
            "EDUOSS_DOMAIN": host_clean,
            "EDUOSS_SITE_ADDRESS": host_clean,
            "EDUOSS_BASE_URL": f"https://{host_clean}",
        }
    env = build_demo_env(file_env, extra_profiles=merged_profiles, config_overrides=provision_env)
    if ollama_model:
        env["OLLAMA_MODEL"] = ollama_model.strip()
    if pull_policy:
        env["EDUOSS_PULL_POLICY"] = pull_policy.strip()

    active_profiles = tuple(p for p in env["COMPOSE_PROFILES"].split(",") if p)
    return env, active_profiles, effective_scale, resolved_cfg_path, mem_gib


def _gpu_overlay_files(
    repo_root: Path,
    active_profiles: tuple[str, ...],
    *,
    dry_run: bool = False,
) -> tuple[str, ...]:
    if "gpu" not in active_profiles or dry_run:
        return ()
    overlay_rel = "deploy/docker-compose.gpu-nvidia.yml"
    if not (repo_root / overlay_rel).is_file():
        return ()
    _, has_nvidia_runtime = detect_nvidia_gpu_and_runtime()
    return (overlay_rel,) if has_nvidia_runtime else ()


def _is_demo_loopback_tls(env: dict[str, str]) -> bool:
    """Return True only when running demo mode with internal TLS on localhost/127.0.0.1."""
    return (
        (env.get("EDUOSS_ENV") or "demo").strip().lower() == "demo"
        and (env.get("EDUOSS_SECURITY_PROFILE") or "demo").strip().lower() == "demo"
        and (env.get("EDUOSS_TLS_MODE") or "internal").strip().lower() == "internal"
        and (env.get("EDUOSS_DOMAIN") or "localhost").strip().lower() in _DEMO_LOOPBACK_HOSTS
    )


def ensure_demo_local_ca(
    tls_dir: Path | None = None,
    *,
    rotate: bool = False,
) -> dict[str, Path]:
    """Ensure a persistent user-local ECDSA Root CA and Caddy PKI snippet exist outside the repo."""
    target = (tls_dir or DEFAULT_DEMO_TLS_DIR).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(target, 0o700)

    cert_path = target / "root.crt"
    key_path = target / "root.key"
    caddy_snip = target / "demo-pki.caddy"

    needs_regen = rotate or not cert_path.is_file() or not key_path.is_file()
    if not needs_regen:
        try:
            existing = x509.load_pem_x509_certificate(cert_path.read_bytes())
            bc = existing.extensions.get_extension_for_class(x509.BasicConstraints).value
            if bc.path_length == 0:
                needs_regen = True
        except (OSError, ValueError, x509.ExtensionNotFound):
            needs_regen = True

    if needs_regen:
        private_key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.now(UTC)
        subject = issuer = x509.Name(
            [
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "EduOSS Local Demo"),
                x509.NameAttribute(NameOID.COMMON_NAME, "EduOSS Demo Local Authority"),
            ]
        )
        ski = x509.SubjectKeyIdentifier.from_public_key(private_key.public_key())
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(private_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(ski, critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
                critical=False,
            )
            .sign(private_key, hashes.SHA256())
        )
        key_bytes = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        cert_bytes = cert.public_bytes(serialization.Encoding.PEM)
        key_path.write_bytes(key_bytes)
        if os.name != "nt":
            os.chmod(key_path, 0o600)
        cert_path.write_bytes(cert_bytes)
        if os.name != "nt":
            os.chmod(cert_path, 0o644)

    caddy_snip.write_text(
        "pki {\n"
        "\tca local {\n"
        "\t\troot {\n"
        "\t\t\tformat pem_file\n"
        "\t\t\tcert /etc/caddy/demo-ca/root.crt\n"
        "\t\t\tkey /etc/caddy/demo-ca/root.key\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
        encoding="utf-8",
    )
    if os.name != "nt":
        os.chmod(caddy_snip, 0o644)
    return {"dir": target, "cert": cert_path, "key": key_path, "caddy": caddy_snip}


def _is_loopback_or_lan_demo_host(domain: str) -> bool:
    """Return True only for loopback, `.local` mDNS LAN hosts, or private RFC 1918 IPs (never public domains)."""
    host = domain.strip().lower().strip("[]")
    if host in {"", "localhost", "127.0.0.1", "::1"} or host.endswith((".localhost", ".local")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def _is_demo_internal_tls(env: dict[str, str]) -> bool:
    """Return True when running demo mode with internal TLS on loopback or a local LAN dev host."""
    return (
        (env.get("EDUOSS_ENV") or "demo").strip().lower() == "demo"
        and (env.get("EDUOSS_SECURITY_PROFILE") or "demo").strip().lower() == "demo"
        and (env.get("EDUOSS_TLS_MODE") or "internal").strip().lower() == "internal"
        and _is_loopback_or_lan_demo_host(env.get("EDUOSS_DOMAIN") or "localhost")
    )


def _demo_tls_overlay_files(
    repo_root: Path,
    env: dict[str, str],
    *,
    dry_run: bool = False,
) -> tuple[str, ...]:
    if not _is_demo_internal_tls(env):
        return ()
    overlay_rel = "deploy/docker-compose.demo-tls.yml"
    if not (repo_root / overlay_rel).is_file():
        return ()
    tls_dir = Path(env.get("EDUOSS_DEMO_TLS_DIR") or DEFAULT_DEMO_TLS_DIR)
    if not dry_run:
        paths = ensure_demo_local_ca(tls_dir)
        sync_demo_localhost_redirect(env.get("EDUOSS_DOMAIN", "localhost"), tls_dir=paths["dir"])
        env["EDUOSS_DEMO_TLS_DIR"] = str(paths["dir"])
    else:
        env.setdefault("EDUOSS_DEMO_TLS_DIR", str(tls_dir))
    return (overlay_rel,)


def _cert_matches_eduoss_demo_ca(cert: x509.Certificate) -> bool:
    """Return True only when both Subject and Issuer match EduOSS Local Demo Authority."""
    def _attrs(name: x509.Name) -> tuple[str | None, str | None]:
        orgs = name.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)
        cns = name.get_attributes_for_oid(NameOID.COMMON_NAME)
        return (
            str(orgs[0].value) if orgs else None,
            str(cns[0].value) if cns else None,
        )

    expected = ("EduOSS Local Demo", "EduOSS Demo Local Authority")
    return _attrs(cert.subject) == expected and _attrs(cert.issuer) == expected


def _cleanup_stale_macos_demo_ca_certs(
    keep_cert: Path | None = None,
    *,
    login_keychain: Path | None = None,
) -> list[str]:
    """Delete superseded EduOSS Demo Local Authority certs from login.keychain-db only."""
    if platform.system() != "Darwin":
        return []
    kc = login_keychain or (Path.home() / "Library" / "Keychains" / "login.keychain-db")
    if not kc.is_file():
        return []

    keep_fp: str | None = None
    if keep_cert is not None and keep_cert.is_file():
        try:
            active_cert = x509.load_pem_x509_certificate(keep_cert.read_bytes())
            keep_fp = active_cert.fingerprint(hashes.SHA256()).hex().upper()
        except ValueError:
            keep_fp = None

    res = subprocess.run(
        ["security", "find-certificate", "-a", "-c", "EduOSS Demo Local Authority", "-p", str(kc)],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []

    deleted: list[str] = []
    marker = "-----BEGIN CERTIFICATE-----"
    for block in res.stdout.split(marker):
        if not block.strip():
            continue
        pem_bytes = (marker + block).encode("utf-8")
        try:
            cert = x509.load_pem_x509_certificate(pem_bytes)
        except ValueError:
            continue
        if not _cert_matches_eduoss_demo_ca(cert):
            continue
        fp = cert.fingerprint(hashes.SHA256()).hex().upper()
        if keep_fp is not None and fp == keep_fp:
            continue
        del_res = subprocess.run(
            ["security", "delete-certificate", "-Z", fp, str(kc)],
            capture_output=True,
            text=True,
            check=False,
        )
        if del_res.returncode == 0:
            deleted.append(fp)
    return deleted


def _ensure_macos_login_keychain_trust(ca_cert: Path) -> tuple[bool, str | None]:
    """Trust the local demo Root CA in macOS user login keychain (no sudo); returns (trusted, fallback_hint)."""
    if platform.system() != "Darwin" or not ca_cert.is_file():
        return False, None
    login_kc = Path.home() / "Library" / "Keychains" / "login.keychain-db"
    _cleanup_stale_macos_demo_ca_certs(keep_cert=ca_cert, login_keychain=login_kc)
    verify = subprocess.run(
        ["security", "verify-cert", "-c", str(ca_cert), "-p", "basic"],
        capture_output=True,
        text=True,
        check=False,
    )
    if verify.returncode == 0:
        return True, None
    add_cmd = ["security", "add-trusted-cert", "-r", "trustRoot", "-k", str(login_kc), str(ca_cert)]
    add_res = subprocess.run(add_cmd, capture_output=True, text=True, check=False)
    if add_res.returncode == 0:
        reverify = subprocess.run(
            ["security", "verify-cert", "-c", str(ca_cert), "-p", "basic"],
            capture_output=True,
            text=True,
            check=False,
        )
        if reverify.returncode == 0:
            return True, None
    return False, f"Trust Demo Root CA once in Keychain: {' '.join(add_cmd)}"


def _macos_ca_trust_hint(repo_root: Path, env: dict[str, str]) -> str | None:
    """Export Caddy's internal Root CA on macOS and ensure/explain trust for Safari."""
    if platform.system() != "Darwin":
        return None
    tls_mode = (env.get("EDUOSS_TLS_MODE") or "internal").strip().lower()
    if tls_mode != "internal":
        return None
    if _is_demo_loopback_tls(env) and (env.get("EDUOSS_DEMO_TLS_DIR") or "").strip():
        demo_cert = Path(env["EDUOSS_DEMO_TLS_DIR"]) / "root.crt"
        if demo_cert.is_file():
            trusted, hint = _ensure_macos_login_keychain_trust(demo_cert)
            return None if trusted else hint
    try:
        res = export_caddy_root_ca(repo_root=repo_root, project_name=DEMO_PROJECT)
    except OSError:
        return None
    ca_path = str(res.get("ca_cert_path") or "")
    if not res.get("exported") or not ca_path or not Path(ca_path).is_file():
        return None
    verify = subprocess.run(
        ["security", "verify-cert", "-c", ca_path, "-p", "basic"],
        capture_output=True,
        text=True,
        check=False,
    )
    if verify.returncode == 0:
        return None
    return (
        "Trust Caddy Root CA once for Safari (run): "
        f"sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain {ca_path}"
    )


def demo_up(
    repo_root: Path = REPO_ROOT,
    scale: str = "full",
    open_browser: bool = True,
    build: bool = False,
    dry_run: bool = False,
    config_path: Path | None = None,
    extra_profiles: tuple[str, ...] = (),
    duckdb_memory_limit: str | None = None,
    ollama_model: str | None = None,
    pull_policy: str | None = None,
    dev_mount: bool = False,
    host: str | None = None,
) -> dict[str, object]:
    r"""Bring up the unified turnkey Portal stack (Caddy + Dex OIDC + all consoles + Tabularis)."""
    if not dry_run and not _load_env_file(repo_root):
        subprocess.run([sys.executable, str(repo_root / "scripts" / "eduoss_cli.py"), "bootstrap"], cwd=repo_root, check=True)

    env, active_profiles, effective_scale, resolved_cfg_path, mem_gib = _resolve_demo_context(
        repo_root,
        scale=scale,
        dry_run=dry_run,
        config_path=config_path,
        extra_profiles=extra_profiles,
        duckdb_memory_limit=duckdb_memory_limit,
        ollama_model=ollama_model,
        pull_policy=pull_policy,
        host=host,
    )
    extra_compose = (
        *_gpu_overlay_files(repo_root, active_profiles, dry_run=dry_run),
        *_demo_tls_overlay_files(repo_root, env, dry_run=dry_run),
    )
    if not dry_run and not env.get("OLLAMA_MODEL"):
        topo = resolve_ollama_topology(
            eduoss_env=env.get("EDUOSS_ENV", "demo"),
            security_profile=env.get("EDUOSS_SECURITY_PROFILE", "demo"),
            configured_upstream=env.get("EDUOSS_OLLAMA_UPSTREAM", ""),
            configured_model=env.get("OLLAMA_MODEL", ""),
            gpu_profile_requested="gpu" in active_profiles,
            allow_cpu_fallback=env.get("EDUOSS_ALLOW_CPU_FALLBACK", "true").lower() not in {"0", "false", "no"},
        )
        env["OLLAMA_MODEL"] = str(topo["model"])
    cmd = [*_compose_cmd(repo_root, profiles=active_profiles, extra_compose_files=extra_compose), "up", "-d"]
    cmd.append("--build" if build else "--no-build")

    if dry_run:
        return {
            "dry_run": True,
            "project": DEMO_PROJECT,
            "profiles": list(active_profiles),
            "scale": effective_scale,
            "build": build,
            "pull_policy": env["EDUOSS_PULL_POLICY"],
            "config_path": str(resolved_cfg_path) if resolved_cfg_path else None,
            "command": cmd,
            "portal_url": f"{env['EDUOSS_BASE_URL']}/",
        }

    env["EDUOSS_DUCKDB_MEM_LIMIT"] = _recommended_duckdb_mem_limit(
        mem_gib, duckdb_memory_limit or env.get("EDUOSS_DUCKDB_MEM_LIMIT")
    )
    env.setdefault("EDUOSS_DBT_THREADS", "4" if (mem_gib is None or mem_gib >= 10.0) else "2")
    (repo_root / "data" / "bi").mkdir(parents=True, exist_ok=True)
    (repo_root / "data" / "analyst").mkdir(parents=True, exist_ok=True)
    (repo_root / "data" / "audit").mkdir(parents=True, exist_ok=True)
    (repo_root / "data" / "exports" / "ml").mkdir(parents=True, exist_ok=True)
    (repo_root / "workspace" / "sql").mkdir(parents=True, exist_ok=True)

    with StepProgress(
        "edu-oss Turnkey Portal Setup",
        total_steps=6,
        log_path=repo_root / "logs" / "eduoss-setup.log",
    ) as ui:
        if mem_gib is not None and mem_gib < 9.5:
            ui.note(
                f"Docker VM RAM is {mem_gib:.1f} GiB (12 GiB+ recommended); "
                f"using EDUOSS_DUCKDB_MEM_LIMIT={env['EDUOSS_DUCKDB_MEM_LIMIT']}."
            )

        img_label = "Building custom container images" if build else "Checking & pulling container images"
        img_done = "Custom container images built" if build else "Container images ready"
        with ui.step(img_label, done_label=img_done):
            _ensure_demo_images(
                repo_root,
                env,
                tuple(dict.fromkeys([*active_profiles, "bootstrap"])),
                build=build,
                ui=ui,
            )

        with ui.step("Starting core data services (MinIO, Dagster, optional Postgres ODS)", done_label="Core data services healthy"):
            stop_compose_stacks(action="stop")
            # Stage A: Start core data/ELT containers (and slow non-DuckDB DB/init services when RAM >= 10 GiB).
            include_local_ods = "ods" in active_profiles
            stage_a_cmd = [*_compose_cmd(repo_root, profiles=active_profiles), "up", "-d", "--no-build"]
            stage_a_cmd.extend(_stage_a_services(active_profiles, mem_gib, include_local_ods=include_local_ods))
            ui.run(stage_a_cmd, cwd=repo_root, env=env)
            ui.update("Waiting for core data service healthchecks")
            if include_local_ods:
                _wait_for_container_healthy(_container_name("sis-postgres"), timeout_s=120)
            _wait_for_container_healthy(_container_name("dagster-webserver"), timeout_s=180)

        fresh_seed = _seed_demo_if_needed(repo_root, env, scale=effective_scale, ui=ui, dev_mount=dev_mount)

        with ui.step("Starting unified Portal stack (Caddy, Dex, Superset, OpenMetadata, Frappe, Tabularis)", done_label="Unified Portal containers started"):
            up_cmd = [
                *_compose_cmd(repo_root, profiles=active_profiles, extra_compose_files=extra_compose),
                "up",
                "-d",
                "--no-build",
            ]
            ui.run(up_cmd, cwd=repo_root, env=env)
            ui.update("Waiting for Caddy HTTPS gateway")
            _wait_for_container_healthy(_container_name("caddy"), timeout_s=120)

        with ui.step("Bootstrapping consoles & verifying HTTPS/OIDC", done_label="Consoles & HTTPS/OIDC ready"):
            _bootstrap_consoles(repo_root, env, fresh_seed=fresh_seed, ui=ui, dev_mount=dev_mount)
            ui.update("Verifying Caddy HTTPS & Dex OIDC discovery")
            base_url = env["EDUOSS_BASE_URL"]
            domain = (env.get("EDUOSS_DOMAIN") or "localhost").strip().lower()
            is_remote_host = domain not in _DEMO_LOOPBACK_HOSTS
            tls_mode = (env.get("EDUOSS_TLS_MODE") or "internal").strip().lower()
            remote_ca_info: dict[str, object] = {}
            if is_remote_host and tls_mode == "internal":
                remote_ca_info = export_caddy_root_ca(repo_root, project_name=DEMO_PROJECT)
            ca_verify = resolve_local_ca_verify(repo_root, env)
            probe_verify: bool | str = ca_verify if isinstance(ca_verify, str) else False
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                try:
                    if is_remote_host and tls_mode == "internal" and not remote_ca_info.get("exported"):
                        remote_ca_info = export_caddy_root_ca(repo_root, project_name=DEMO_PROJECT)
                        ca_verify = resolve_local_ca_verify(repo_root, env)
                        probe_verify = ca_verify if isinstance(ca_verify, str) else False
                    with warnings.catch_warnings():
                        if probe_verify is False:
                            warnings.simplefilter("ignore")
                        hz = requests.get(f"{base_url}/caddy-healthz", verify=probe_verify, timeout=5)
                        disc = requests.get(f"{base_url}/dex/.well-known/openid-configuration", verify=probe_verify, timeout=5)
                    if hz.status_code == 200 and disc.status_code == 200:
                        break
                except requests.RequestException:
                    pass
                time.sleep(2)
            else:
                raise RuntimeError(f"Timed out waiting for {base_url}/caddy-healthz and /dex OIDC discovery.")

    portal_url = f"{base_url}/"
    if is_remote_host and tls_mode == "internal" and not remote_ca_info.get("exported"):
        remote_ca_info = export_caddy_root_ca(repo_root, project_name=DEMO_PROJECT)
    ca_hint = _macos_ca_trust_hint(repo_root, env)
    print()
    print("✅ edu-oss Turnkey Portal is LIVE!")
    print(f"   Landing Portal : {portal_url}")
    if ca_hint:
        print(f"   Safari TLS Tip : {ca_hint}")
    if is_remote_host:
        if remote_ca_info.get("exported"):
            print(f"   Remote Root CA : {remote_ca_info.get('ca_cert_path')}")
            if remote_ca_info.get("sha256_fingerprint"):
                print(f"   CA SHA-256     : {remote_ca_info.get('sha256_fingerprint')}")
        print("   Ollama Guard   : Lock down :11434 via `.venv/bin/python scripts/setup_center_node.py --platform auto --dry-run`")
        print(f"   Remote Verify  : make verify-remote BASE_URL={base_url}")
    print("   Demo Personas  : provost_user@eduoss.local / provost (Provost)")
    print("                    dean_eng_user@eduoss.local / deaneng (Dean)")
    print("                    ir_analyst@eduoss.local / analyst (Analyst)")
    print("                    admin@eduoss.local / admin (Admin / DBA)")
    print("   Spin Down      : make stop   (pause, keep state) | make down (remove containers, keep volumes)")
    print("   Refresh Images : make demo-pull  |  Factory Reset: make reset")

    if open_browser:
        _open_browser(portal_url)
    return {"dry_run": False, "project": DEMO_PROJECT, "portal_url": portal_url}


def demo_pull(
    repo_root: Path = REPO_ROOT,
    config_path: Path | None = None,
    extra_profiles: tuple[str, ...] = (),
) -> None:
    """Force-pull latest GHCR & upstream images for all active demo profiles."""
    env, active_profiles, _, _, _ = _resolve_demo_context(
        repo_root,
        config_path=config_path,
        extra_profiles=extra_profiles,
        pull_policy="always",
    )
    with (
        StepProgress(
            "edu-oss Container Image Pull",
            total_steps=1,
            log_path=repo_root / "logs" / "eduoss-setup.log",
        ) as ui,
        ui.step("Pulling latest GHCR & upstream container images", done_label="Latest container images pulled"),
    ):
        _ensure_demo_images(
            repo_root,
            env,
            tuple(dict.fromkeys([*active_profiles, "bootstrap"])),
            build=False,
            ui=ui,
        )


def _clean_dlt_staging_dirs(repo_root: Path) -> None:
    data_dir = repo_root / "data"
    for rel in (".dlt-staging", ".tmp"):
        target = data_dir / rel
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)


def _clean_demo_data_artifacts(repo_root: Path) -> None:
    from scripts.eduoss_cli import clean_runtime_data

    _clean_dlt_staging_dirs(repo_root)
    clean_runtime_data(repo_root)


def demo_down(repo_root: Path = REPO_ROOT, remove_volumes: bool = False, rotate_ca: bool = False) -> None:
    """Stop/remove the unified turnkey Portal stack (`eduoss_demo`)."""
    cmd = [*_compose_cmd(repo_root, profiles=ALL_PROD_PROFILES), "down"]
    if remove_volumes:
        cmd.append("-v")
    title = "edu-oss Turnkey Portal Reset" if remove_volumes else "edu-oss Turnkey Portal Stop"
    label = "Stopping containers & wiping demo volumes" if remove_volumes else "Stopping turnkey Portal containers"
    done = "Demo containers & volumes wiped" if remove_volumes else "Turnkey Portal containers stopped"
    with (
        StepProgress(
            title,
            total_steps=1,
            log_path=repo_root / "logs" / "eduoss-setup.log",
        ) as ui,
        ui.step(label, done_label=done),
    ):
        cleanup_managed_user_workspaces(remove=True)
        ui.run(cmd, cwd=repo_root, check=False)
        if remove_volumes:
            _clean_demo_data_artifacts(repo_root)
        if remove_volumes and rotate_ca:
            _cleanup_stale_macos_demo_ca_certs(keep_cert=None)
            tls_dir = Path(os.getenv("EDUOSS_DEMO_TLS_DIR") or DEFAULT_DEMO_TLS_DIR).expanduser()
            for fname in ("root.crt", "root.key", "demo-pki.caddy"):
                fpath = tls_dir / fname
                if fpath.is_file():
                    fpath.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage the turnkey edu-oss Portal + Dex OIDC demo stack.")
    parser.add_argument("action", choices=("up", "pull", "down", "reset"), help="Lifecycle action")
    parser.add_argument("--config", type=Path, default=None, help="Path to declarative eduoss.provision.json")
    parser.add_argument("--scale", choices=("ci", "full"), default="full", help="Synthetic SIS seed scale on first boot")
    parser.add_argument("--profiles", default="", help="Comma-separated extra Compose profiles (e.g. ml,gpu)")
    parser.add_argument("--memory-limit", default=None, help="Override EDUOSS_DUCKDB_MEM_LIMIT (e.g. 1200MB)")
    parser.add_argument("--ollama-model", default=None, help="Override OLLAMA_MODEL")
    parser.add_argument("--pull-policy", choices=("missing", "always", "never"), default=None, help="Override EDUOSS_PULL_POLICY")
    parser.add_argument("--no-open", action="store_true", help="Do not launch default browser after startup")
    parser.add_argument(
        "--build",
        action="store_true",
        help="Force rebuilding custom Docker images locally instead of pulling prebuilt GHCR images",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Overlay deploy/docker-compose.dev.yml (:ro local seeding script mounts into bootstrap container)",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Bind EDUOSS_DOMAIN / EDUOSS_BASE_URL for remote testing (e.g. mac-mini.local or demo.university.edu)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Return resolved configuration without mutating containers")
    parser.add_argument(
        "--rotate-ca",
        action="store_true",
        help="With `reset`, also delete the persistent demo Root CA in ~/.eduoss/demo-tls",
    )
    args = parser.parse_args()

    extra = tuple(p.strip() for p in args.profiles.split(",") if p.strip())
    if args.action == "up":
        dev_flag = bool(args.dev or os.getenv("EDUOSS_DEV_MOUNT", "").strip().lower() in {"1", "true", "yes"})
        demo_up(
            scale=args.scale,
            open_browser=not args.no_open,
            build=bool(args.build),
            dry_run=args.dry_run,
            config_path=args.config,
            extra_profiles=extra,
            duckdb_memory_limit=args.memory_limit,
            ollama_model=args.ollama_model,
            pull_policy=args.pull_policy,
            dev_mount=dev_flag,
            host=args.host,
        )
    elif args.action == "pull":
        demo_pull(config_path=args.config, extra_profiles=extra)
    elif args.action == "down":
        demo_down(remove_volumes=False)
    elif args.action == "reset":
        demo_down(remove_volumes=True, rotate_ca=bool(args.rotate_ca))
    return 0


if __name__ == "__main__":
    sys.exit(main())
