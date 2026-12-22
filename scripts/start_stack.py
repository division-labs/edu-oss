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
    """Fail fast if Docker daemon is down or stack has not been initialized via quickstart.

    Args:
        mode: Target launch profile (``"full"``, ``"core"``, or ``"prod"``).
        repo_root: Repository root directory.

    Raises:
        RuntimeError: If Docker, ``.env``, ``.venv``, or DuckDB warehouse artifacts are missing.
    """
    # Confirm Docker daemon responds before inspecting workspace files.
    docker_chk = subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if docker_chk.returncode != 0:
        raise RuntimeError("Docker daemon is not running (run 'colima start --cpu 4 --memory 12' on macOS).")

    # Require `.env` across all resume modes.
    env_path = repo_root / ".env"
    if not env_path.exists():
        raise RuntimeError("Missing .env. Run 'make quickstart-full' (or 'make bootstrap') first.")

    # Unified `prod` Compose manages its own container state and skips host venv/DuckDB checks.
    if mode == "prod":
        return

    # Require `.venv` Python interpreter and core DuckDB warehouse in `core`/`full` modes.
    venv_py = venv_executable("python", repo_root)
    if not venv_py.exists():
        raise RuntimeError("Missing Python .venv. Run 'make quickstart-full' first.")

    # Require main DuckDB lakehouse file before starting BI or Dagster services.
    lakehouse_db = repo_root / "data" / "university_lakehouse.duckdb"
    if not lakehouse_db.exists():
        hint = "make quickstart-full" if mode == "full" else "make quickstart"
        raise RuntimeError(f"Lakehouse DuckDB not initialized ({lakehouse_db}). Run '{hint}' first.")

    # Also require L1/L2 BI DuckDB snapshot when resuming the full analytics stack.
    if mode == "full":
        bi_db = repo_root / "data" / "university_lakehouse_bi.duckdb"
        if not bi_db.exists():
            raise RuntimeError(f"BI DuckDB snapshot not initialized ({bi_db}). Run 'make quickstart-full' first.")


def _containers_exist(compose_path: Path, profile: str, services: tuple[str, ...]) -> bool:
    """Return ``True`` if all target Compose services have existing containers (e.g., paused via ``make stop``).

    Args:
        compose_path: Path to the phase Docker Compose file.
        profile: Compose profile name.
        services: Required service names to verify.

    Returns:
        ``True`` if every named service exists in ``docker compose ps -a``.
    """
    # Query all stopped or running Compose service names for this profile.
    res = subprocess.run(
        ["docker", "compose", "-f", str(compose_path), "--profile", profile, "ps", "-a", "--format", "{{.Service}}"],
        capture_output=True,
        # Capture text output and return False cleanly if Compose inspection fails.
        text=True,
        check=False,
    )
    # Compare discovered container service names against required phase subset.
    if res.returncode != 0:
        return False
    present = {ln.strip() for ln in res.stdout.splitlines() if ln.strip()}
    return set(services).issubset(present)


def _detect_lan_ipv4() -> str | None:
    """Best-effort detection of the host's primary non-loopback LAN IPv4 address.

    Returns:
        LAN IPv4 address string, or ``None`` if host networking is unavailable.
    """
    # Use an unconnected UDP socket `connect()` to learn the default outbound interface IP.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            ip = sock.getsockname()[0]
            # Ignore loopback addresses so only routable LAN IPs are returned.
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        # Return None gracefully when host has no active network interface.
        return None
    return None


def _tabularis_dev_env(env_map: dict[str, str]) -> dict[str, str]:
    """Build Tabularis ``TABULARIS_ALLOWED_ORIGINS`` including loopback, LAN IP, and custom origins.

    Args:
        env_map: Parsed ``.env`` variable mapping.

    Returns:
        Merged process environment dictionary with updated Tabularis CORS origins.
    """
    # Seed loopback HTTPS origins and append detected LAN IPv4 for local network access.
    origins = ["https://127.0.0.1:8978", "https://localhost:8978"]
    lan_ip = _detect_lan_ipv4()
    if lan_ip:
        origins.append(f"https://{lan_ip}:8978")
    # Merge any user-configured `TABULARIS_ALLOWED_ORIGINS` without duplicates.
    custom_origins = env_map.get("TABULARIS_ALLOWED_ORIGINS", "").strip()
    if custom_origins:
        for item in custom_origins.split(","):
            # Strip whitespace and trailing slash before deduplicating CORS origins.
            cleaned = item.strip().rstrip("/")
            if cleaned and cleaned not in origins:
                origins.append(cleaned)
    # Export merged CORS origins alongside default public URL on copied environment.
    merged = os.environ.copy()
    merged.setdefault("TABULARIS_PUBLIC_URL", origins[0])
    merged["TABULARIS_ALLOWED_ORIGINS"] = ",".join(origins)
    return merged


def start_compose_phase(phase: str, repo_root: Path = REPO_ROOT, env: dict[str, str] | None = None) -> None:
    """Resume paused containers with ``start``, or recreate over preserved volumes with ``up -d``.

    Args:
        phase: Phase key in ``PHASE_COMPOSE_SPECS``.
        repo_root: Repository root directory.
        env: Optional subprocess environment overrides.
    """
    # Build base Compose invocation for the requested phase manifest and profile.
    rel_file, profile, services = PHASE_COMPOSE_SPECS[phase]
    compose_path = repo_root / rel_file
    base = ["docker", "compose", "-f", str(compose_path), "--profile", profile]
    if _containers_exist(compose_path, profile, services):
        # Start backing datastores ahead of OpenMetadata server to avoid race restarts.
        if phase == "governance":
            # Resume MySQL & OpenSearch first, pause briefly, then start OpenMetadata server.
            subprocess.run([*base, "start", "openmetadata-mysql", "openmetadata-elasticsearch"], cwd=repo_root, env=env, check=True)
            time.sleep(3)
            subprocess.run([*base, "start", "openmetadata-server"], cwd=repo_root, env=env, check=True)
            return
        # Start MariaDB and Redis caches ahead of Frappe Helpdesk app workers.
        if phase == "itsm":
            # Start Frappe web, websocket, queue workers, scheduler, nginx, and Cookbook.
            subprocess.run(
                [*base, "start", "frappe-mariadb", "frappe-redis-cache", "frappe-redis-queue"],
                cwd=repo_root,
                # Pass optional environment and abort immediately on datastore startup failure.
                env=env,
                check=True,
            )
            time.sleep(3)
            subprocess.run(
                [
                    *base,
                    "start",
                    # Core Frappe app, realtime websocket, and async worker processes.
                    "frappe-backend",
                    "frappe-websocket",
                    "frappe-queue-short",
                    # Cron scheduler, nginx frontend, and static Zensical Cookbook server.
                    "frappe-scheduler",
                    "frappe-frontend",
                    "cookbook",
                ],
                cwd=repo_root,
                # Forward optional environment mapping and require clean Compose exit.
                env=env,
                check=True,
            )
            return
        # Start all single-tier phase services concurrently when containers already exist.
        cmd = [*base, "start", *services]
    else:
        cmd = [*base, "up", "-d", *services]
    subprocess.run(cmd, cwd=repo_root, env=env, check=True)


def wait_for_http(url: str, label: str, timeout_s: int = 90) -> None:
    """Poll an HTTP endpoint until it returns ``200`` or ``302``.

    Args:
        url: Endpoint URL to probe.
        label: Human-readable service name for timeout diagnostics.
        timeout_s: Maximum wait duration in seconds.

    Raises:
        RuntimeError: If the endpoint fails to return 200/302 within ``timeout_s``.
    """
    # Poll endpoint every 2 seconds without following redirects until HTTP 200/302.
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            resp = requests.get(url, timeout=3, allow_redirects=False)
            # Return immediately on HTTP 200 OK or 302 login redirect.
            if resp.status_code in (200, 302):
                return
        except requests.RequestException:
            # Keep polling on transient connection refused/reset while service starts.
            pass
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for {label} at {url}")


def wait_for_postgres(env_map: dict[str, str], timeout_s: int = 60) -> None:
    """Wait until ``eduoss-sis-postgres`` accepts connections.

    Args:
        env_map: Environment dictionary containing ``SIS_POSTGRES_USER`` and ``SIS_POSTGRES_DB``.
        timeout_s: Maximum wait duration in seconds.

    Raises:
        RuntimeError: If ``pg_isready`` does not succeed within ``timeout_s``.
    """
    # Poll `pg_isready` inside `eduoss-sis-postgres` every 2 seconds.
    user = env_map.get("SIS_POSTGRES_USER", "sis_admin")
    db = env_map.get("SIS_POSTGRES_DB", "sis_oltp")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        # Suppress output while polling PostgreSQL readiness inside container.
        res = subprocess.run(
            ["docker", "exec", "eduoss-sis-postgres", "pg_isready", "-U", user, "-d", db],
            stdout=subprocess.DEVNULL,
            # Discard pg_isready stderr noise during initial Postgres recovery.
            stderr=subprocess.DEVNULL,
            check=False,
        )
        # Return once Postgres begins accepting TCP connections.
        if res.returncode == 0:
            return
        time.sleep(2)
    raise RuntimeError("Timed out waiting for eduoss-sis-postgres readiness.")


def _is_http_up(url: str) -> bool:
    """Return ``True`` if ``url`` responds with HTTP 200 or 302 within 2 seconds.

    Args:
        url: HTTP endpoint URL to probe.

    Returns:
        ``True`` if HTTP status is 200 or 302, else ``False``.
    """
    try:
        return requests.get(url, timeout=2, allow_redirects=False).status_code in (200, 302)
    except requests.RequestException:
        return False


def ensure_openmetadata_search_index(env_map: dict[str, str], om_url: str = "http://127.0.0.1:8585") -> bool:
    """Reindex OpenMetadata OpenSearch if MySQL contains tables while search index has 0 hits.

    Args:
        env_map: Environment dictionary with optional OpenMetadata admin credentials.
        om_url: Base OpenMetadata server URL.

    Returns:
        ``True`` if reindexing ran and populated search hits, else ``False``.
    """
    # Build ordered list of candidate admin emails across default and domain-scoped installs.
    explicit = env_map.get("OPENMETADATA_ADMIN_EMAIL", "").strip()
    principal_domain = env_map.get("OM_PRINCIPAL_DOMAIN", "").strip()
    # Deduplicate candidate seed admin email addresses while preserving precedence order.
    candidates = [
        e
        for e in (
            explicit,
            # Try standard OpenMetadata seed admin email immediately after explicit override.
            "admin@open-metadata.org",
            # Try domain-derived admin email before localhost/eduoss fallbacks.
            f"admin@{principal_domain}" if principal_domain else "",
            "admin@localhost",
            # Include local eduoss demo domain fallback email.
            "admin@eduoss.local",
        )
        # Drop empty candidate emails when optional overrides are unset.
        if e
    ]
    # Encode password in base64 as required by OpenMetadata v1 `/users/login`.
    password = env_map.get("OPENMETADATA_ADMIN_PASSWORD", "admin")
    pw_b64 = base64.b64encode(password.encode("utf-8")).decode("ascii")
    try:
        # Open HTTP session and try candidate admin seed emails until authentication succeeds.
        sess = requests.Session()
        login = None
        # Attempt login against candidate seed emails until one succeeds.
        for email in dict.fromkeys(candidates):
            # Submit OpenMetadata v1 login payload and stop on first HTTP 2xx.
            cand = sess.post(f"{om_url}/api/v1/users/login", json={"email": email, "password": pw_b64}, timeout=10)
            login = cand
            if cand.ok:
                break
        # Abort gracefully if authentication failed or JWT token is absent.
        if login is None:
            # Degrade gracefully if OpenMetadata API is unavailable or returns unexpected JSON.
            return False
        # Abort if all candidate logins returned HTTP 4xx/5xx.
        if not login.ok:
            return False
        # Extract JWT Bearer token required for OpenMetadata catalog API calls.
        tok = login.json().get("accessToken")
        if not tok:
            return False
        # Attach JWT Bearer header for table catalog and search index API calls.
        hdrs = {"Authorization": f"Bearer {tok}"}

        # Skip reindex if MySQL has zero tables or OpenSearch already has hits.
        tbls = sess.get(f"{om_url}/api/v1/tables?limit=1", headers=hdrs, timeout=10).json()
        # Extract total cataloged table count from OpenMetadata paging envelope.
        mysql_total = int(tbls.get("paging", {}).get("total", 0) or 0)
        # Abort reindex when OpenMetadata relational store itself is empty.
        if mysql_total == 0:
            return False

        # Compare OpenSearch index count against populated MySQL catalog.
        search = sess.get(f"{om_url}/api/v1/search/query?q=*&index=table_search_index&size=1", headers=hdrs, timeout=10).json()
        search_total = int(search.get("hits", {}).get("total", {}).get("value", 0) or 0)
        # Skip reindex trigger if OpenSearch already returns cataloged tables.
        if search_total > 0:
            return False

        # Trigger SearchIndexingApplication and poll until search documents appear.
        sess.post(f"{om_url}/api/v1/apps/trigger/SearchIndexingApplication", headers=hdrs, json={}, timeout=15).raise_for_status()
        deadline = time.time() + 45
        # Poll OpenSearch table index every 2s until at least one table is searchable.
        while time.time() < deadline:
            time.sleep(2)
            # Check whether at least one table document is now searchable.
            chk = sess.get(f"{om_url}/api/v1/search/query?q=*&index=table_search_index&size=1", headers=hdrs, timeout=10).json()
            if int(chk.get("hits", {}).get("total", {}).get("value", 0) or 0) > 0:
                return True
    except (requests.RequestException, ValueError, KeyError):
        return False
    # Return False when OpenSearch table indexing did not finish within 45s.
    return False


def ensure_superset_bootstrapped(
    env_map: dict[str, str],
    superset_url: str = "http://127.0.0.1:8088",
    repo_root: Path = REPO_ROOT,
) -> bool:
    """Bootstrap Superset admin, ``duckdb_engine``, dashboard, and RLS users if ``superset.db`` is empty.

    Args:
        env_map: Environment dictionary containing ``SUPERSET_USER`` / ``SUPERSET_PASSWORD``.
        superset_url: Local Superset base URL.
        repo_root: Repository root directory.

    Returns:
        ``True`` if bootstrap actions were executed, ``False`` if already ready.
    """
    # Check both Superset admin JWT login and `duckdb_engine` availability in container.
    user = env_map.get("SUPERSET_USER", "admin")
    password = env_map.get("SUPERSET_PASSWORD", "admin")
    login_ok = False
    try:
        # Attempt JWT login via Superset DB provider using configured admin credentials.
        resp = requests.post(
            f"{superset_url}/api/v1/security/login",
            # Verify Superset DB login credentials succeed cleanly.
            json={"username": user, "password": password, "provider": "db", "refresh": True},
            timeout=10,
        )
        # Confirm HTTP 2xx login response contains a non-empty JWT access_token.
        login_ok = resp.ok and bool(resp.json().get("access_token"))
    except (requests.RequestException, ValueError):
        login_ok = False

    # Verify `duckdb_engine` is installed inside `eduoss-superset` Python environment.
    drv = subprocess.run(
        ["docker", "exec", "eduoss-superset", "python", "-c", "import duckdb_engine"],
        # Suppress verbose FAB role synchronization logs during `superset init`.
        stdout=subprocess.DEVNULL,
        # Ignore stderr if `duckdb_engine` is not installed yet.
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if login_ok and drv.returncode == 0:
        return False

    # Run `superset db upgrade`, seed admin user, and initialize Superset permissions.
    subprocess.run(
        ["docker", "exec", "eduoss-superset", "superset", "db", "upgrade"],
        # Suppress pip output and require exit code 0.
        stdout=subprocess.DEVNULL,
        # Require Superset metadata migration to exit 0.
        stderr=subprocess.DEVNULL,
        check=True,
    )
    # Create Superset admin account (ignoring already-exists non-zero exit).
    subprocess.run(
        [
            "docker",
            "exec",
            # Invoke Flask-AppBuilder admin creation inside Superset container.
            "eduoss-superset",
            "superset",
            "fab",
            "create-admin",
            # Pass configured username, placeholder name, email, and admin password.
            "--username",
            user,
            "--firstname",
            "Admin",
            # Supply static display last name and local email before passing admin password.
            "--lastname",
            "User",
            "--email",
            "admin@eduoss.local",
            # Supply admin password from environment or local dev default.
            "--password",
            password,
        ],
        stdout=subprocess.DEVNULL,
        # Suppress non-fatal warning when admin user already exists.
        stderr=subprocess.DEVNULL,
        check=False,
    )
    # Run pip install as root inside Superset container for missing `duckdb-engine`.
    subprocess.run(
        ["docker", "exec", "eduoss-superset", "superset", "init"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    # Install pinned DuckDB + SQLAlchemy dialect if missing inside custom/upstream container.
    if drv.returncode != 0:
        # Execute idempotent dashboard, dataset, and RLS persona provisioning script.
        subprocess.run(
            ["docker", "exec", "-u", "0", "eduoss-superset", "pip", "install", "--no-cache-dir", "duckdb==1.5.6", "duckdb-engine==0.17.0"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
    subprocess.run(
        [str(venv_executable("python", repo_root)), "04-bi-and-analytics/superset/bootstrap_superset.py"],
        # Run from repository root so relative data/dashboard paths resolve cleanly.
        cwd=repo_root,
        check=True,
    )
    return True


def ensure_tabularis_provisioned(
    env_map: dict[str, str],
    tab_url: str = "https://127.0.0.1:8978",
) -> bool:
    """Idempotently seed EduOSS Postgres (DBA + PgBouncer) and DuckDB connections in Tabularis Web.

    Args:
        env_map: Environment dictionary containing Postgres & Tabularis passwords.
        tab_url: Base Tabularis Web HTTPS URL.

    Returns:
        ``True`` if Tabularis connections and light theme were synced, else ``False``.
    """
    # Resolve Tabularis web login password and OLTP Postgres admin credentials.
    web_pw = env_map.get("TABULARIS_WEB_PASSWORD", "EduossTabularisLocal2026!")
    pg_db = env_map.get("SIS_POSTGRES_DB", "sis_oltp")
    pg_admin_user = env_map.get("SIS_POSTGRES_USER", "sis_admin")
    pg_admin_pw = env_map.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp")

    # Declare DBA direct Postgres, RLS-enforced PgBouncer, and Gold/Semantic DuckDB profiles.
    specs = (
        # Seed RLS-scoped IR analyst profile routed through PgBouncer.
        {
            "name": "EduOSS OLTP — DBA Admin (Postgres Direct)",
            "params": {
                "driver": "postgresql",
                # Connect directly to Postgres container on internal Compose network.
                "host": "sis-postgres",
                "port": 5432,
                "database": pg_db,
                # Authenticate as privileged `sis_admin` for DBA schema inspection.
                "username": pg_admin_user,
                "password": pg_admin_pw,
                "read_only": False,
            },
        },
        # Seed Gold/Semantic DuckDB connection pointing to synced BI snapshot.
        {
            "name": "EduOSS OLTP — IR Analyst (PgBouncer)",
            "params": {
                "driver": "postgresql",
                # Route IR analyst queries through PgBouncer pooler with RLS enforcement.
                "host": "sis-pgbouncer",
                "port": 5432,
                "database": pg_db,
                # Use non-superuser `ir_analyst_user` in read-only mode.
                "username": "ir_analyst_user",
                "password": "test_analyst_pw",
                "read_only": True,
            },
        },
        {
            "name": "EduOSS Gold/Semantic BI (DuckDB)",
            "params": {
                # Connect directly to synced L1/L2 BI DuckDB file inside Tabularis volume.
                "driver": "duckdb",
                "database": "/data/db/university_lakehouse_bi.duckdb",
                "read_only": False,
            },
        },
    )

    # Authenticate against Tabularis Web RPC API, obtain CSRF token, and upsert specs.
    try:
        import warnings

        base = tab_url.rstrip("/")
        sess = requests.Session()
        # Allow self-signed local HTTPS cert and sign in to obtain session cookie.
        sess.verify = False
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            login = sess.post(
                f"{base}/api/v1/auth/login",
                # Post Tabularis web password and Origin header required by CSRF middleware.
                data={"password": web_pw},
                headers={"Origin": base},
                timeout=10,
            )
            # Abort gracefully when Tabularis rejects login or hasn't started listening.
            if not login.ok:
                return False
            # Fetch CSRF token from `/api/v1/session` required by all Tabularis RPC calls.
            sess_info = sess.get(f"{base}/api/v1/session", timeout=10)
            # Return False when session endpoint fails or omits `csrfToken`.
            if not sess_info.ok:
                return False
            # Extract CSRF token from session payload and fail fast if absent.
            csrf = sess_info.json().get("csrfToken")
            if not csrf:
                return False
            # List existing saved connections so missing profiles are added idempotently.
            rpc_hdrs = {"Origin": base, "x-tabularis-csrf": csrf}
            existing_res = sess.post(
                f"{base}/api/v1/rpc/get_connections_with_groups",
                # Supply Origin + CSRF token for Tabularis RPC call.
                headers=rpc_hdrs,
                timeout=10,
            )
            if not existing_res.ok:
                return False
            # Extract connection names currently stored in Tabularis config.
            existing_names = {
                c.get("name")
                for c in existing_res.json().get("data", {}).get("connections", [])
                # Guard against malformed non-dict elements in connections list.
                if isinstance(c, dict)
            }
            # Save each missing connection spec via `/api/v1/rpc/save_connection`.
            for payload in specs:
                # Skip connection names already configured in Tabularis storage.
                if payload["name"] in existing_names:
                    continue
                saved = sess.post(
                    f"{base}/api/v1/rpc/save_connection",
                    # Supply CSRF + Origin headers required by Tabularis RPC middleware.
                    headers=rpc_hdrs,
                    json=payload,
                    timeout=10,
                )
                # Abort provisioning on HTTP error saving connection spec.
                if not saved.ok:
                    return False
            # Enforce light theme (`tabularis-light`) without OS dark-mode synchronization.
            cfg_res = sess.post(f"{base}/api/v1/rpc/get_config", headers=rpc_hdrs, json={}, timeout=10)
            if cfg_res.ok:
                cfg_data = cfg_res.json().get("data") or {}
                # Save explicit light theme if unset or OS dark-mode follow is still on.
                if not cfg_data.get("theme") or cfg_data.get("followSystemTheme") is not False:
                    # Persist explicit light-theme config on Tabularis instance.
                    sess.post(
                        f"{base}/api/v1/rpc/save_config",
                        headers=rpc_hdrs,
                        # Disable OS dark-mode sync and force `tabularis-light`.
                        json={"config": {"theme": "tabularis-light", "followSystemTheme": False}},
                        timeout=10,
                    )
        # Return True after connections and light theme are synchronized.
        return True
    except (requests.RequestException, ValueError):
        return False


def _build_host_env(env_map: dict[str, str], repo_root: Path = REPO_ROOT) -> dict[str, str]:
    """Resolve absolute ``DAGSTER_HOME`` and ``DUCKDB_PATH`` for host-launched background services.

    Args:
        env_map: Parsed ``.env`` variable mapping.
        repo_root: Repository root directory.

    Returns:
        Merged environment dictionary with absolute ``DAGSTER_HOME`` and ``DUCKDB_PATH``.
    """
    # Merge `.env` overrides onto `os.environ` and ensure `DAGSTER_HOME` directory exists.
    merged = {**os.environ, **env_map}
    raw_dagster = merged.get("DAGSTER_HOME", "").strip()
    # Resolve default `.dagster` directory or anchor relative `DAGSTER_HOME` path.
    if not raw_dagster:
        dagster_home = repo_root / ".dagster"
    elif not Path(raw_dagster).is_absolute():
        # Anchor relative `DAGSTER_HOME` against repository root.
        dagster_home = (repo_root / raw_dagster).resolve()
    else:
        dagster_home = Path(raw_dagster)
    # Create Dagster home directory and resolve absolute DuckDB path.
    dagster_home.mkdir(parents=True, exist_ok=True)
    merged["DAGSTER_HOME"] = str(dagster_home)

    # Anchor relative `DUCKDB_PATH` against `repo_root` so host services share one DB file.
    raw_duck = merged.get("DUCKDB_PATH", "data/university_lakehouse.duckdb").strip()
    duck_path = Path(raw_duck) if Path(raw_duck).is_absolute() else (repo_root / raw_duck).resolve()
    merged["DUCKDB_PATH"] = str(duck_path)
    return merged


def start_host_services(env_map: dict[str, str], repo_root: Path = REPO_ROOT) -> None:
    r"""Start Dagster (``:3000``) and EduAI (``:8502``) in new process groups with PID tracking.

    Args:
        env_map: Environment variable mapping.
        repo_root: Repository root directory.
    """
    # Ensure `logs/` exists and prepare resolved host process environment.
    logs_dir = repo_root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    proc_env = _build_host_env(env_map, repo_root=repo_root)

    # Spawn detached Dagster dev server if port 3000 is not already answering.
    if not _is_http_up("http://127.0.0.1:3000/"):
        # Prepend `02-elt-and-orchestration` to PYTHONPATH for Dagster definitions import.
        dagster_env = {**proc_env, "PYTHONPATH": str(repo_root / "02-elt-and-orchestration")}
        dagster_cmd = [str(venv_executable("dagster", repo_root)), "dev", "-f", "orchestration/definitions.py", "-h", "127.0.0.1", "-p", "3000"]
        with (logs_dir / "dagster.log").open("ab") as logf:
            if os.name == "nt":
                # Detach process group cleanly on Windows via `CREATE_NEW_PROCESS_GROUP`.
                proc = subprocess.Popen(
                    dagster_cmd,
                    cwd=repo_root / "02-elt-and-orchestration",
                    env=dagster_env,
                    # Redirect stdin/stdout/stderr to `logs/dagster.log`.
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )
            else:
                # Start new POSIX session (`setsid`) so Dagster outlives parent script.
                proc = subprocess.Popen(
                    dagster_cmd,
                    cwd=repo_root / "02-elt-and-orchestration",
                    env=dagster_env,
                    # Detach stdio into `logs/dagster.log` under a new session ID.
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            # Record PID file for `scripts/stop_stack.py` graceful shutdown.
            (logs_dir / "dagster.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        wait_for_http("http://127.0.0.1:3000/", "Dagster UI", timeout_s=60)

    # Spawn detached EduAI web app if `IR_AI_PORT` `/healthz` is not already answering.
    ai_port = proc_env.get("IR_AI_PORT", "8502")
    if not _is_http_up(f"http://127.0.0.1:{ai_port}/healthz"):
        # Launch EduAI Flask/Waitress server via `.venv` Python executable.
        eduai_cmd = [str(venv_executable("python", repo_root)), "04-bi-and-analytics/ai_assistant/web_app.py"]
        with (logs_dir / "eduai.log").open("ab") as logf:
            if os.name == "nt":
                # Detach EduAI process group on Windows.
                proc = subprocess.Popen(
                    eduai_cmd,
                    cwd=repo_root,
                    env=proc_env,
                    # Redirect all stdio streams into `logs/eduai.log`.
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )
            else:
                # Start new POSIX session (`setsid`) so EduAI outlives parent script.
                proc = subprocess.Popen(
                    eduai_cmd,
                    cwd=repo_root,
                    env=proc_env,
                    # Detach stdio into `logs/eduai.log` under a new session ID.
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            # Record EduAI PID and wait up to 45s for `/healthz`.
            (logs_dir / "eduai.pid").write_text(f"{proc.pid}\n", encoding="utf-8")
        wait_for_http(f"http://127.0.0.1:{ai_port}/healthz", "EduAI", timeout_s=45)


def start_stack(mode: str = "full", repo_root: Path = REPO_ROOT) -> None:
    r"""Resume all configured edu-oss services without re-seeding or rebuilding dbt.

    Args:
        mode: Target stack mode (``"full"``, ``"core"``, or ``"prod"``).
        repo_root: Repository root directory.

    Raises:
        RuntimeError: If initialization prerequisites or readiness probes fail.
    """
    # Validate initialization markers and load `.env` configuration.
    check_initialized(mode=mode, repo_root=repo_root)
    raw_env = dotenv_values(repo_root / ".env")
    env_map = {k: v for k, v in raw_env.items() if k and v is not None}

    # Handle unified `prod` Compose resume path early after validating `.env`.
    if mode == "prod":
        subprocess.run([str(venv_executable("python", repo_root)), "scripts/validate_env.py"], cwd=repo_root, check=True)
        # Start unified production Compose stack in detached mode.
        subprocess.run(
            ["docker", "compose", "-f", str(repo_root / PROD_COMPOSE_FILE), "up", "-d"],
            # Run from repo root and enforce zero exit code.
            cwd=repo_root,
            check=True,
        )
        print("Started unified containerized stack (deploy/docker-compose.prod.yml).")
        return

    # Resume Phase 1 data containers and ensure Tabularis Web syncs latest BI DuckDB.
    print("==> Resuming Phase 1 (PostgreSQL 16 + PgBouncer + MinIO + Tabularis)...")
    phase1_env = _tabularis_dev_env(env_map)
    start_compose_phase("phase1", repo_root=repo_root, env=phase1_env)
    # Ensure Tabularis Web container is running alongside Phase 1 datastores.
    subprocess.run(
        [
            "docker",
            "compose",
            # Target Phase 1 Compose manifest with `phase1` profile to ensure Tabularis is up.
            "-f",
            str(repo_root / PHASE_COMPOSE_SPECS["phase1"][0]),
            "--profile",
            "phase1",
            # Bring up Tabularis container cleanly without blocking on other services.
            "up",
            "-d",
            "tabularis",
        ],
        # Run Compose command from repo root with expanded Tabularis CORS origins.
        cwd=repo_root,
        env=phase1_env,
        # Suppress Compose stdout/stderr noise during resume.
        stdout=subprocess.DEVNULL,
        # Ignore non-fatal sync errors if Tabularis container is disabled.
        stderr=subprocess.DEVNULL,
        check=False,
    )
    # Wait for Postgres and MinIO readiness, then sync BI DuckDB into Tabularis volume.
    wait_for_postgres(env_map, timeout_s=60)
    wait_for_http("http://127.0.0.1:9000/minio/health/live", "MinIO", timeout_s=60)
    # Sync updated BI DuckDB snapshot into the Tabularis container volume.
    subprocess.run(
        [
            "docker",
            "exec",
            # Run DuckDB snapshot sync inside running Tabularis Web container.
            "eduoss-tabularis",
            "/usr/local/bin/eduoss-sync-duckdb.sh",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    import warnings

    deadline = time.time() + 60
    # Wait up to 60s for Tabularis HTTPS `/healthz` to respond HTTP 200.
    while time.time() < deadline:
        # Ignore transient TLS/connection errors while Tabularis finishes booting.
        try:
            # Suppress self-signed HTTPS probe warnings scoped strictly to this check.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                if requests.get("https://127.0.0.1:8978/healthz", verify=False, timeout=3).status_code == 200:
                    break
        except requests.RequestException:
            # Continue polling until Tabularis binds port 8978.
            pass
        time.sleep(2)
    else:
        raise RuntimeError("Timed out waiting for Tabularis Web at https://127.0.0.1:8978/healthz")
    # Seed Tabularis Postgres, PgBouncer, and DuckDB connections idempotently.
    if ensure_tabularis_provisioned(env_map):
        print("    Provisioned Tabularis Web (PostgreSQL + PgBouncer + DuckDB).")

    # Resume Governance, BI, and ITSM phases when running in `full` mode.
    if mode == "full":
        print("==> Resuming OpenMetadata (:8585), Apache Superset (:8088), and Frappe Helpdesk (:8089)...")
        start_compose_phase("governance", repo_root=repo_root)
        # Resume Superset BI and Frappe ITSM Compose stacks.
        start_compose_phase("bi", repo_root=repo_root)
        start_compose_phase("itsm", repo_root=repo_root)
        # Wait for OpenMetadata and repair empty OpenSearch index if needed.
        wait_for_http("http://127.0.0.1:8585/api/v1/system/version", "OpenMetadata", timeout_s=150)
        if ensure_openmetadata_search_index(env_map):
            print("    Reindexed OpenMetadata OpenSearch catalog from preserved MySQL state.")
        # Wait for Superset and bootstrap dashboards/RLS if ephemeral DB was reset.
        wait_for_http("http://127.0.0.1:8088/health", "Apache Superset", timeout_s=90)
        if ensure_superset_bootstrapped(env_map, repo_root=repo_root):
            print("    Bootstrapped Apache Superset admin, duckdb_engine, RLS personas, and 14 charts.")
        wait_for_http("http://127.0.0.1:8089/api/method/ping", "Frappe Helpdesk", timeout_s=150)

    # Start host-managed Dagster and EduAI processes and print service summary URLs.
    print("==> Starting Dagster (:3000) & EduAI (:8502)...")
    start_host_services(env_map, repo_root=repo_root)

    # Emit operator-friendly service endpoint summary matching active mode.
    pg_port = env_map.get("SIS_POSTGRES_PORT", "5432")
    print(f"\n✅ edu-oss resumed ({mode}) without re-seeding:")
    print(f"   - Postgres / PgBouncer : 127.0.0.1:{pg_port} / :6432")
    # Print Tabularis, MinIO, Dagster, and EduAI local URLs.
    print("   - Tabularis (DBM Web)  : https://127.0.0.1:8978")
    print("   - MinIO Console        : http://127.0.0.1:9001")
    print("   - Dagster UI           : http://127.0.0.1:3000")
    print("   - EduAI (Local Chat)   : http://127.0.0.1:8502")
    # Print Governance, BI, and Helpdesk URLs when resumed in `full` mode.
    if mode == "full":
        print("   - OpenMetadata         : http://127.0.0.1:8585")
        print("   - Apache Superset      : http://127.0.0.1:8088")
        print("   - Frappe Helpdesk      : http://127.0.0.1:8089/helpdesk")


def main() -> int:
    """CLI entry point parsing ``--core`` / ``--prod`` flags and invoking ``start_stack``.

    Returns:
        ``0`` on success, ``1`` on initialization or container startup failure.
    """
    # Parse mutually exclusive `--core` vs `--prod` mode flags (default: `full`).
    parser = argparse.ArgumentParser(description="Resume an initialized edu-oss stack without re-seeding.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--core", action="store_true", help="Resume core Phase 1 + Dagster + EduAI only")
    group.add_argument("--prod", action="store_true", help="Resume deploy/docker-compose.prod.yml stack")
    # Parse CLI arguments and map mutually exclusive toggles to mode string.
    args = parser.parse_args()

    # Map parsed flags to mode string and handle startup exceptions cleanly.
    mode = "prod" if args.prod else ("core" if args.core else "full")
    try:
        # Resume target stack mode and report concise errors on failure.
        start_stack(mode=mode)
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        # Print concise error message to stderr and return non-zero exit code.
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
