#!/usr/bin/env python3
"""Fast, non-destructive resume launcher for an initialized edu-oss stack (Issue #38)."""

from __future__ import annotations

import argparse
import base64
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import requests
from dotenv import dotenv_values

from scripts.eduoss_cli import venv_executable

REPO_ROOT = Path(__file__).resolve().parents[1]
LOGS_DIR = REPO_ROOT / "logs"
DATA_DIR = REPO_ROOT / "data"
VENV_PYTHON = venv_executable("python", REPO_ROOT)
VENV_DAGSTER = venv_executable("dagster", REPO_ROOT)

# Ordered long-running Compose services per phase (omitting one-shot init containers on start)
PHASE_COMPOSE_SPECS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "phase1": (
        "01-oltp-olap-and-dba/docker-compose.yml",
        "phase1",
        ("sis-postgres", "sis-pgbouncer", "minio", "tabularis", "tabularis-tls"),
    ),
    "governance": (
        "03-data-governance/openmetadata/docker-compose.yml",
        "governance",
        ("openmetadata-mysql", "openmetadata-elasticsearch", "openmetadata-server"),
    ),
    "bi": (
        "04-bi-and-analytics/superset/docker-compose.superset.yml",
        "bi",
        ("superset-redis", "superset"),
    ),
    "itsm": (
        "05-service-delivery-and-pm/ticketing/docker-compose.itsm.yml",
        "itsm",
        (
            "frappe-mariadb",
            "frappe-redis-cache",
            "frappe-redis-queue",
            "frappe-backend",
            "frappe-websocket",
            "frappe-queue-short",
            "frappe-scheduler",
            "frappe-frontend",
            "cookbook",
        ),
    ),
}

PROD_COMPOSE_FILE = "deploy/docker-compose.prod.yml"


def check_initialized(mode: str, repo_root: Path = REPO_ROOT) -> None:
    """Fail fast if Docker daemon is down or stack has not been initialized via quickstart."""
    docker_chk = subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if docker_chk.returncode != 0:
        raise RuntimeError("Docker daemon is not running (run 'colima start --cpu 4 --memory 12' on macOS).")

    env_path = repo_root / ".env"
    if not env_path.exists():
        raise RuntimeError("Missing .env. Run 'make quickstart-full' (or 'make bootstrap') first.")

    if mode == "prod":
        return

    venv_py = venv_executable("python", repo_root)
    if not venv_py.exists():
        raise RuntimeError("Missing Python .venv. Run 'make quickstart-full' first.")

    lakehouse_db = repo_root / "data" / "university_lakehouse.duckdb"
    if not lakehouse_db.exists():
        hint = "make quickstart-full" if mode == "full" else "make quickstart"
        raise RuntimeError(f"Lakehouse DuckDB not initialized ({lakehouse_db}). Run '{hint}' first.")

    if mode == "full":
        bi_db = repo_root / "data" / "university_lakehouse_bi.duckdb"
        if not bi_db.exists():
            raise RuntimeError(f"BI DuckDB snapshot not initialized ({bi_db}). Run 'make quickstart-full' first.")


def _containers_exist(compose_path: Path, profile: str, services: tuple[str, ...]) -> bool:
    """Return True if all target Compose services have existing containers (e.g., paused via make stop)."""
    res = subprocess.run(
        ["docker", "compose", "-f", str(compose_path), "--profile", profile, "ps", "-a", "--format", "{{.Service}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return False
    present = {ln.strip() for ln in res.stdout.splitlines() if ln.strip()}
    return set(services).issubset(present)


def _detect_lan_ipv4() -> str | None:
    """Best-effort detection of the host's primary non-loopback LAN IPv4 address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        return None
    return None


def _tabularis_dev_env(env_map: dict[str, str]) -> dict[str, str]:
    origins = ["https://127.0.0.1:8978", "https://localhost:8978"]
    lan_ip = _detect_lan_ipv4()
    if lan_ip:
        origins.append(f"https://{lan_ip}:8978")
    custom_origins = env_map.get("TABULARIS_ALLOWED_ORIGINS", "").strip()
    if custom_origins:
        for item in custom_origins.split(","):
            cleaned = item.strip().rstrip("/")
            if cleaned and cleaned not in origins:
                origins.append(cleaned)
    merged = os.environ.copy()
    merged.setdefault("TABULARIS_PUBLIC_URL", origins[0])
    merged["TABULARIS_ALLOWED_ORIGINS"] = ",".join(origins)
    return merged


def start_compose_phase(phase: str, repo_root: Path = REPO_ROOT, env: dict[str, str] | None = None) -> None:
    """Resume paused containers with `start`, or recreate over preserved volumes with `up -d`."""
    rel_file, profile, services = PHASE_COMPOSE_SPECS[phase]
    compose_path = repo_root / rel_file
    base = ["docker", "compose", "-f", str(compose_path), "--profile", profile]
    if _containers_exist(compose_path, profile, services):
        if phase == "governance":
            subprocess.run([*base, "start", "openmetadata-mysql", "openmetadata-elasticsearch"], cwd=repo_root, env=env, check=True)
            time.sleep(3)
            subprocess.run([*base, "start", "openmetadata-server"], cwd=repo_root, env=env, check=True)
            return
        if phase == "itsm":
            subprocess.run(
                [*base, "start", "frappe-mariadb", "frappe-redis-cache", "frappe-redis-queue"],
                cwd=repo_root,
                env=env,
                check=True,
            )
            time.sleep(3)
            subprocess.run(
                [
                    *base,
                    "start",
                    "frappe-backend",
                    "frappe-websocket",
                    "frappe-queue-short",
                    "frappe-scheduler",
                    "frappe-frontend",
                    "cookbook",
                ],
                cwd=repo_root,
                env=env,
                check=True,
            )
            return
        cmd = [*base, "start", *services]
    else:
        cmd = [*base, "up", "-d", *services]
    subprocess.run(cmd, cwd=repo_root, env=env, check=True)


def wait_for_http(url: str, label: str, timeout_s: int = 90) -> None:
    """Poll an HTTP endpoint until it returns 200 or 302."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            resp = requests.get(url, timeout=3, allow_redirects=False)
            if resp.status_code in (200, 302):
                return
        except requests.RequestException:
            pass
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {label} at {url}")


def wait_for_postgres(env_map: dict[str, str], timeout_s: int = 60) -> None:
    """Wait until eduoss-sis-postgres accepts connections."""
    user = env_map.get("SIS_POSTGRES_USER", "sis_admin")
    db = env_map.get("SIS_POSTGRES_DB", "sis_oltp")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        res = subprocess.run(
            ["docker", "exec", "eduoss-sis-postgres", "pg_isready", "-U", user, "-d", db],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode == 0:
            return
        time.sleep(2)
    raise RuntimeError("Timed out waiting for eduoss-sis-postgres readiness.")


def _is_http_up(url: str) -> bool:
    try:
        return requests.get(url, timeout=2, allow_redirects=False).status_code in (200, 302)
    except requests.RequestException:
        return False


def ensure_openmetadata_search_index(env_map: dict[str, str], om_url: str = "http://127.0.0.1:8585") -> bool:
    """Reindex OpenMetadata OpenSearch if MySQL contains tables while search index has 0 hits."""
    explicit = env_map.get("OPENMETADATA_ADMIN_EMAIL", "").strip()
    principal_domain = env_map.get("OM_PRINCIPAL_DOMAIN", "").strip()
    candidates = [
        e
        for e in (
            explicit,
            "admin@open-metadata.org",
            f"admin@{principal_domain}" if principal_domain else "",
            "admin@localhost",
            "admin@eduoss.local",
        )
        if e
    ]
    password = env_map.get("OPENMETADATA_ADMIN_PASSWORD", "admin")
    pw_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii")
    try:
        sess = requests.Session()
        login = None
        for email in dict.fromkeys(candidates):
            cand = sess.post(f"{om_url}/api/v1/users/login", json={"email": email, "password": pw_b64}, timeout=10)
            login = cand
            if cand.ok:
                break
        if login is None:
            return False
        if not login.ok:
            return False
        tok = login.json().get("accessToken")
        if not tok:
            return False
        hdrs = {"Authorization": f"Bearer {tok}"}

        tbls = sess.get(f"{om_url}/api/v1/tables?limit=1", headers=hdrs, timeout=10).json()
        mysql_total = int(tbls.get("paging", {}).get("total", 0) or 0)
        if mysql_total == 0:
            return False

        search = sess.get(f"{om_url}/api/v1/search/query?q=*&index=table_search_index&size=1", headers=hdrs, timeout=10).json()
        search_total = int(search.get("hits", {}).get("total", {}).get("value", 0) or 0)
        if search_total > 0:
            return False

        sess.post(f"{om_url}/api/v1/apps/trigger/SearchIndexingApplication", headers=hdrs, json={}, timeout=15).raise_for_status()
        deadline = time.time() + 45
        while time.time() < deadline:
            time.sleep(2)
            chk = sess.get(f"{om_url}/api/v1/search/query?q=*&index=table_search_index&size=1", headers=hdrs, timeout=10).json()
            if int(chk.get("hits", {}).get("total", {}).get("value", 0) or 0) > 0:
                return True
    except (requests.RequestException, ValueError, KeyError):
        return False
    return False


def ensure_superset_bootstrapped(
    env_map: dict[str, str],
    superset_url: str = "http://127.0.0.1:8088",
    repo_root: Path = REPO_ROOT,
) -> bool:
    """Bootstrap Superset admin, duckdb_engine, dashboard, and RLS users if superset.db is empty."""
    user = env_map.get("SUPERSET_USER", "admin")
    password = env_map.get("SUPERSET_PASSWORD", "admin")
    login_ok = False
    try:
        resp = requests.post(
            f"{superset_url}/api/v1/security/login",
            json={"username": user, "password": password, "provider": "db", "refresh": True},
            timeout=10,
        )
        login_ok = resp.ok and bool(resp.json().get("access_token"))
    except (requests.RequestException, ValueError):
        login_ok = False

    drv = subprocess.run(
        ["docker", "exec", "eduoss-superset", "python", "-c", "import duckdb_engine"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if login_ok and drv.returncode == 0:
        return False

    subprocess.run(
        ["docker", "exec", "eduoss-superset", "superset", "db", "upgrade"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    subprocess.run(
        [
            "docker",
            "exec",
            "eduoss-superset",
            "superset",
            "fab",
            "create-admin",
            "--username",
            user,
            "--firstname",
            "Admin",
            "--lastname",
            "User",
            "--email",
            "admin@eduoss.local",
            "--password",
            password,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    subprocess.run(
        ["docker", "exec", "eduoss-superset", "superset", "init"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    if drv.returncode != 0:
        subprocess.run(
            ["docker", "exec", "-u", "0", "eduoss-superset", "pip", "install", "--no-cache-dir", "duckdb==1.5.6", "duckdb-engine==0.17.0"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
    subprocess.run(
        [str(venv_executable("python", repo_root)), "04-bi-and-analytics/superset/bootstrap_superset.py"],
        cwd=repo_root,
        check=True,
    )
    return True


def ensure_tabularis_provisioned(
    env_map: dict[str, str],
    tab_url: str = "https://127.0.0.1:8978",
) -> bool:
    """Idempotently seed EduOSS Postgres (DBA + PgBouncer) and DuckDB connections in Tabularis Web."""
    web_pw = env_map.get("TABULARIS_WEB_PASSWORD", "EduossTabularisLocal2026!")
    pg_db = env_map.get("SIS_POSTGRES_DB", "sis_oltp")
    pg_admin_user = env_map.get("SIS_POSTGRES_USER", "sis_admin")
    pg_admin_pw = env_map.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp")

    specs = (
        {
            "name": "EduOSS OLTP — DBA Admin (Postgres Direct)",
            "params": {
                "driver": "postgresql",
                "host": "sis-postgres",
                "port": 5432,
                "database": pg_db,
                "username": pg_admin_user,
                "password": pg_admin_pw,
                "read_only": False,
            },
        },
        {
            "name": "EduOSS OLTP — IR Analyst (PgBouncer)",
            "params": {
                "driver": "postgresql",
                "host": "sis-pgbouncer",
                "port": 5432,
                "database": pg_db,
                "username": "ir_analyst_user",
                "password": "test_analyst_pw",
                "read_only": True,
            },
        },
        {
            "name": "EduOSS Gold/Semantic BI (DuckDB)",
            "params": {
                "driver": "duckdb",
                "database": "/data/db/university_lakehouse_bi.duckdb",
                "read_only": False,
            },
        },
    )

    try:
        import warnings

        base = tab_url.rstrip("/")
        sess = requests.Session()
        sess.verify = False
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            login = sess.post(
                f"{base}/api/v1/auth/login",
                data={"password": web_pw},
                headers={"Origin": base},
                timeout=10,
            )
            if not login.ok:
                return False
            sess_info = sess.get(f"{base}/api/v1/session", timeout=10)
            if not sess_info.ok:
                return False
            csrf = sess_info.json().get("csrfToken")
            if not csrf:
                return False
            rpc_hdrs = {"Origin": base, "x-tabularis-csrf": csrf}
            existing_res = sess.post(
                f"{base}/api/v1/rpc/get_connections_with_groups",
                headers=rpc_hdrs,
                timeout=10,
            )
            if not existing_res.ok:
                return False
            existing_names = {
                c.get("name")
                for c in existing_res.json().get("data", {}).get("connections", [])
                if isinstance(c, dict)
            }
            for payload in specs:
                if payload["name"] in existing_names:
                    continue
                saved = sess.post(
                    f"{base}/api/v1/rpc/save_connection",
                    headers=rpc_hdrs,
                    json=payload,
                    timeout=10,
                )
                if not saved.ok:
                    return False
            cfg_res = sess.post(f"{base}/api/v1/rpc/get_config", headers=rpc_hdrs, json={}, timeout=10)
            if cfg_res.ok:
                cfg_data = cfg_res.json().get("data") or {}
                if not cfg_data.get("theme") or cfg_data.get("followSystemTheme") is not False:
                    sess.post(
                        f"{base}/api/v1/rpc/save_config",
                        headers=rpc_hdrs,
                        json={"config": {"theme": "tabularis-light", "followSystemTheme": False}},
                        timeout=10,
                    )
        return True
    except (requests.RequestException, ValueError):
        return False


def _build_host_env(env_map: dict[str, str], repo_root: Path = REPO_ROOT) -> dict[str, str]:
    merged = {**os.environ, **env_map}
    raw_dagster = merged.get("DAGSTER_HOME", "").strip()
    if not raw_dagster:
        dagster_home = repo_root / ".dagster"
    elif not Path(raw_dagster).is_absolute():
        dagster_home = (repo_root / raw_dagster).resolve()
    else:
        dagster_home = Path(raw_dagster)
    dagster_home.mkdir(parents=True, exist_ok=True)
    merged["DAGSTER_HOME"] = str(dagster_home)

    raw_duck = merged.get("DUCKDB_PATH", "data/university_lakehouse.duckdb").strip()
    duck_path = Path(raw_duck) if Path(raw_duck).is_absolute() else (repo_root / raw_duck).resolve()
    merged["DUCKDB_PATH"] = str(duck_path)
    return merged


def start_host_services(env_map: dict[str, str], repo_root: Path = REPO_ROOT) -> None:
    r"""Start Dagster (:3000) and EduAI (:8502) in new process groups with PID tracking."""
    logs_dir = repo_root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    proc_env = _build_host_env(env_map, repo_root=repo_root)

    if not _is_http_up("http://127.0.0.1:3000/"):
        dagster_env = {**proc_env, "PYTHONPATH": str(repo_root / "02-elt-and-orchestration")}
        dagster_cmd = [str(venv_executable("dagster", repo_root)), "dev", "-f", "orchestration/definitions.py", "-h", "127.0.0.1", "-p", "3000"]
        with (logs_dir / "dagster.log").open("ab") as logf:
            if os.name == "nt":
                proc = subprocess.Popen(
                    dagster_cmd,
                    cwd=repo_root / "02-elt-and-orchestration",
                    env=dagster_env,
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )
            else:
                proc = subprocess.Popen(
                    dagster_cmd,
                    cwd=repo_root / "02-elt-and-orchestration",
                    env=dagster_env,
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            (logs_dir / "dagster.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        wait_for_http("http://127.0.0.1:3000/", "Dagster UI", timeout_s=60)

    ai_port = proc_env.get("IR_AI_PORT", "8502")
    if not _is_http_up(f"http://127.0.0.1:{ai_port}/healthz"):
        eduai_cmd = [str(venv_executable("python", repo_root)), "04-bi-and-analytics/ai_assistant/web_app.py"]
        with (logs_dir / "eduai.log").open("ab") as logf:
            if os.name == "nt":
                proc = subprocess.Popen(
                    eduai_cmd,
                    cwd=repo_root,
                    env=proc_env,
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )
            else:
                proc = subprocess.Popen(
                    eduai_cmd,
                    cwd=repo_root,
                    env=proc_env,
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            (logs_dir / "eduai.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        wait_for_http(f"http://127.0.0.1:{ai_port}/healthz", "EduAI", timeout_s=45)


def start_stack(mode: str = "full", repo_root: Path = REPO_ROOT) -> None:
    r"""Resume all configured edu-oss services without re-seeding or rebuilding dbt."""
    check_initialized(mode=mode, repo_root=repo_root)
    raw_env = dotenv_values(repo_root / ".env")
    env_map = {k: v for k, v in raw_env.items() if k and v is not None}

    if mode == "prod":
        subprocess.run([str(venv_executable("python", repo_root)), "scripts/validate_env.py"], cwd=repo_root, check=True)
        subprocess.run(
            ["docker", "compose", "-f", str(repo_root / PROD_COMPOSE_FILE), "up", "-d"],
            cwd=repo_root,
            check=True,
        )
        print("Started unified containerized stack (deploy/docker-compose.prod.yml).")
        return

    print("==> Resuming Phase 1 (PostgreSQL 16 + PgBouncer + MinIO + Tabularis)...")
    phase1_env = _tabularis_dev_env(env_map)
    start_compose_phase("phase1", repo_root=repo_root, env=phase1_env)
    subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(repo_root / PHASE_COMPOSE_SPECS["phase1"][0]),
            "--profile",
            "phase1",
            "up",
            "-d",
            "tabularis",
        ],
        cwd=repo_root,
        env=phase1_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    wait_for_postgres(env_map, timeout_s=60)
    wait_for_http("http://127.0.0.1:9000/minio/health/live", "MinIO", timeout_s=60)
    subprocess.run(
        [
            "docker",
            "exec",
            "eduoss-tabularis",
            "/usr/local/bin/eduoss-sync-duckdb.sh",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    import warnings

    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                if requests.get("https://127.0.0.1:8978/healthz", verify=False, timeout=3).status_code == 200:
                    break
        except requests.RequestException:
            pass
        time.sleep(2)
    else:
        raise RuntimeError("Timed out waiting for Tabularis Web at https://127.0.0.1:8978/healthz")
    if ensure_tabularis_provisioned(env_map):
        print("    Provisioned Tabularis Web (PostgreSQL + PgBouncer + DuckDB).")

    if mode == "full":
        print("==> Resuming OpenMetadata (:8585), Apache Superset (:8088), and Frappe Helpdesk (:8089)...")
        start_compose_phase("governance", repo_root=repo_root)
        start_compose_phase("bi", repo_root=repo_root)
        start_compose_phase("itsm", repo_root=repo_root)
        wait_for_http("http://127.0.0.1:8585/api/v1/system/version", "OpenMetadata", timeout_s=150)
        if ensure_openmetadata_search_index(env_map):
            print("    Reindexed OpenMetadata OpenSearch catalog from preserved MySQL state.")
        wait_for_http("http://127.0.0.1:8088/health", "Apache Superset", timeout_s=90)
        if ensure_superset_bootstrapped(env_map, repo_root=repo_root):
            print("    Bootstrapped Apache Superset admin, duckdb_engine, RLS personas, and 14 charts.")
        wait_for_http("http://127.0.0.1:8089/api/method/ping", "Frappe Helpdesk", timeout_s=150)

    print("==> Starting Dagster (:3000) & EduAI (:8502)...")
    start_host_services(env_map, repo_root=repo_root)

    pg_port = env_map.get("SIS_POSTGRES_PORT", "5432")
    print(f"\n✅ edu-oss resumed ({mode}) without re-seeding:")
    print(f"   - Postgres / PgBouncer : 127.0.0.1:{pg_port} / :6432")
    print("   - Tabularis (DBM Web)  : https://127.0.0.1:8978")
    print("   - MinIO Console        : http://127.0.0.1:9001")
    print("   - Dagster UI           : http://127.0.0.1:3000")
    print("   - EduAI (Local Chat)   : http://127.0.0.1:8502")
    if mode == "full":
        print("   - OpenMetadata         : http://127.0.0.1:8585")
        print("   - Apache Superset      : http://127.0.0.1:8088")
        print("   - Frappe Helpdesk      : http://127.0.0.1:8089/helpdesk")


def main() -> int:
    parser = argparse.ArgumentParser(description="Resume an initialized edu-oss stack without re-seeding.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--core", action="store_true", help="Resume core Phase 1 + Dagster + EduAI only")
    group.add_argument("--prod", action="store_true", help="Resume deploy/docker-compose.prod.yml stack")
    args = parser.parse_args()

    mode = "prod" if args.prod else ("core" if args.core else "full")
    try:
        start_stack(mode=mode)
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
