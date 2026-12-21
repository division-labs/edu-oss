#!/usr/bin/env python3
"""One-command turnkey Portal + Dex OIDC demo stack launcher (`make demo-up`, `make demo-down`)."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from typing import cast

import requests
import urllib3
from dotenv import dotenv_values

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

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
from scripts.stop_stack import stop_compose_stacks, stop_host_processes

DEMO_PROJECT = "eduoss_demo"
DEMO_PROFILES = ("demo-auth", "admin", "ide")
PROD_COMPOSE_FILE = "deploy/docker-compose.prod.yml"


def build_demo_env(env_map: dict[str, str], extra_profiles: tuple[str, ...] = ()) -> dict[str, str]:
    """Merge .env + host environment with turnkey Portal + Dex OIDC defaults."""
    merged = {**env_map, **os.environ}
    domain = (merged.get("EDUOSS_DOMAIN") or "localhost").strip() or "localhost"
    profiles: list[str] = []
    raw_profiles = merged.get("COMPOSE_PROFILES", "")
    for item in [*raw_profiles.split(","), *DEMO_PROFILES, *extra_profiles]:
        cleaned = item.strip()
        if cleaned and cleaned not in profiles:
            profiles.append(cleaned)

    tls_mode = (merged.get("EDUOSS_TLS_MODE") or "internal").strip() or "internal"
    base_url = (merged.get("EDUOSS_BASE_URL") or f"https://{domain}").rstrip("/")
    oidc_client_id = (merged.get("OIDC_CLIENT_ID") or "eduoss-portal").strip() or "eduoss-portal"
    oidc_secret = (merged.get("OIDC_CLIENT_SECRET") or "change_me_oidc_client_secret").strip()

    defaults = {
        "EDUOSS_ENV": "demo",
        "EDUOSS_SECURITY_PROFILE": (merged.get("EDUOSS_SECURITY_PROFILE") or "demo").strip() or "demo",
        "EDUOSS_ML_ENABLED": "true" if "ml" in profiles else "false",
        "EDUOSS_REQUIRE_MFA": (merged.get("EDUOSS_REQUIRE_MFA") or "false").strip() or "false",
        "TABULARIS_ANALYST_ALLOW_HIGH_RISK": (merged.get("TABULARIS_ANALYST_ALLOW_HIGH_RISK") or "true").strip() or "true",
        "COMPOSE_PROFILES": ",".join(profiles),
        "SOURCE_MODE": "synthetic",
        "SOURCE_ERP": "",
        "INGESTION_TARGET": "lakehouse",
        "INGESTION_TIER": "3",
        "EDUOSS_DOMAIN": domain,
        "EDUOSS_SITE_ADDRESS": (merged.get("EDUOSS_SITE_ADDRESS") or domain).strip() or domain,
        "EDUOSS_TLS_MODE": tls_mode,
        "EDUOSS_BASE_URL": base_url,
        "EDUOSS_PULL_POLICY": (merged.get("EDUOSS_PULL_POLICY") or "missing").strip() or "missing",
        "OIDC_ISSUER_URL": f"{base_url}/dex",
        "OIDC_CLIENT_ID": oidc_client_id,
        "OIDC_CLIENT_SECRET": oidc_secret,
        "OAUTH2_PROXY_SKIP_OIDC_DISCOVERY": "true",
        "OAUTH2_PROXY_LOGIN_URL": f"{base_url}/dex/auth",
        "OAUTH2_PROXY_REDEEM_URL": "http://dex:5556/dex/token",
        "OAUTH2_PROXY_OIDC_JWKS_URL": "http://dex:5556/dex/keys",
        "OAUTH2_PROXY_REDIRECT_URL": f"{base_url}/oauth2/callback",
        "OAUTH2_PROXY_APPROVAL_PROMPT": "auto",
        "OAUTH2_PROXY_SSL_INSECURE_SKIP_VERIFY": "true" if tls_mode == "internal" else "false",
        "COOKBOOK_PUBLIC_URL": f"{base_url}/cookbook",
        "SUPERSET_PUBLIC_URL": f"{base_url}/superset",
        "FRAPPE_PUBLIC_URL": f"{base_url}/helpdesk",
        "OPENMETADATA_PUBLIC_URL": f"{base_url}/governance",
        "DAGSTER_PUBLIC_URL": f"{base_url}/dagster",
        "EDUAI_PUBLIC_URL": f"{base_url}/eduai",
        "TABULARIS_PUBLIC_URL": base_url,
        "TABULARIS_ALLOWED_ORIGINS": base_url,
        "TABULARIS_WEB_PROXY_SECRET": (
            merged.get("TABULARIS_WEB_PROXY_SECRET") or "change_me_tabularis_proxy_secret_32chars"
        ).strip(),
        "TABULARIS_PROVISIONING_TOKEN": (
            merged.get("TABULARIS_PROVISIONING_TOKEN") or "change_me_tabularis_provisioning_token_32chars"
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
    merged.update(defaults)
    return merged


def _load_env_file(repo_root: Path) -> dict[str, str]:
    env_path = repo_root / ".env"
    if not env_path.is_file():
        return {}
    return {k: v for k, v in dotenv_values(env_path).items() if k and v is not None}


def _compose_cmd(repo_root: Path, profiles: tuple[str, ...] = DEMO_PROFILES, project: str = DEMO_PROJECT) -> list[str]:
    cmd = ["docker", "compose", "-f", str(repo_root / PROD_COMPOSE_FILE), "-p", project]
    for p in profiles:
        cmd.extend(["--profile", p])
    return cmd


def _container_name(service: str, project: str = DEMO_PROJECT) -> str:
    return f"{project}-{service}-1"


def _container_logs_tail(container: str, lines: int = 25) -> str:
    res = subprocess.run(
        ["docker", "logs", "--tail", str(lines), container],
        capture_output=True,
        text=True,
        check=False,
    )
    out = (res.stdout + "\n" + res.stderr).strip()
    return f"\n--- {container} last {lines} log lines ---\n{out}" if out else ""


def _wait_for_container_healthy(container: str, timeout_s: int = 180) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = subprocess.run(
            ["docker", "inspect", "--format", "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}", container],
            capture_output=True,
            text=True,
            check=False,
        )
        state = res.stdout.strip().lower()
        if state in {"healthy", "running"}:
            return
        if state in {"exited", "dead"}:
            raise RuntimeError(f"Container {container} stopped unexpectedly (state={state}).{_container_logs_tail(container)}")
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for container {container} to become healthy.{_container_logs_tail(container)}")


def _wait_for_exited_zero(container: str, timeout_s: int = 420) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Status}}:{{.State.ExitCode}}", container],
            capture_output=True,
            text=True,
            check=False,
        )
        raw = res.stdout.strip().lower()
        if raw == "exited:0":
            return
        if raw.startswith("exited:"):
            raise RuntimeError(f"Init container {container} failed ({raw}).")
        time.sleep(3)
    raise RuntimeError(f"Timed out waiting for init container {container}.")


def _docker_exec(
    container: str,
    cmd: list[str],
    stdin_path: Path | None = None,
    check: bool = True,
    env_vars: dict[str, str] | None = None,
    ui: StepProgress | None = None,
) -> subprocess.CompletedProcess[str]:
    full = ["docker", "exec"]
    for key, val in (env_vars or {}).items():
        full.extend(["-e", f"{key}={val}"])
    stdin_data: str | None = None
    if stdin_path is not None:
        full.append("-i")
        stdin_data = stdin_path.read_text(encoding="utf-8")
    full.extend([container, *cmd])
    if ui is not None:
        return ui.run(full, input_text=stdin_data, check=check)
    return subprocess.run(full, input=stdin_data, text=True, check=check)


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
) -> bool:
    pg_ctr = _container_name("sis-postgres")
    app_ctr = _container_name("dagster-webserver")

    pg_user = env.get("SIS_POSTGRES_USER", "sis_admin")
    pg_pw = env.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp")
    pg_db = env.get("SIS_POSTGRES_DB", "sis_oltp")
    pg_env = {"PGPASSWORD": pg_pw}
    duckdb_mem_limit = env.get("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB")
    elt_env = {"EDUOSS_DUCKDB_MEM_LIMIT": duckdb_mem_limit}

    def _provision_minio_and_check_state() -> tuple[int, bool]:
        if ui is not None:
            ui.update("Creating MinIO buckets & scoped IAM accounts")
        elif ui is None:
            print("==> [2/5] Ensuring MinIO buckets & scoped IAM service accounts, checking Postgres SIS state...")
        minio_admin_env = {
            "MINIO_ROOT_USER": env.get("MINIO_ROOT_USER", "minioadmin"),
            "MINIO_ROOT_PASSWORD": env.get("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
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
        _docker_exec(
            app_ctr,
            [
                "python",
                "-c",
                (
                    "import os; from minio import Minio; "
                    "from minio.versioningconfig import VersioningConfig, ENABLED; "
                    "c = Minio('minio:9000', access_key=os.getenv('MINIO_ROOT_USER', 'minioadmin'), "
                    "secret_key=os.getenv('MINIO_ROOT_PASSWORD', 'change_me_local_minio'), secure=False); "
                    "buckets = ('lakehouse-bronze','lakehouse-silver','lakehouse-gold','lakehouse-backups','lakehouse-ml-features','lakehouse-ml-models'); "
                    "[c.make_bucket(b) for b in buckets if not c.bucket_exists(b)]; "
                    "[c.set_bucket_versioning(b, VersioningConfig(ENABLED)) for b in ('lakehouse-gold','lakehouse-backups','lakehouse-ml-features','lakehouse-ml-models')]"
                ),
            ],
            env_vars=minio_admin_env,
            ui=ui,
        )
        _docker_exec(
            app_ctr,
            ["python", "scripts/provision_minio_iam.py", "--apply"],
            env_vars=minio_admin_env,
            check=False,
            ui=ui,
        )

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
            chk = subprocess.run(
                [
                    "docker",
                    "exec",
                    app_ctr,
                    "python",
                    "-c",
                    (
                        "import duckdb; con = duckdb.connect('/app/data/university_lakehouse.duckdb', read_only=True); "
                        "req = {('raw_sis','sis_financial_aid_events'),('raw_external','nsc_student_tracker'),('main_gold','mart_cds_enrollment_admissions'),('main_semantic','sem_enrollment_kpis')}; "
                        "have = set(con.execute(\"SELECT table_schema, table_name FROM information_schema.tables\").fetchall()); "
                        "assert req <= have"
                    ),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            lh_complete = chk.returncode == 0
        return p_count, lh_complete

    if ui is not None:
        with ui.step("Provisioning MinIO buckets & checking SIS state", done_label="MinIO & SIS state verified"):
            person_count, lakehouse_complete = _provision_minio_and_check_state()
    else:
        person_count, lakehouse_complete = _provision_minio_and_check_state()

    bi_db = repo_root / "data" / "university_lakehouse_bi.duckdb"
    fresh_seed = person_count == 0 or not lakehouse_complete

    def _run_seed_or_snapshot() -> None:
        if fresh_seed:
            if ui is None:
                print(
                    f"==> [3/5] Seeding synthetic SIS (--scale {scale}), applying RLS/RBAC, and running dlt + dbt build (DuckDB limit={duckdb_mem_limit})..."
                )
            if person_count == 0:
                if ui is not None:
                    ui.update(f"Loading synthetic SIS (--scale {scale})")
                _docker_exec(app_ctr, ["python", "01-oltp-olap-and-dba/scripts/load_synthetic_sis.py", "--scale", scale, "--seed", "42"], ui=ui)
                _docker_exec(
                    pg_ctr,
                    ["psql", "-v", "ON_ERROR_STOP=1", "-U", pg_user, "-d", pg_db],
                    stdin_path=repo_root / "01-oltp-olap-and-dba/sql/rls_policies.sql",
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
            _docker_exec(app_ctr, ["python", "02-elt-and-orchestration/ingestion/dlt_sis_bronze.py"], env_vars=elt_env, ui=ui)
            _docker_exec(app_ctr, ["python", "02-elt-and-orchestration/ingestion/dlt_external_sources.py"], env_vars=elt_env, ui=ui)
            if ui is not None:
                ui.update("Running dbt build across Silver/Gold/Semantic layers")
            _docker_exec(
                app_ctr,
                ["bash", "-lc", "cd /app/02-elt-and-orchestration/university_analytics && (test -d dbt_packages/dbt_utils || dbt deps) && dbt build"],
                env_vars=elt_env,
                ui=ui,
            )
            if ui is not None:
                ui.update("Building L1/L2 BI DuckDB snapshot")
            _docker_exec(
                app_ctr,
                [
                    "python",
                    "-c",
                    "import runpy; runpy.run_path('/app/04-bi-and-analytics/superset/bootstrap_superset.py')['build_bi_duckdb_snapshot']()",
                ],
                env_vars=elt_env,
                ui=ui,
            )
        elif not bi_db.exists():
            if ui is None:
                print("==> [3/5] Building L1/L2 BI DuckDB snapshot...")
            _docker_exec(
                app_ctr,
                [
                    "python",
                    "-c",
                    "import runpy; runpy.run_path('/app/04-bi-and-analytics/superset/bootstrap_superset.py')['build_bi_duckdb_snapshot']()",
                ],
                env_vars=elt_env,
                ui=ui,
            )
        elif ui is None:
            print("==> [3/5] Existing synthetic SIS and BI DuckDB detected; skipping re-seed.")

    if ui is not None:
        seed_label = (
            f"Seeding synthetic SIS (--scale {scale}), dlt & dbt build"
            if fresh_seed
            else ("Building BI DuckDB snapshot" if not bi_db.exists() else "Checking existing synthetic SIS & BI DuckDB")
        )
        seed_done = (
            f"Lakehouse seeded & dbt built (--scale {scale})"
            if fresh_seed
            else ("BI DuckDB snapshot ready" if not bi_db.exists() else "Existing SIS & BI DuckDB verified")
        )
        with ui.step(seed_label, done_label=seed_done):
            _run_seed_or_snapshot()
    else:
        _run_seed_or_snapshot()
    return fresh_seed


def _bootstrap_consoles(
    repo_root: Path,
    env: dict[str, str],
    fresh_seed: bool,
    ui: StepProgress | None = None,
) -> None:
    app_ctr = _container_name("dagster-webserver")
    sup_ctr = _container_name("superset")
    tab_ctr = _container_name("tabularis")
    tab_analyst_ctr = _container_name("tabularis-analyst")
    frappe_init_ctr = _container_name("frappe-create-site")
    frappe_web_ctr = _container_name("frappe-frontend")
    om_ctr = _container_name("openmetadata-server")

    if ui is None:
        print("==> [4/5] Bootstrapping Superset, OpenMetadata, Frappe Helpdesk & Tabularis...")
    else:
        ui.update("Waiting for Superset")
    _wait_for_container_healthy(sup_ctr, timeout_s=180)
    sup_chk = subprocess.run(
        [
            "docker",
            "exec",
            app_ctr,
            "python",
            "-c",
            (
                "import os, requests; "
                "r = requests.post('http://superset:8088/api/v1/security/login', "
                "json={'username': os.getenv('SUPERSET_USER','admin'), 'password': os.getenv('SUPERSET_PASSWORD','admin'), 'provider':'db'}, timeout=5); "
                "assert r.ok; tok = r.json()['access_token']; "
                "d = requests.get('http://superset:8088/api/v1/dashboard/eduoss-executive-command-center', headers={'Authorization': f'Bearer {tok}'}, timeout=5); "
                "assert d.ok"
            ),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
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
        _docker_exec(app_ctr, ["python", "04-bi-and-analytics/superset/bootstrap_superset.py"], ui=ui)

    if ui is not None:
        ui.update("Waiting for OpenMetadata")
    _wait_for_container_healthy(om_ctr, timeout_s=240)
    om_chk = subprocess.run(
        [
            "docker",
            "exec",
            app_ctr,
            "python",
            "-c",
            (
                "import base64, requests; "
                "pw = base64.b64encode(b'admin').decode(); "
                "tok = next((r.json()['accessToken'] for em in ('admin@open-metadata.org','admin@localhost','admin@eduoss.local') "
                "if (r := requests.post('http://openmetadata-server:8585/api/v1/users/login', json={'email':em,'password':pw}, timeout=5)).ok), ''); "
                "assert tok; "
                "hdrs = {'Authorization': f'Bearer {tok}'}; "
                "tot = requests.get('http://openmetadata-server:8585/api/v1/tables?limit=1', headers=hdrs, timeout=5).json()['paging']['total']; "
                "assert int(tot) >= 50; "
                "hits = requests.get('http://openmetadata-server:8585/api/v1/search/query?q=*&index=table_search_index&from=0&size=1', headers=hdrs, timeout=5).json()['hits']['total']['value']; "
                "assert int(hits) >= 50"
            ),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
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
        _docker_exec(app_ctr, ["python", "03-data-governance/scripts/load_openmetadata_governance.py"], ui=ui)

    if ui is not None:
        ui.update("Waiting for Frappe Helpdesk")
    _wait_for_exited_zero(frappe_init_ctr, timeout_s=420)
    _wait_for_container_healthy(frappe_web_ctr, timeout_s=180)
    fr_chk = subprocess.run(
        [
            "docker",
            "exec",
            app_ctr,
            "python",
            "-c",
            (
                "import os, requests; s = requests.Session(); "
                "s.post('http://frappe-frontend:8080/api/method/login', data={'usr': os.getenv('FRAPPE_USER','Administrator'), 'pwd': os.getenv('FRAPPE_PASSWORD','admin')}, timeout=5).raise_for_status(); "
                "r = s.get('http://frappe-frontend:8080/api/resource/HD Team/ir-core-analytics', timeout=5); "
                "assert r.ok"
            ),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if fr_chk.returncode != 0:
        if ui is not None:
            ui.update("Seeding Frappe Helpdesk & Kanban board")
        _docker_exec(app_ctr, ["python", "05-service-delivery-and-pm/ticketing/seed_frappe_helpdesk.py"], ui=ui)
    _docker_exec(
        app_ctr,
        ["python", "05-service-delivery-and-pm/ticketing/configure_oidc.py"],
        check=False,
        env_vars={
            "EDUOSS_ENV": env.get("EDUOSS_ENV", "demo"),
            "OIDC_ISSUER_URL": env.get("OIDC_ISSUER_URL", "https://localhost/dex"),
            "OIDC_CLIENT_ID": env.get("OIDC_CLIENT_ID", "eduoss-portal"),
            "OIDC_CLIENT_SECRET": env.get("OIDC_CLIENT_SECRET", "change_me_oidc_client_secret"),
        },
        ui=ui,
    )
    if "mail-demo" in env.get("COMPOSE_PROFILES", "").split(",") or env.get("EDUOSS_EMAIL_MODE") in {"mailpit_demo", "campus_relay"}:
        _docker_exec(
            app_ctr,
            ["python", "05-service-delivery-and-pm/ticketing/configure_email.py"],
            check=False,
            env_vars={
                "EDUOSS_EMAIL_MODE": env.get("EDUOSS_EMAIL_MODE", "mailpit_demo"),
                "EMAIL_INTAKE_ADDRESS": env.get("EMAIL_INTAKE_ADDRESS", "ir-helpdesk@eduoss.local"),
            },
            ui=ui,
        )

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
    _provision_tabularis_connections(app_ctr, env, ui=ui)
    if ui is not None:
        ui.update("Rebuilding EduOSS Cookbook static site")
    _docker_exec(
        _container_name("eduai"),
        ["python", "/app/05-service-delivery-and-pm/ticketing/build_cookbook.py"],
        check=False,
        ui=ui,
    )


def _provision_tabularis_connections(
    app_ctr: str,
    env: dict[str, str],
    ui: StepProgress | None = None,
) -> None:
    """Provision full Tabularis (Admin) and isolated IR-only Tabularis (Analyst)."""
    pg_db = env.get("SIS_POSTGRES_DB", "sis_oltp")
    pg_user = env.get("SIS_POSTGRES_USER", "sis_admin")
    pg_pw = env.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp")
    base_url = env.get("TABULARIS_PUBLIC_URL", "https://localhost")
    proxy_secret = env.get("TABULARIS_WEB_PROXY_SECRET", "change_me_tabularis_proxy_secret_32chars")
    host_hdr = urllib.parse.urlparse(base_url).netloc or "localhost"

    script = f"""
import requests

def sync_instance(base: str, user_email: str, specs: list[dict], allowed_names: set[str]) -> None:
    s = requests.Session()
    s.headers.update({{
        "Host": {host_hdr!r},
        "Origin": {base_url!r},
        "Referer": f"{{{base_url!r}}}/dba/",
        "X-Forwarded-Proto": "https",
        "X-Tabularis-User": user_email,
        "X-Tabularis-Proxy-Secret": {proxy_secret!r},
        "X-Forwarded-For": "172.18.0.1",
    }})
    sess = s.get(f"{{base}}/api/v1/session", timeout=10)
    sess.raise_for_status()
    csrf = sess.json().get("csrfToken", "")
    cookie_hdr = "; ".join(f"{{c.name}}={{c.value}}" for c in s.cookies)
    rpc = {{"x-tabularis-csrf": csrf}}
    if cookie_hdr:
        rpc["Cookie"] = cookie_hdr
    existing = s.post(f"{{base}}/api/v1/rpc/get_connections_with_groups", headers=rpc, timeout=10)
    existing.raise_for_status()
    seen = set()
    for c in existing.json().get("data", {{}}).get("connections", []):
        if not isinstance(c, dict):
            continue
        cname = c.get("name", "")
        cid = str(c.get("id", ""))
        if cname not in allowed_names or cname in seen or cid.startswith("provisioned-"):
            s.post(f"{{base}}/api/v1/rpc/delete_connection", headers=rpc, json={{"id": cid}}, timeout=10)
        else:
            seen.add(cname)
    for spec in specs:
        if spec["name"] not in seen:
            s.post(f"{{base}}/api/v1/rpc/save_connection", headers=rpc, json=spec, timeout=10).raise_for_status()
    cfg_resp = s.post(f"{{base}}/api/v1/rpc/get_config", headers=rpc, json={{}}, timeout=10)
    if cfg_resp.ok:
        cfg_data = cfg_resp.json().get("data") or {{}}
        if not cfg_data.get("theme") or cfg_data.get("followSystemTheme") is not False:
            s.post(
                f"{{base}}/api/v1/rpc/save_config",
                headers=rpc,
                json={{"config": {{"theme": "tabularis-light", "followSystemTheme": False}}}},
                timeout=10,
            )

adm_specs = [
    {{"name": "EduOSS OLTP — DBA Admin (Postgres Direct)", "params": {{"driver": "postgresql", "host": "sis-postgres", "port": 5432, "database": {pg_db!r}, "username": {pg_user!r}, "password": {pg_pw!r}, "read_only": False}}}},
    {{"name": "EduOSS OLTP — IR Analyst (PgBouncer)", "params": {{"driver": "postgresql", "host": "sis-pgbouncer", "port": 5432, "database": {pg_db!r}, "username": "ir_analyst_user", "password": "test_analyst_pw", "read_only": True}}}},
    {{"name": "EduOSS Gold/Semantic BI (DuckDB)", "params": {{"driver": "duckdb", "database": "/data/db/university_lakehouse_bi.duckdb", "read_only": False}}}},
]
analyst_specs = adm_specs[1:]
sync_instance("http://tabularis:8080", "admin@eduoss.local", adm_specs, {{s["name"] for s in adm_specs}})
sync_instance("http://tabularis-analyst:8080", "ir_analyst@eduoss.local", analyst_specs, {{s["name"] for s in analyst_specs}})
"""
    _docker_exec(app_ctr, ["python", "-c", script], check=True, ui=ui)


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
    if resolved_cfg_path is not None:
        prov_cfg = load_provision_config(resolved_cfg_path)
        provision_env = provision_to_env_overrides(prov_cfg, detected_mem_gib=mem_gib)
        provision_profiles = tuple(p for p in provision_env.get("COMPOSE_PROFILES", "").split(",") if p)
        if scale == "full":
            effective_scale = prov_cfg.runtime.seed_scale

    merged_input_env = {**file_env, **provision_env}
    raw_profiles = [*DEMO_PROFILES, *provision_profiles, *extra_profiles]
    if resolved_cfg_path is None:
        known_set = frozenset({"demo-auth", "idp-mfa", "admin", "ide", "ml", "gpu", "decider", "mail-demo"})
        known_profiles: list[ProfileName] = []
        for p in raw_profiles:
            if p in known_set:
                known_profiles.append(cast("ProfileName", p))
        resolved_profiles = resolve_profiles(known_profiles, detected_mem_gib=mem_gib)
        merged_profiles = tuple(dict.fromkeys([*resolved_profiles, *raw_profiles]))
    else:
        merged_profiles = tuple(dict.fromkeys(raw_profiles))
    env = build_demo_env(merged_input_env, extra_profiles=merged_profiles)
    if ollama_model:
        env["OLLAMA_MODEL"] = ollama_model.strip()
    if pull_policy:
        env["EDUOSS_PULL_POLICY"] = pull_policy.strip()

    active_profiles = tuple(p for p in env["COMPOSE_PROFILES"].split(",") if p)
    return env, active_profiles, effective_scale, resolved_cfg_path, mem_gib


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
    )
    cmd = [*_compose_cmd(repo_root, profiles=active_profiles), "up", "-d"]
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
    (repo_root / "data" / "exports").mkdir(parents=True, exist_ok=True)
    (repo_root / "workspace").mkdir(parents=True, exist_ok=True)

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
            _ensure_demo_images(repo_root, env, active_profiles, build=build, ui=ui)

        with ui.step("Starting core data services (Postgres, MinIO, Dagster)", done_label="Core data services healthy"):
            stop_host_processes()
            stop_compose_stacks(action="stop")
            # Stage A: Start core data/ELT containers first so full-scale dlt + dbt runs with ample VM RAM.
            stage_a_cmd = [*_compose_cmd(repo_root, profiles=active_profiles), "up", "-d", "--no-build"]
            stage_a_cmd.extend(["sis-postgres", "minio", "dagster-webserver"])
            ui.run(stage_a_cmd, cwd=repo_root, env=env)
            ui.update("Waiting for Postgres & Dagster healthchecks")
            _wait_for_container_healthy(_container_name("sis-postgres"), timeout_s=120)
            _wait_for_container_healthy(_container_name("dagster-webserver"), timeout_s=180)

        fresh_seed = _seed_demo_if_needed(repo_root, env, scale=effective_scale, ui=ui)

        with ui.step("Starting unified Portal stack (Caddy, Dex, Superset, OpenMetadata, Frappe, Tabularis)", done_label="Unified Portal containers started"):
            up_cmd = [*_compose_cmd(repo_root, profiles=active_profiles), "up", "-d", "--no-build"]
            ui.run(up_cmd, cwd=repo_root, env=env)
            ui.update("Waiting for Caddy HTTPS gateway")
            _wait_for_container_healthy(_container_name("caddy"), timeout_s=120)

        with ui.step("Bootstrapping consoles & verifying HTTPS/OIDC", done_label="Consoles & HTTPS/OIDC ready"):
            _bootstrap_consoles(repo_root, env, fresh_seed=fresh_seed, ui=ui)
            ui.update("Verifying Caddy HTTPS & Dex OIDC discovery")
            base_url = env["EDUOSS_BASE_URL"]
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                try:
                    hz = requests.get("https://127.0.0.1/caddy-healthz", verify=False, timeout=5)
                    disc = requests.get("https://127.0.0.1/dex/.well-known/openid-configuration", verify=False, timeout=5)
                    if hz.status_code == 200 and disc.status_code == 200:
                        break
                except requests.RequestException:
                    pass
                time.sleep(2)
            else:
                raise RuntimeError("Timed out waiting for https://127.0.0.1/caddy-healthz and /dex OIDC discovery.")

    portal_url = f"{base_url}/"
    print()
    print("✅ edu-oss Turnkey Portal is LIVE!")
    print(f"   Landing Portal : {portal_url}")
    print("   Demo Personas  : provost_user@eduoss.local / provost (Provost)")
    print("                    dean_eng_user@eduoss.local / deaneng (Dean)")
    print("                    ir_analyst@eduoss.local / analyst (Analyst)")
    print("                    admin@eduoss.local / admin (Admin / DBA)")
    print("   Spin Down      : make stop   (pause, keep state) | make down (remove containers, keep volumes)")
    print("   Refresh Images : make demo-pull  |  Factory Reset: make demo-reset")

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
        _ensure_demo_images(repo_root, env, active_profiles, build=False, ui=ui)


def demo_down(repo_root: Path = REPO_ROOT, remove_volumes: bool = False) -> None:
    """Stop/remove the unified turnkey Portal stack (`eduoss_demo`)."""
    cmd = [*_compose_cmd(repo_root, profiles=("demo-auth", "admin", "ide", "ml", "gpu", "decider")), "down"]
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
        ui.run(cmd, cwd=repo_root, check=False)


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
        "--no-build",
        action="store_true",
        help="Skip Docker image rebuild (default; retained for backwards compatibility)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Return resolved configuration without mutating containers")
    args = parser.parse_args()

    extra = tuple(p.strip() for p in args.profiles.split(",") if p.strip())
    if args.action == "up":
        demo_up(
            scale=args.scale,
            open_browser=not args.no_open,
            build=bool(args.build and not args.no_build),
            dry_run=args.dry_run,
            config_path=args.config,
            extra_profiles=extra,
            duckdb_memory_limit=args.memory_limit,
            ollama_model=args.ollama_model,
            pull_policy=args.pull_policy,
        )
    elif args.action == "pull":
        demo_pull(config_path=args.config, extra_profiles=extra)
    elif args.action == "down":
        demo_down(remove_volumes=False)
    elif args.action == "reset":
        demo_down(remove_volumes=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
