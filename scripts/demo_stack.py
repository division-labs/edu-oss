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
    """Resolve a lowercase RFC 3986 ``.local`` mDNS hostname for cross-device LAN development.

    Returns:
        Normalized lowercase mDNS hostname (or ``localhost`` when no LAN name is available).
    """
    # Prefer macOS Bonjour LocalHostName so mDNS matches Safari/Edge LAN resolution.
    raw = ""
    if sys.platform == "darwin":
        # Invoke macOS scutil cleanly without raising on non-standard environments.
        res = subprocess.run(
            ["scutil", "--get", "LocalHostName"],
            # Capture stdout text and tolerate non-zero return codes cleanly.
            capture_output=True,
            text=True,
            check=False,
        )
        # Accept non-empty LocalHostName when scutil succeeds.
        if res.returncode == 0 and res.stdout.strip():
            raw = res.stdout.strip()
    # Fall back to the short socket hostname on Linux/Windows or headless hosts.
    if not raw:
        raw = socket.gethostname().split(".", 1)[0].strip()
    # Sanitize to lowercase RFC 3986 DNS label characters to avoid OIDC redirect mismatches.
    cleaned = re.sub(r"[^a-z0-9-]", "-", raw.lower()).strip("-") or "localhost"
    return cleaned if cleaned == "localhost" else f"{cleaned}.local"


def sync_demo_localhost_redirect(domain: str, *, tls_dir: Path | None = None) -> Path:
    """Maintain a demo-only ``localhost -> https://<domain>`` redirect when bound to a non-loopback host.

    Args:
        domain: Active demo hostname (e.g., ``localhost`` or a ``.local`` LAN host).
        tls_dir: Optional override directory holding Caddy demo TLS config snippets.

    Returns:
        Path to the managed ``localhost-redirect.caddy`` snippet file.
    """
    # Ensure the Caddy demo-sites include directory exists before writing or pruning.
    target = (tls_dir or DEFAULT_DEMO_TLS_DIR).expanduser().resolve()
    sites_dir = target / "demo-sites"
    sites_dir.mkdir(parents=True, exist_ok=True)
    redir_file = sites_dir / "localhost-redirect.caddy"
    # Emit a temporary 307 redirect when bound to a non-loopback LAN host, else prune it.
    norm = domain.strip().lower()
    if norm and norm not in _DEMO_LOOPBACK_HOSTS:
        # Write Caddy virtual-host block forwarding localhost HTTPS traffic to the active host.
        redir_file.write_text(
            "localhost {\n"
            "\ttls internal\n"
            f"\tredir https://{norm}{{uri}} temporary\n"
            "}\n",
            encoding="utf-8",
        )
        # Keep the Caddy config snippet world-readable inside the unprivileged Caddy container.
        if os.name != "nt":
            os.chmod(redir_file, 0o644)
    elif redir_file.exists():
        # Remove stale redirect snippet when switching back to localhost.
        redir_file.unlink()
    return redir_file


def build_demo_env(
    env_map: dict[str, str],
    extra_profiles: tuple[str, ...] = (),
    config_overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    """Merge ``.env`` + host environment + ``--config`` overrides with turnkey Portal + Dex OIDC defaults.

    Args:
        env_map: Parsed ``.env`` variable mapping.
        extra_profiles: Additional Compose profiles requested via CLI flags.
        config_overrides: Optional overrides derived from ``eduoss.provision.json``.

    Returns:
        Complete merged environment dictionary ready for Compose subprocesses.
    """
    # Merge `.env`, live environment, and provision overrides; extract domain and profiles.
    merged = {**env_map, **os.environ, **(config_overrides or {})}
    domain = (merged.get("EDUOSS_DOMAIN") or "localhost").strip().lower() or "localhost"
    profiles: list[str] = []
    # Deduplicate Compose profiles across `COMPOSE_PROFILES` and `extra_profiles`.
    raw_profiles = merged.get("COMPOSE_PROFILES", "")
    default_profiles = extra_profiles if extra_profiles else DEMO_PROFILES
    for item in [*raw_profiles.split(","), *default_profiles]:
        cleaned = item.strip()
        # Preserve insertion order while dropping empty or duplicate profile tokens.
        if cleaned and cleaned not in profiles:
            profiles.append(cleaned)
    # Fall back to `DEMO_PROFILES` when resolved profile list is empty.
    if not profiles:
        profiles = list(DEMO_PROFILES)

    # Resolve TLS mode, base origin, OIDC client settings, and deployment security posture.
    tls_mode = (merged.get("EDUOSS_TLS_MODE") or "internal").strip() or "internal"
    base_url = (merged.get("EDUOSS_BASE_URL") or f"https://{domain}").rstrip("/")
    oidc_client_id = (merged.get("OIDC_CLIENT_ID") or "eduoss-portal").strip() or "eduoss-portal"
    eduoss_env = (merged.get("EDUOSS_ENV") or "demo").strip() or "demo"
    # Derive `standup` profile automatically when `EDUOSS_ENV=production`.
    sec_profile = (
        merged.get("EDUOSS_SECURITY_PROFILE") or ("standup" if eduoss_env == "production" else "demo")
    ).strip() or "demo"
    # Gate deterministic local placeholder secrets strictly to non-production/non-standup runs.
    is_dev_or_demo = eduoss_env != "production" and sec_profile != "standup"
    # Resolve OIDC client secret with a demo-only placeholder when outside production/standup.
    oidc_secret = (
        merged.get("OIDC_CLIENT_SECRET")
        or ("change_me_oidc_client_secret" if is_dev_or_demo else "")
    ).strip()
    # Resolve synthetic vs campus source routing and OIDC issuer URL (Dex vs external IdP).
    source_mode = (merged.get("SOURCE_MODE") or "synthetic").strip() or "synthetic"
    source_erp = merged["SOURCE_ERP"].strip() if "SOURCE_ERP" in merged else ""
    ingestion_target = (merged.get("INGESTION_TARGET") or "postgres_ods").strip() or "postgres_ods"
    ingestion_tier = (merged.get("INGESTION_TIER") or "3").strip() or "3"
    # Activate or omit the local Compose `ods` profile according to resolved ODS topology.
    local_ods_needed = uses_local_postgres_ods(
        {**merged, "SOURCE_MODE": source_mode, "INGESTION_TARGET": ingestion_target}
    )
    # Prepend `ods` when local Postgres is required or strip it for external/lakehouse-only modes.
    if local_ods_needed and "ods" not in profiles:
        profiles.insert(0, "ods")
    elif not local_ods_needed and "ods" in profiles:
        profiles = [p for p in profiles if p != "ods"]
    # Resolve OIDC issuer URL and detect whether embedded Dex handles authentication.
    oidc_issuer_url = (merged.get("OIDC_ISSUER_URL") or f"{base_url}/dex").strip()
    is_dex_issuer = oidc_issuer_url.rstrip("/").endswith("/dex") or "://dex:" in oidc_issuer_url

    # Read raw SIS Postgres host from merged environment configuration.
    raw_sis_host = (merged.get("SIS_POSTGRES_HOST") or "").strip()
    # Map loopback or blank SIS Postgres host to the in-network Docker service name.
    effective_sis_host = (
        "sis-postgres"
        if raw_sis_host.lower() in {"", "127.0.0.1", "localhost", "::1"}
        else raw_sis_host
    )
    # Read optional ODS Postgres host override from merged environment configuration.
    raw_ods_host = (merged.get("ODS_POSTGRES_HOST") or "").strip()
    # Map loopback ODS Postgres host to the in-network Docker service name while preserving remote hosts.
    effective_ods_host = (
        "sis-postgres"
        if raw_ods_host.lower() in {"127.0.0.1", "localhost", "::1"}
        else raw_ods_host
    )

    # Populate turnkey defaults without overwriting explicit caller overrides.
    defaults = {
        "SIS_POSTGRES_HOST": effective_sis_host,
        "ODS_POSTGRES_HOST": effective_ods_host,
        # Export active environment and security posture flags.
        "EDUOSS_ENV": eduoss_env,
        "EDUOSS_SECURITY_PROFILE": sec_profile,
        # Toggle ML profile flag and MFA/analyst risk defaults per security posture.
        "EDUOSS_ML_ENABLED": "true" if "ml" in profiles else "false",
        "EDUOSS_REQUIRE_MFA": (merged.get("EDUOSS_REQUIRE_MFA") or ("true" if sec_profile == "standup" else "false")).strip(),
        # Disable high-risk Tabularis analyst SQL under `standup` profile.
        "TABULARIS_ANALYST_ALLOW_HIGH_RISK": (
            merged.get("TABULARIS_ANALYST_ALLOW_HIGH_RISK") or ("false" if sec_profile == "standup" else "true")
        ).strip(),
        # Export active Compose profiles and synthetic/campus ingestion routing vars.
        "COMPOSE_PROFILES": ",".join(profiles),
        "SOURCE_MODE": source_mode,
        "SOURCE_ERP": source_erp,
        "INGESTION_TARGET": ingestion_target,
        # Export progressive tier, Caddy domain/TLS mode, base URL, and pull policy.
        "INGESTION_TIER": ingestion_tier,
        "EDUOSS_DOMAIN": domain,
        "EDUOSS_SITE_ADDRESS": (merged.get("EDUOSS_SITE_ADDRESS") or domain).strip() or domain,
        "EDUOSS_TLS_MODE": tls_mode,
        # Export base URL, image pull policy, and GPU/host Ollama upstream routing.
        "EDUOSS_BASE_URL": base_url,
        "EDUOSS_PULL_POLICY": (merged.get("EDUOSS_PULL_POLICY") or "missing").strip() or "missing",
        # Route Ollama to GPU container when `gpu` profile is active, else host gateway.
        "EDUOSS_OLLAMA_UPSTREAM": (
            merged.get("EDUOSS_OLLAMA_UPSTREAM")
            or ("ollama:11434" if "gpu" in profiles else "host.docker.internal:11434")
        ).strip(),
        # Export CPU fallback flag and OIDC issuer/client credentials.
        "EDUOSS_ALLOW_CPU_FALLBACK": (merged.get("EDUOSS_ALLOW_CPU_FALLBACK") or "true").strip(),
        "OIDC_ISSUER_URL": oidc_issuer_url,
        "OIDC_CLIENT_ID": oidc_client_id,
        "OIDC_CLIENT_SECRET": oidc_secret,
        # Configure oauth2-proxy discovery skip and internal Dex token/JWKS endpoints.
        "OAUTH2_PROXY_SKIP_OIDC_DISCOVERY": (
            merged.get("OAUTH2_PROXY_SKIP_OIDC_DISCOVERY") or ("true" if is_dex_issuer else "false")
        ).strip(),
        # Point browser login redirect to public `/dex/auth` when embedded Dex is used.
        "OAUTH2_PROXY_LOGIN_URL": (
            merged.get("OAUTH2_PROXY_LOGIN_URL") or (f"{base_url}/dex/auth" if is_dex_issuer else "")
        ).strip(),
        # Route backchannel token exchange and JWKS verification directly to `dex:5556`.
        "OAUTH2_PROXY_REDEEM_URL": (
            merged.get("OAUTH2_PROXY_REDEEM_URL") or ("http://dex:5556/dex/token" if is_dex_issuer else "")
        ).strip(),
        # Point JWKS key verification to internal `http://dex:5556/dex/keys`.
        "OAUTH2_PROXY_OIDC_JWKS_URL": (
            merged.get("OAUTH2_PROXY_OIDC_JWKS_URL") or ("http://dex:5556/dex/keys" if is_dex_issuer else "")
        ).strip(),
        # Configure oauth2-proxy callback URL, prompt mode, and internal TLS verification skip.
        "OAUTH2_PROXY_REDIRECT_URL": (merged.get("OAUTH2_PROXY_REDIRECT_URL") or f"{base_url}/oauth2/callback").strip(),
        "OAUTH2_PROXY_APPROVAL_PROMPT": (merged.get("OAUTH2_PROXY_APPROVAL_PROMPT") or "auto").strip(),
        # Skip TLS verification on internal self-signed Caddy/Dex backchannel endpoints.
        "OAUTH2_PROXY_SSL_INSECURE_SKIP_VERIFY": (
            merged.get("OAUTH2_PROXY_SSL_INSECURE_SKIP_VERIFY") or ("true" if tls_mode == "internal" else "false")
        ).strip(),
        # Export public console URLs for Cookbook, Superset, Frappe Helpdesk, and OpenMetadata.
        "COOKBOOK_PUBLIC_URL": (merged.get("COOKBOOK_PUBLIC_URL") or f"{base_url}/cookbook").strip(),
        "SUPERSET_PUBLIC_URL": (merged.get("SUPERSET_PUBLIC_URL") or f"{base_url}/superset").strip(),
        "FRAPPE_PUBLIC_URL": (merged.get("FRAPPE_PUBLIC_URL") or f"{base_url}/helpdesk").strip(),
        "OPENMETADATA_PUBLIC_URL": (merged.get("OPENMETADATA_PUBLIC_URL") or f"{base_url}/governance").strip(),
        # Export public URLs and CORS settings for Dagster, EduAI, and Tabularis Web.
        "DAGSTER_PUBLIC_URL": (merged.get("DAGSTER_PUBLIC_URL") or f"{base_url}/dagster").strip(),
        "EDUAI_PUBLIC_URL": (merged.get("EDUAI_PUBLIC_URL") or f"{base_url}/eduai").strip(),
        "TABULARIS_PUBLIC_URL": (merged.get("TABULARIS_PUBLIC_URL") or base_url).strip(),
        "TABULARIS_ALLOWED_ORIGINS": (merged.get("TABULARIS_ALLOWED_ORIGINS") or base_url).strip(),
        # Export Tabularis reverse-proxy shared secrets with deterministic demo fallbacks.
        "TABULARIS_WEB_PROXY_SECRET": (
            merged.get("TABULARIS_WEB_PROXY_SECRET")
            or ("change_me_tabularis_proxy_secret_32chars" if is_dev_or_demo else "")
        ).strip(),
        # Export shared provisioning token for automated Tabularis connection sync.
        "TABULARIS_PROVISIONING_TOKEN": (
            merged.get("TABULARIS_PROVISIONING_TOKEN")
            or ("change_me_tabularis_provisioning_token_32chars" if is_dev_or_demo else "")
        ).strip(),
    }
    # Populate local development/demo fallback passwords only when outside production/standup modes.
    if is_dev_or_demo:
        defaults.update(
            {
                # Core Postgres OLTP, MinIO root, and Superset metadata/app credentials.
                "SIS_POSTGRES_PASSWORD": (merged.get("SIS_POSTGRES_PASSWORD") or "change_me_local_oltp").strip(),
                "MINIO_ROOT_PASSWORD": (merged.get("MINIO_ROOT_PASSWORD") or "change_me_local_minio").strip(),
                "SUPERSET_DB_PASSWORD": (merged.get("SUPERSET_DB_PASSWORD") or "change_me_superset_db").strip(),
                "SUPERSET_SECRET_KEY": (merged.get("SUPERSET_SECRET_KEY") or "change_me_superset_secret_key").strip(),
                # Superset admin, Frappe Helpdesk DB/admin, and OpenMetadata DB credentials.
                "SUPERSET_PASSWORD": (merged.get("SUPERSET_PASSWORD") or "admin").strip(),
                "FRAPPE_DB_ROOT_PASSWORD": (merged.get("FRAPPE_DB_ROOT_PASSWORD") or "admin").strip(),
                "FRAPPE_PASSWORD": (merged.get("FRAPPE_PASSWORD") or "admin").strip(),
                "OM_DB_PASSWORD": (merged.get("OM_DB_PASSWORD") or "openmetadata_local_pw").strip(),
                # MLflow DB, Tabularis session, backup GPG, and Keycloak admin fallback credentials.
                "MLFLOW_DB_PASSWORD": (merged.get("MLFLOW_DB_PASSWORD") or "change_me_mlflow_db").strip(),
                "TABULARIS_SECRET_KEY": (merged.get("TABULARIS_SECRET_KEY") or "change_me_tabularis_secret_key_16").strip(),
                "BACKUP_GPG_PASSPHRASE": (merged.get("BACKUP_GPG_PASSPHRASE") or "change_me_backup_gpg_passphrase").strip(),
                "KEYCLOAK_ADMIN_PASSWORD": (merged.get("KEYCLOAK_ADMIN_PASSWORD") or "change_me_keycloak_admin").strip(),
                # Valid 32-byte base64 AES cookie secret for local oauth2-proxy sessions.
                "OAUTH2_PROXY_COOKIE_SECRET": (
                    merged.get("OAUTH2_PROXY_COOKIE_SECRET") or "Y2hhbmdlX21lXzMyX2J5dGVfY29va2llX3NlY3JldCE="
                ).strip(),
                # Export scoped MinIO IAM service-account keys for Bronze/Gold/Backup/ML workloads.
                "MINIO_BRONZE_WRITER_ACCESS_KEY": (merged.get("MINIO_BRONZE_WRITER_ACCESS_KEY") or "eduoss-bronze-writer").strip(),
                "MINIO_BRONZE_WRITER_SECRET_KEY": (merged.get("MINIO_BRONZE_WRITER_SECRET_KEY") or "demo_bronze_writer_secret_2026").strip(),
                "MINIO_GOLD_READER_ACCESS_KEY": (merged.get("MINIO_GOLD_READER_ACCESS_KEY") or "eduoss-gold-reader").strip(),
                "MINIO_GOLD_READER_SECRET_KEY": (merged.get("MINIO_GOLD_READER_SECRET_KEY") or "demo_gold_reader_secret_2026").strip(),
                # Export Gold writer, Backup writer, and ML pipeline MinIO IAM credentials.
                "MINIO_GOLD_WRITER_ACCESS_KEY": (merged.get("MINIO_GOLD_WRITER_ACCESS_KEY") or "eduoss-gold-writer").strip(),
                "MINIO_GOLD_WRITER_SECRET_KEY": (merged.get("MINIO_GOLD_WRITER_SECRET_KEY") or "demo_gold_writer_secret_2026").strip(),
                "MINIO_BACKUP_WRITER_ACCESS_KEY": (merged.get("MINIO_BACKUP_WRITER_ACCESS_KEY") or "eduoss-backup-writer").strip(),
                "MINIO_BACKUP_WRITER_SECRET_KEY": (merged.get("MINIO_BACKUP_WRITER_SECRET_KEY") or "demo_backup_writer_secret_2026").strip(),
                # Export ML pipeline scoped MinIO IAM credentials.
                "MINIO_ML_PIPELINE_ACCESS_KEY": (merged.get("MINIO_ML_PIPELINE_ACCESS_KEY") or "eduoss-ml-pipeline").strip(),
                "MINIO_ML_PIPELINE_SECRET_KEY": (merged.get("MINIO_ML_PIPELINE_SECRET_KEY") or "demo_ml_pipeline_secret_2026").strip(),
            }
        )
    merged.update(defaults)
    return merged


def _load_env_file(repo_root: Path) -> dict[str, str]:
    """Parse ``.env`` variables from ``repo_root`` using pure stdlib helper.

    Args:
        repo_root: Repository root directory containing ``.env``.

    Returns:
        Dictionary of parsed key-value environment strings.
    """
    return parse_env_file(repo_root / ".env")


def _compose_cmd(
    repo_root: Path,
    profiles: tuple[str, ...] = DEMO_PROFILES,
    project: str = DEMO_PROJECT,
    extra_compose_files: tuple[str, ...] = (),
) -> list[str]:
    """Assemble ``docker compose`` argv list with overlay files, project name, and active profiles.

    Args:
        repo_root: Repository root directory.
        profiles: Active Compose profile names.
        project: Compose project name (defaults to ``eduoss_demo``).
        extra_compose_files: Optional relative overlay Compose file paths.

    Returns:
        Command argv list beginning with ``["docker", "compose", ...]``.
    """
    # Delegate to the shared Compose command builder targeting `deploy/docker-compose.prod.yml`.
    return compose_cmd(
        repo_root,
        PROD_COMPOSE_FILE,
        # Forward active profiles, Compose project namespace, and optional TLS overlays.
        profiles=profiles,
        project=project,
        extra_compose_files=extra_compose_files,
    )


def _container_name(service: str, project: str = DEMO_PROJECT) -> str:
    """Return Compose v2 container name ``<project>-<service>-1``.

    Args:
        service: Docker Compose service key.
        project: Compose project prefix (defaults to ``eduoss_demo``).

    Returns:
        Formatted Compose v2 container name.
    """
    return f"{project}-{service}-1"


def _bootstrap_compose_files(repo_root: Path, dev_mount: bool = False) -> tuple[str, ...]:
    """Return optional Compose overlay files for ephemeral bootstrap execution.

    Args:
        repo_root: Repository root directory.
        dev_mount: When ``True``, include ``deploy/docker-compose.dev.yml`` for ``:ro`` script mounts.

    Returns:
        Tuple of relative Compose override paths (empty when immutable prod image mode is active).
    """
    # Overlay read-only local script mounts only when explicitly requested via `--dev` / `DEV=1`.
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
    """Execute an ephemeral ``eduoss-bootstrap`` job container on ``eduoss_data_internal`` and auto-remove.

    Args:
        repo_root: Repository root directory.
        env: Merged host/Compose environment mapping.
        args: Subcommand and CLI flags passed to ``console_provisioners.py``.
        env_vars: Optional scoped environment overrides injected into the ephemeral container.
        check: Raise ``CalledProcessError`` on non-zero exit when ``True``.
        dev_mount: Overlay ``deploy/docker-compose.dev.yml`` when ``True``.
        ui: Optional ``StepProgress`` UI controller.

    Returns:
        Completed ``subprocess.CompletedProcess`` for the ephemeral container run.
    """
    # Build `docker compose --profile bootstrap run --rm --no-deps` command.
    cmd = [
        *_compose_cmd(
            repo_root,
            profiles=("bootstrap",),
            # Attach optional `:ro` dev script override when requested.
            extra_compose_files=_bootstrap_compose_files(repo_root, dev_mount=dev_mount),
        ),
        "run",
        "--rm",
        "--no-deps",
    ]
    # Inject per-command credentials/flags strictly into this short-lived container invocation.
    for key, val in (env_vars or {}).items():
        cmd.extend(["-e", f"{key}={val}"])
    cmd.extend(["bootstrap", *args])
    # Route command output through StepProgress log file when UI is active.
    if ui is not None:
        return ui.run(cmd, cwd=repo_root, env=env, check=check)
    return subprocess.run(cmd, cwd=repo_root, env=env, text=True, check=check)


def _stage_a_services(
    active_profiles: tuple[str, ...],
    mem_gib: float | None,
    *,
    include_local_ods: bool = True,
) -> list[str]:
    """Return Stage A services; on >=10 GiB VMs pre-start slow non-DuckDB DB/init services concurrently.

    Args:
        active_profiles: Active Docker Compose profile tuple for this deployment.
        mem_gib: Detected Docker host RAM in GiB, or ``None`` if unknown.
        include_local_ods: Whether local Compose ``sis-postgres`` should be started in Stage A.

    Returns:
        Ordered list of Compose service names to launch in Stage A.
    """
    # Always start MinIO and Dagster first; include `sis-postgres` only when local ODS is active.
    services = ["sis-postgres", "minio", "dagster-webserver"] if include_local_ods else ["minio", "dagster-webserver"]
    # Pre-warm slow non-DuckDB metadata/helpdesk databases in parallel on >=10 GiB hosts.
    if mem_gib is None or mem_gib >= 10.0:
        services.extend(
            [
                # Superset metadata DB and OpenMetadata relational backend.
                "superset-db",
                "openmetadata-mysql",
                # Elastic/OpenSearch, Frappe MariaDB, and Redis caches.
                "openmetadata-elasticsearch",
                "frappe-mariadb",
                "frappe-redis-cache",
                # Frappe queue Redis, one-shot site init, and Dex OIDC IdP.
                "frappe-redis-queue",
                "frappe-create-site",
                "dex",
            ]
        )
        # Pre-start MLflow database if `ml` profile is enabled.
        if "ml" in active_profiles:
            services.append("mlflow-db")
    return services


def _get_docker_mem_gib() -> float | None:
    """Query ``docker info`` for total Docker VM memory in GiB (or ``None`` if unavailable).

    Returns:
        Docker Engine memory limit in GiB, or ``None`` if unavailable.
    """
    # Query Docker Engine MemTotal in bytes and convert to GiB.
    res = subprocess.run(
        ["docker", "info", "--format", "{{.MemTotal}}"],
        capture_output=True,
        # Capture plain integer stdout without raising when Docker daemon is stopped.
        text=True,
        check=False,
    )
    if res.returncode != 0:
        # Return None if Docker returned non-numeric output.
        return None
    # Parse positive integer byte count cleanly into GiB float.
    raw = res.stdout.strip()
    try:
        mem_bytes = int(raw)
    except ValueError:
        return None
    # Convert positive byte total to GiB float.
    return mem_bytes / (1024**3) if mem_bytes > 0 else None


def _recommended_duckdb_mem_limit(mem_gib: float | None, configured: str | None = None) -> str:
    """Choose a safe ``EDUOSS_DUCKDB_MEM_LIMIT`` scaled to the Docker VM's total RAM.

    Args:
        mem_gib: Detected Docker VM memory in GiB.
        configured: Optional explicit caller override.

    Returns:
        DuckDB ``memory_limit`` string (e.g. ``"1200MB"`` or ``"1500MB"``).
    """
    # Respect explicit user override before falling back to VM-RAM-tiered defaults.
    if configured and configured.strip():
        return configured.strip()
    if mem_gib is not None:
        # Cap DuckDB aggressively on small <5.5 GiB or <9.5 GiB Docker VMs.
        if mem_gib < 5.5:
            return "900MB"
        # Cap DuckDB at 1200MB on mid-sized <9.5 GiB Docker VMs.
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
    """Provision MinIO IAM, seed synthetic SIS/dlt/dbt if needed, and build BI DuckDB snapshot.

    Args:
        repo_root: Repository root directory.
        env: Merged Compose environment mapping.
        scale: Synthetic SIS seed scale (``"ci"`` or ``"full"``).
        ui: Optional ``StepProgress`` UI controller.

    Returns:
        ``True`` if synthetic SIS / dbt lakehouse was freshly seeded, ``False`` if reused.
    """
    # Resolve target container names and OLTP Postgres credentials (`*_FILE` or inline env).
    pg_ctr = _container_name("sis-postgres")
    app_ctr = _container_name("dagster-webserver")

    # Resolve Postgres username and optional mounted secret file path.
    pg_user = env.get("SIS_POSTGRES_USER", "sis_admin")
    pg_pw_file = (env.get("SIS_POSTGRES_PASSWORD_FILE") or "").strip()
    # Prefer mounted Docker secret file over inline `SIS_POSTGRES_PASSWORD`.
    pg_pw = (
        Path(pg_pw_file).read_text(encoding="utf-8").strip()
        if (pg_pw_file and Path(pg_pw_file).is_file())
        else env.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp")
    )
    # Read SIS database name and export PGPASSWORD for psql subprocess calls.
    pg_db = env.get("SIS_POSTGRES_DB", "sis_oltp")
    pg_env = {"PGPASSWORD": pg_pw}
    # Forward VM-scaled DuckDB memory cap and dbt thread count into container commands.
    duckdb_mem_limit = env.get("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB")
    elt_env = {
        "EDUOSS_DUCKDB_MEM_LIMIT": duckdb_mem_limit,
        "EDUOSS_DBT_THREADS": env.get("EDUOSS_DBT_THREADS", "2"),
    }
    # Disable Layer 3 synthetic SIS seeding whenever production, standup, or campus mode is active.
    skip_synthetic = (
        env.get("EDUOSS_ENV", "demo").strip().lower() == "production"
        or env.get("EDUOSS_SECURITY_PROFILE", "demo").strip().lower() == "standup"
        # Respect explicit SOURCE_MODE=campus or persistent .campus_initialized marker.
        or env.get("SOURCE_MODE", "synthetic").strip().lower() == "campus"
        or (repo_root / "data" / ".campus_initialized").is_file()
    )

    def _provision_minio_and_check_state() -> tuple[int, bool]:
        """Ensure MinIO buckets/IAM accounts exist and inspect SIS/lakehouse readiness.

        Returns:
            Tuple ``(sis_person_count, lakehouse_complete_bool)``.
        """
        # Update progress UI or print status banner when verbose mode is active.
        if ui is not None:
            ui.update("Creating MinIO buckets & scoped IAM accounts")
        elif ui is None:
            print("==> [2/5] Ensuring MinIO buckets & scoped IAM service accounts, checking Postgres SIS state...")
        # Read MinIO root password from mounted secret file or env default.
        minio_pw_file = (env.get("MINIO_ROOT_PASSWORD_FILE") or "").strip()
        # Resolve MinIO root password from file secret or env default.
        minio_root_pw = (
            Path(minio_pw_file).read_text(encoding="utf-8").strip()
            if (minio_pw_file and Path(minio_pw_file).is_file())
            else env.get("MINIO_ROOT_PASSWORD", "change_me_local_minio")
        )
        # Pass scoped service-account access/secret keys into container MinIO provisioners.
        minio_admin_env = {
            # Root MinIO credentials used by client provisioning commands.
            "MINIO_ROOT_USER": env.get("MINIO_ROOT_USER", "minioadmin"),
            "MINIO_ROOT_PASSWORD": minio_root_pw,
            # Bronze writer service account credentials.
            "MINIO_BRONZE_WRITER_ACCESS_KEY": env.get("MINIO_BRONZE_WRITER_ACCESS_KEY", ""),
            "MINIO_BRONZE_WRITER_SECRET_KEY": env.get("MINIO_BRONZE_WRITER_SECRET_KEY", ""),
            "MINIO_GOLD_READER_ACCESS_KEY": env.get("MINIO_GOLD_READER_ACCESS_KEY", ""),
            # Gold reader and writer service account credentials.
            "MINIO_GOLD_READER_SECRET_KEY": env.get("MINIO_GOLD_READER_SECRET_KEY", ""),
            "MINIO_GOLD_WRITER_ACCESS_KEY": env.get("MINIO_GOLD_WRITER_ACCESS_KEY", ""),
            "MINIO_GOLD_WRITER_SECRET_KEY": env.get("MINIO_GOLD_WRITER_SECRET_KEY", ""),
            # Backup writer and ML pipeline service account credentials.
            "MINIO_BACKUP_WRITER_ACCESS_KEY": env.get("MINIO_BACKUP_WRITER_ACCESS_KEY", ""),
            "MINIO_BACKUP_WRITER_SECRET_KEY": env.get("MINIO_BACKUP_WRITER_SECRET_KEY", ""),
            # ML pipeline scoped MinIO access/secret keys.
            "MINIO_ML_PIPELINE_ACCESS_KEY": env.get("MINIO_ML_PIPELINE_ACCESS_KEY", ""),
            "MINIO_ML_PIPELINE_SECRET_KEY": env.get("MINIO_ML_PIPELINE_SECRET_KEY", ""),
        }
        # Provision Medallion MinIO buckets and least-privilege IAM accounts via ephemeral bootstrap.
        _run_bootstrap(repo_root, env, ["ensure-minio"], env_vars=minio_admin_env, dev_mount=dev_mount, ui=ui)
        # Apply scoped MinIO IAM policies best-effort inside ephemeral bootstrap.
        _run_bootstrap(
            repo_root,
            env,
            # Execute MinIO IAM policy provisioning script inside bootstrap container.
            ["provision-minio-iam"],
            env_vars=minio_admin_env,
            # Ignore IAM script errors gracefully when using external S3/IRSA endpoints.
            check=False,
            dev_mount=dev_mount,
            ui=ui,
        )

        # Skip synthetic Postgres row-count probe when running campus mode or without local ODS.
        if skip_synthetic or not uses_local_postgres_ods(env):
            p_count = 0
        else:
            # Query `sis_person_identity` inside the local Postgres container to detect prior seeding.
            cnt_res = subprocess.run(
                [
                    "docker",
                    "exec",
                    # Pass PGPASSWORD strictly in the container exec environment.
                    "-e",
                    f"PGPASSWORD={pg_pw}",
                    pg_ctr,
                    "psql",
                    # Authenticate with configured Postgres admin user and target database.
                    "-U",
                    pg_user,
                    "-d",
                    pg_db,
                    # Return bare integer row count without table formatting headers.
                    "-tAc",
                    "SELECT COUNT(*) FROM sis_person_identity;",
                ],
                # Capture stdout quietly and allow non-zero exit when tables are not created yet.
                capture_output=True,
                text=True,
                check=False,
            )
            # Parse row count on clean exit; default to zero when schema has not been initialized.
            p_count = int(cnt_res.stdout.strip() or "0") if cnt_res.returncode == 0 else 0
        # Probe local DuckDB lakehouse readiness independently of Postgres seeding state.
        lakehouse_db = repo_root / "data" / "university_lakehouse.duckdb"
        lh_complete = False
        # Run container-side lakehouse schema check when DuckDB file already exists on disk.
        if lakehouse_db.exists():
            chk = _run_bootstrap(repo_root, env, ["check-lakehouse"], check=False, dev_mount=dev_mount)
            lh_complete = chk.returncode == 0
        return p_count, lh_complete

    # Run MinIO provisioning and state inspection inside animated UI step when available.
    if ui is not None:
        with ui.step("Provisioning MinIO buckets & checking SIS state", done_label="MinIO & SIS state verified"):
            person_count, lakehouse_complete = _provision_minio_and_check_state()
    # Execute seeding/snapshot step directly when StepProgress UI is disabled.
    else:
        person_count, lakehouse_complete = _provision_minio_and_check_state()

    # Trigger fresh synthetic seed + dbt build whenever Postgres or lakehouse tables are incomplete.
    bi_db = repo_root / "data" / "bi" / "university_lakehouse_bi.duckdb"
    analyst_db = repo_root / "data" / "analyst" / "university_lakehouse_analyst.duckdb"
    fresh_seed = (not skip_synthetic and person_count == 0) or (not skip_synthetic and not lakehouse_complete)

    def _run_seed_or_snapshot() -> None:
        """Seed synthetic SIS + RLS/RBAC + dlt + dbt + BI DuckDB, or rebuild BI snapshot only."""
        # Execute full synthetic SIS load, RLS/RBAC DDL, dlt ingestion, and dbt build on first run.
        if fresh_seed:
            # Rebuild missing L1/L2 BI snapshot without re-running full synthetic seeding.
            if ui is None:
                print(
                    f"==> [3/5] Seeding synthetic SIS (--scale {scale}), applying RLS/RBAC, and running dlt + dbt build (DuckDB limit={duckdb_mem_limit})..."
                )
            # Load synthetic SIS records and apply Postgres RLS + analyst RBAC policies when empty.
            if person_count == 0:
                if ui is not None:
                    ui.update(f"Loading synthetic SIS (--scale {scale})")
                # Run deterministic synthetic SIS seeder inside ephemeral bootstrap container.
                _run_bootstrap(
                    repo_root,
                    env,
                    # Pass requested cohort scale (`ci` or `full`) and deterministic RNG seed.
                    ["seed-sis", "--scale", scale, "--seed", "42"],
                    dev_mount=dev_mount,
                    ui=ui,
                )
                # Apply PostgreSQL Row-Level Security policies onto seeded SIS tables.
                _docker_exec(
                    pg_ctr,
                    ["psql", "-v", "ON_ERROR_STOP=1", "-U", pg_user, "-d", pg_db],
                    # Stream `rls_policies.sql` directly into Postgres container `psql`.
                    stdin_path=repo_root / "01-oltp-olap-and-dba/sql/rls_policies.sql",
                    env_vars=pg_env,
                    ui=ui,
                )
                # Seed synthetic non-privileged RLS test roles exclusively outside production/standup.
                dev_users_sql = repo_root / "01-oltp-olap-and-dba/sql/rls_dev_test_users.sql"
                # Guard test-user SQL execution against both production env and standup profile.
                if (
                    dev_users_sql.is_file()
                    and env.get("EDUOSS_ENV", "demo").strip().lower() != "production"
                    # Also block synthetic test roles whenever the hardened standup profile is active.
                    and env.get("EDUOSS_SECURITY_PROFILE", "demo").strip().lower() != "standup"
                ):
                    # Apply PgBouncer NOBYPASSRLS analyst/dean roles for local RLS verification.
                    _docker_exec(
                        pg_ctr,
                        ["psql", "-v", "ON_ERROR_STOP=1", "-U", pg_user, "-d", pg_db],
                        # Stream `rls_dev_test_users.sql` into Postgres with PGPASSWORD in env.
                        stdin_path=dev_users_sql,
                        env_vars=pg_env,
                        ui=ui,
                    )
                # Apply least-privilege analyst RBAC roles onto the SIS OLTP database.
                _docker_exec(
                    pg_ctr,
                    ["psql", "-v", "ON_ERROR_STOP=1", "-U", pg_user, "-d", pg_db],
                    # Stream `analyst_rbac_roles.sql` directly into Postgres container `psql`.
                    stdin_path=repo_root / "01-oltp-olap-and-dba/sql/analyst_rbac_roles.sql",
                    env_vars=pg_env,
                    ui=ui,
                )
            # Clear stale dlt staging files and execute Bronze SIS + external source pipelines.
            if ui is not None:
                ui.update("Running dlt Bronze ingestion")
            # Remove prior staging directories so interrupted normalize batches never block retries.
            _clean_dlt_staging_dirs(repo_root)
            _docker_exec(app_ctr, ["python", "02-elt-and-orchestration/ingestion/dlt_sis_bronze.py"], env_vars=elt_env, ui=ui)
            _docker_exec(app_ctr, ["python", "02-elt-and-orchestration/ingestion/dlt_external_sources.py"], env_vars=elt_env, ui=ui)
            # Materialize isolated L1/L2 BI DuckDB snapshot for Superset and EduAI.
            if ui is not None:
                ui.update("Running dbt build across Silver/Gold/Semantic layers")
            # Invoke `dbt deps` only when packages are absent, then build Silver/Gold/Semantic models.
            _docker_exec(
                app_ctr,
                ["bash", "-lc", "cd /app/02-elt-and-orchestration/university_analytics && (test -d dbt_packages/dbt_utils || dbt deps) && dbt build"],
                # Forward DuckDB memory limit and dbt thread count into container.
                env_vars=elt_env,
                ui=ui,
            )
            # Update progress banner before materializing both BI and Analyst DuckDB snapshots.
            if ui is not None:
                ui.update("Building L1/L2 BI & Analyst DuckDB snapshots + exporting Gold Parquet to MinIO")
            # Build read-only L1/L2 BI and Analyst DuckDB snapshots via ephemeral bootstrap.
            _run_bootstrap(repo_root, env, ["build-snapshots"], env_vars=elt_env, dev_mount=dev_mount, ui=ui)
            # Export curated Gold marts to MinIO Parquet via the Dagster ELT worker.
            _docker_exec(
                app_ctr,
                [
                    "python",
                    "-c",
                    # Execute Dagster Gold-to-MinIO Parquet export asset inline via asset context.
                    "import sys; sys.path.insert(0, '/app/02-elt-and-orchestration'); "
                    "from dagster import build_asset_context; "
                    "from orchestration.definitions import gold_marts_to_minio_parquet; "
                    "gold_marts_to_minio_parquet(build_asset_context())",
                ],
                # Pass internal MinIO endpoint and scoped Gold writer credentials non-fatally.
                env_vars={
                    **elt_env,
                    "MINIO_ENDPOINT": "http://minio:9000",
                    # Supply scoped Gold writer IAM keypair rather than MinIO root credentials.
                    "MINIO_GOLD_WRITER_ACCESS_KEY": env.get("MINIO_GOLD_WRITER_ACCESS_KEY", ""),
                    "MINIO_GOLD_WRITER_SECRET_KEY": env.get("MINIO_GOLD_WRITER_SECRET_KEY", ""),
                },
                # Keep Parquet export non-fatal so transient MinIO startup delays do not abort seeding.
                check=False,
                ui=ui,
            )
        # Rebuild missing BI/Analyst snapshots when the master lakehouse already exists.
        elif lakehouse_complete and (not bi_db.exists() or not analyst_db.exists()):
            if ui is None:
                print("==> [3/5] Building L1/L2 BI & Analyst DuckDB snapshots...")
            # Regenerate read-only BI & Analyst DuckDB snapshots via ephemeral bootstrap.
            _run_bootstrap(repo_root, env, ["build-snapshots"], env_vars=elt_env, dev_mount=dev_mount, ui=ui)
        elif ui is None:
            print("==> [3/5] Existing SIS/lakehouse state (or campus/production mode); skipping synthetic seed.")

    # Wrap seeding/snapshot execution in dynamic step label under `StepProgress`.
    if ui is not None:
        # Select active progress label based on fresh seed, snapshot rebuild, or campus skip.
        seed_label = (
            f"Seeding synthetic SIS (--scale {scale}), dlt & dbt build"
            if fresh_seed
            # Choose snapshot-only vs. campus/already-seeded message when fresh_seed is False.
            else (
                "Building BI DuckDB snapshot"
                # Distinguish campus/production skip from an already-seeded synthetic demo box.
                if (lakehouse_complete and not bi_db.exists())
                else ("Skipping synthetic SIS (campus/production mode)" if skip_synthetic else "Checking existing synthetic SIS & BI DuckDB")
            )
        )
        # Format done summary matching whether seeding, snapshot build, or skip occurred.
        seed_done = (
            f"Lakehouse seeded & dbt built (--scale {scale})"
            if fresh_seed
            # Choose completed snapshot vs. preserved boundary label when fresh_seed is False.
            else (
                "BI DuckDB snapshot ready"
                # Preserve clean campus/production messaging when synthetic seeding is disabled.
                if (lakehouse_complete and not bi_db.exists())
                else ("Campus/production data boundary preserved" if skip_synthetic else "Existing SIS & BI DuckDB verified")
            )
        )
        # Run seeding/snapshot closure inside StepProgress spinner context.
        with ui.step(seed_label, done_label=seed_done):
            _run_seed_or_snapshot()
    else:
        _run_seed_or_snapshot()
    # Signal callers whether a full initial lakehouse seed occurred on this boot.
    return fresh_seed


def _bootstrap_superset(
    repo_root: Path,
    env: dict[str, str],
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    """Wait for Superset healthcheck and idempotently seed roles, RLS rules, and dashboards.

    Args:
        repo_root: Repository root directory.
        env: Merged Compose environment mapping.
        ui: Optional ``StepProgress`` UI controller.
        dev_mount: Overlay ``deploy/docker-compose.dev.yml`` when ``True``.
    """
    sup_ctr = _container_name("superset")
    # Wait up to 180s for Superset container healthcheck before probing login API.
    _wait_for_container_healthy(sup_ctr, timeout_s=180)
    # Scope admin credentials strictly to the ephemeral bootstrap readiness/seeding runs.
    sup_env = {
        "SUPERSET_USER": env.get("SUPERSET_USER", "admin"),
        "SUPERSET_PASSWORD": env.get("SUPERSET_PASSWORD", "admin"),
    }
    # Probe certified dashboard slug first so campus dashboard edits are preserved on restart.
    sup_chk = _run_bootstrap(repo_root, env, ["check-superset"], env_vars=sup_env, check=False, dev_mount=dev_mount)
    if sup_chk.returncode != 0:
        if ui is not None:
            ui.update("Bootstrapping Superset dashboards & RLS")
        # Upgrade Superset metadata DB schema before creating admin user.
        _docker_exec(sup_ctr, ["superset", "db", "upgrade"], ui=ui)
        # Create admin user idempotently (tolerates existing user exit code).
        _docker_exec(
            sup_ctr,
            [
                # Invoke Superset FAB CLI subcommand to create admin user idempotently.
                "superset",
                "fab",
                "create-admin",
                # Pass admin username, display names, local email, and configured password.
                "--username",
                env.get("SUPERSET_USER", "admin"),
                "--firstname",
                "Admin",
                # Supply static last name and local email before passing admin password.
                "--lastname",
                "User",
                "--email",
                "admin@eduoss.local",
                # Forward configured Superset admin password.
                "--password",
                env.get("SUPERSET_PASSWORD", "admin"),
            ],
            check=False,
            ui=ui,
        )
        # Initialize FAB roles/permissions and provision certified charts + RLS policies.
        _docker_exec(sup_ctr, ["superset", "init"], ui=ui)
        _run_bootstrap(repo_root, env, ["seed-superset"], env_vars=sup_env, dev_mount=dev_mount, ui=ui)


def _bootstrap_openmetadata(
    repo_root: Path,
    env: dict[str, str],
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    """Wait for OpenMetadata server healthcheck and load glossary, tags, lineage, and DQ results.

    Args:
        repo_root: Repository root directory.
        env: Merged Compose environment mapping.
        ui: Optional ``StepProgress`` UI controller.
        dev_mount: Overlay ``deploy/docker-compose.dev.yml`` when ``True``.
    """
    # Wait up to 240s for OpenMetadata + OpenSearch readiness before probing table counts.
    app_ctr = _container_name("dagster-webserver")
    om_ctr = _container_name("openmetadata-server")
    _wait_for_container_healthy(om_ctr, timeout_s=240)
    # Run ephemeral bootstrap readiness check and seed only when catalog is unpopulated.
    om_chk = _run_bootstrap(repo_root, env, ["check-openmetadata"], check=False, dev_mount=dev_mount)
    if om_chk.returncode != 0:
        if ui is not None:
            ui.update("Loading OpenMetadata governance & lineage")
        # Generate `run_results.json` via `dbt test` if absent so OpenMetadata ingests test results.
        _docker_exec(
            app_ctr,
            [
                "bash",
                "-lc",
                # Generate `run_results.json` if missing so OpenMetadata captures dbt test status.
                "cd /app/02-elt-and-orchestration/university_analytics && test -f target/run_results.json || ((test -d dbt_packages/dbt_utils || dbt deps) && dbt test)",
            ],
            # Pass DuckDB memory ceiling to `dbt test` inside Dagster container.
            env_vars={"EDUOSS_DUCKDB_MEM_LIMIT": env.get("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB")},
            check=False,
            ui=ui,
        )
        _run_bootstrap(repo_root, env, ["seed-openmetadata"], dev_mount=dev_mount, ui=ui)


def _ensure_frappe_nltk_corpora(frappe_ctr: str) -> None:
    """Populate lightweight NLTK corpora into shared ``frappe_sites`` volume (best-effort when online).

    Args:
        frappe_ctr: Running Frappe backend container name sharing the ``frappe_sites`` volume.
    """
    # Skip download immediately when NLTK corpora are already cached in frappe_sites/nltk_data.
    chk = subprocess.run(
        ["docker", "exec", frappe_ctr, "test", "-d", "/home/frappe/frappe-bench/sites/nltk_data/corpora/brown"],
        # Suppress probe output so quiet setup logs stay clean.
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    # Exit early when corpora are already present on the shared volume.
    if chk.returncode == 0:
        return
    # Download the 3 minimal TextBlob NLTK corpora in-memory and extract into frappe_sites/nltk_data.
    try:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as out_zip:
            # Fetch tagger, tokenizer, and Brown corpus zips for RediSearch noun fallback.
            for subdir, url in (
                ("taggers", "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/taggers/averaged_perceptron_tagger_eng.zip"),
                ("tokenizers", "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/tokenizers/punkt_tab.zip"),
                # Include Brown corpus required by TextBlob noun_phrases extraction.
                ("corpora", "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/corpora/brown.zip"),
            ):
                # Stream each upstream corpus archive into a single combined zip bundle.
                with urllib.request.urlopen(url, timeout=15) as resp:
                    raw = resp.read()
                # Prefix archive members under NLTK's expected taggers/tokenizers/corpora layout.
                with zipfile.ZipFile(io.BytesIO(raw)) as src:
                    for info in src.infolist():
                        out_zip.writestr(f"{subdir}/{info.filename}", src.read(info.filename))
        # Pipe the combined zip archive into the Frappe container to unpack under nltk_data.
        subprocess.run(
            [
                "docker",
                "exec",
                # Stream combined zip payload over stdin into the running Frappe backend container.
                "-i",
                frappe_ctr,
                # Extract streamed zip directly into the shared frappe_sites volume.
                "python3",
                "-c",
                "import io, sys, zipfile; zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())).extractall('/home/frappe/frappe-bench/sites/nltk_data')",
            ],
            input=buf.getvalue(),
            # Keep offline/airgapped deployments non-fatal by swallowing extraction errors.
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    # Ignore network/zip failures gracefully for airgapped environments.
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError):
        pass


def _bootstrap_frappe(
    repo_root: Path,
    env: dict[str, str],
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    """Wait for Frappe site init, seed Helpdesk blueprints, configure OIDC/email, and warm workers.

    Args:
        repo_root: Repository root directory.
        env: Merged Compose environment mapping.
        ui: Optional ``StepProgress`` UI controller.
        dev_mount: Overlay ``deploy/docker-compose.dev.yml`` when ``True``.
    """
    # Resolve Frappe init, web frontend, and backend container names for readiness checks.
    frappe_init_ctr = _container_name("frappe-create-site")
    frappe_web_ctr = _container_name("frappe-frontend")
    frappe_backend_ctr = _container_name("frappe-backend")
    # Wait for `bench new-site` completion and nginx frontend health before seeding.
    _wait_for_exited_zero(frappe_init_ctr, timeout_s=420)
    _wait_for_container_healthy(frappe_web_ctr, timeout_s=180)
    _ensure_frappe_nltk_corpora(frappe_backend_ctr)
    # Scope Administrator credentials strictly to ephemeral bootstrap invocations.
    fr_env = {
        "FRAPPE_USER": env.get("FRAPPE_USER", "Administrator"),
        "FRAPPE_PASSWORD": env.get("FRAPPE_PASSWORD", "admin"),
    }
    # Check blueprint readiness first so local Helpdesk edits survive restarts.
    fr_chk = _run_bootstrap(repo_root, env, ["check-frappe"], env_vars=fr_env, check=False, dev_mount=dev_mount)
    if fr_chk.returncode != 0:
        if ui is not None:
            ui.update("Seeding Frappe Helpdesk & Kanban board")
        # Seed teams, SLAs, intake fields, Kanban v2, KB, and Hub via ephemeral bootstrap.
        _run_bootstrap(repo_root, env, ["seed-frappe"], env_vars=fr_env, dev_mount=dev_mount, ui=ui)
    # Upsert EduOSS OIDC Social Login Key inside Frappe via ephemeral bootstrap.
    _run_bootstrap(
        repo_root,
        env,
        # Execute `configure-frappe-oidc` non-fatally so local dev runs without external IdP.
        ["configure-frappe-oidc"],
        check=False,
        # Pass deployment mode and OIDC issuer/client credentials for Social Login Key setup.
        env_vars={
            **fr_env,
            "EDUOSS_ENV": env.get("EDUOSS_ENV", "demo"),
            "OIDC_ISSUER_URL": env.get("OIDC_ISSUER_URL", "https://localhost/dex"),
            # Forward OIDC client ID and secret for Frappe Social Login Key registration.
            "OIDC_CLIENT_ID": env.get("OIDC_CLIENT_ID", "eduoss-portal"),
            "OIDC_CLIENT_SECRET": env.get("OIDC_CLIENT_SECRET", "change_me_oidc_client_secret"),
        },
        dev_mount=dev_mount,
        ui=ui,
    )
    # Configure Frappe Email-to-Ticket relay when `mail-demo` or `campus_relay` mode is active.
    if "mail-demo" in env.get("COMPOSE_PROFILES", "").split(",") or env.get("EDUOSS_EMAIL_MODE") in {"mailpit_demo", "campus_relay"}:
        _run_bootstrap(
            repo_root,
            env,
            # Execute `configure-frappe-email` to bind Mailpit or campus SMTP/IMAP relay.
            ["configure-frappe-email"],
            check=False,
            # Pass email intake mode and helpdesk inbox address into Frappe email config script.
            env_vars={
                **fr_env,
                "EDUOSS_EMAIL_MODE": env.get("EDUOSS_EMAIL_MODE", "mailpit_demo"),
                "EMAIL_INTAKE_ADDRESS": env.get("EMAIL_INTAKE_ADDRESS", "ir-helpdesk@eduoss.local"),
            },
            # Forward dev override and progress UI controller into email configuration run.
            dev_mount=dev_mount,
            ui=ui,
        )
    # Pre-warm both Gunicorn workers' RediSearch/TextBlob & Default template caches.
    _run_bootstrap(repo_root, env, ["warm-frappe"], check=False, env_vars=fr_env, dev_mount=dev_mount, ui=ui)


def _bootstrap_tabularis(
    repo_root: Path,
    env: dict[str, str],
    fresh_seed: bool,
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    """Sync DuckDB snapshots into Tabularis Admin/Analyst containers and provision RPC connections.

    Args:
        repo_root: Repository root directory.
        env: Merged Compose environment mapping.
        fresh_seed: Recreate Tabularis containers when lakehouse was freshly seeded.
        ui: Optional ``StepProgress`` UI controller.
        dev_mount: Overlay ``deploy/docker-compose.dev.yml`` when ``True``.
    """
    tab_ctr = _container_name("tabularis")
    tab_analyst_ctr = _container_name("tabularis-analyst")
    # Force-recreate Tabularis Admin and Analyst instances only after fresh seeding.
    if fresh_seed:
        if ui is not None:
            ui.update("Syncing Tabularis DuckDB & connections")
        # Force-recreate both Tabularis containers without restarting upstream DB dependencies.
        subprocess.run(
            [*_compose_cmd(repo_root), "up", "-d", "--no-deps", "--force-recreate", "tabularis", "tabularis-analyst"],
            cwd=repo_root,
            env=env,
            # Suppress Compose output noise while recreating Tabularis services.
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    # Wait for both Tabularis instances, sync DuckDB snapshots, and upsert DB connections.
    _wait_for_container_healthy(tab_ctr, timeout_s=180)
    _docker_exec(tab_ctr, ["/usr/local/bin/eduoss-sync-duckdb.sh"], check=False, ui=ui)
    _wait_for_container_healthy(tab_analyst_ctr, timeout_s=180)
    # Sync BI DuckDB into analyst-scoped Tabularis container and provision both RPC profiles.
    _docker_exec(tab_analyst_ctr, ["/usr/local/bin/eduoss-sync-duckdb.sh"], check=False, ui=ui)
    _provision_tabularis_connections(repo_root, env, ui=ui, dev_mount=dev_mount)


def _bootstrap_consoles(
    repo_root: Path,
    env: dict[str, str],
    fresh_seed: bool,
    ui: StepProgress | None = None,
    *,
    dev_mount: bool = False,
) -> None:
    """Bootstrap Superset, OpenMetadata, Frappe, and Tabularis in parallel, then verify Cookbook.

    Args:
        repo_root: Repository root directory.
        env: Merged Compose environment mapping.
        fresh_seed: Recreate Tabularis containers when lakehouse was freshly seeded.
        ui: Optional ``StepProgress`` UI controller.
    """
    # Announce parallel console bootstrap across all four web backends.
    if ui is None:
        print("==> [4/5] Bootstrapping Superset, OpenMetadata, Frappe Helpdesk & Tabularis in parallel...")
    else:
        ui.update("Bootstrapping Superset, OpenMetadata, Frappe & Tabularis in parallel")

    # Run Superset, OpenMetadata, Frappe, and Tabularis bootstraps concurrently via 4-worker pool.
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            # Submit all four console bootstrapper threads with shared dev-mount posture.
            pool.submit(_bootstrap_superset, repo_root, env, ui, dev_mount=dev_mount),
            pool.submit(_bootstrap_openmetadata, repo_root, env, ui, dev_mount=dev_mount),
            pool.submit(_bootstrap_frappe, repo_root, env, ui, dev_mount=dev_mount),
            pool.submit(_bootstrap_tabularis, repo_root, env, fresh_seed, ui, dev_mount=dev_mount),
        ]
        # Propagate any exception raised inside worker threads immediately.
        for fut in futures:
            fut.result()

    # Rebuild/verify static Zensical Cookbook documentation bundle inside `eduai` container.
    if ui is not None:
        ui.update("Verifying EduOSS Cookbook static site")
    # Run `build_cookbook.py` inside `eduai` container so static SOP site matches repo markdown.
    _docker_exec(
        _container_name("eduai"),
        ["python", "/app/05-service-delivery-and-pm/ticketing/build_cookbook.py"],
        # Allow cookbook verification to run best-effort without failing portal startup.
        check=False,
        ui=ui,
    )

    # Inspect optional MLflow container health before attempting initial model registry seeding.
    mlflow_ctr = _container_name("mlflow")
    mlflow_status = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Health.Status}}", mlflow_ctr],
        # Capture status non-fatally because the ML profile is optional on low-RAM hosts.
        capture_output=True,
        text=True,
        check=False,
    )
    # Idempotently seed gateway_dfw_risk_xgboost whenever MLflow is healthy and unpopulated.
    if mlflow_status.returncode == 0 and mlflow_status.stdout.strip() == "healthy":
        ml_chk = _run_bootstrap(repo_root, env, ["check-mlflow"], check=False, dev_mount=dev_mount)
        if ml_chk.returncode != 0:
            # Update StepProgress status before running baseline XGBoost MLflow registration.
            if ui is not None:
                ui.update("Seeding initial MLflow Model Registry run (gateway_dfw_risk_xgboost)")
            # Execute XGBoost training + MLflow registration inside the Dagster ELT worker.
            _docker_exec(
                _container_name("dagster-webserver"),
                ["python", "/app/04-bi-and-analytics/ml/gateway_dfw_xgboost.py", "--no-write-to-duckdb"],
                # Pass read-only BI snapshot path, internal MLflow URI, and scoped ML MinIO keys.
                env_vars={
                    "DUCKDB_PATH": "/app/data/bi/university_lakehouse_bi.duckdb",
                    "MLFLOW_TRACKING_URI": "http://mlflow:5000/mlflow",
                    # Route S3 artifact uploads to internal MinIO using scoped ML pipeline IAM keys.
                    "MLFLOW_S3_ENDPOINT_URL": "http://minio:9000",
                    "MINIO_ENDPOINT": "http://minio:9000",
                    "MINIO_ML_PIPELINE_ACCESS_KEY": env.get("MINIO_ML_PIPELINE_ACCESS_KEY", ""),
                    "MINIO_ML_PIPELINE_SECRET_KEY": env.get("MINIO_ML_PIPELINE_SECRET_KEY", ""),
                },
                # Keep MLflow baseline seeding best-effort so core consoles remain unblocked.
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
    """Provision full Tabularis (Admin) and isolated IR-only Tabularis (Analyst).

    Args:
        repo_root: Repository root directory.
        env: Merged Compose environment mapping.
        ui: Optional ``StepProgress`` UI controller.
        dev_mount: Overlay ``deploy/docker-compose.dev.yml`` when ``True``.
    """
    # Sync declarative Tabularis connection specs via ephemeral bootstrap container.
    _run_bootstrap(
        repo_root,
        env,
        ["provision-tabularis"],
        # Inject SIS Postgres credentials and Tabularis reverse-proxy auth headers.
        env_vars={
            "SIS_POSTGRES_DB": env.get("SIS_POSTGRES_DB", "sis_oltp"),
            # Forward Postgres admin credentials and Tabularis proxy origin/secret.
            "SIS_POSTGRES_USER": env.get("SIS_POSTGRES_USER", "sis_admin"),
            "SIS_POSTGRES_PASSWORD": env.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
            # Supply public origin URL and reverse-proxy secret for Tabularis RPC auth.
            "TABULARIS_PUBLIC_URL": env.get("TABULARIS_PUBLIC_URL", "https://localhost"),
            "TABULARIS_WEB_PROXY_SECRET": env.get("TABULARIS_WEB_PROXY_SECRET", "change_me_tabularis_proxy_secret_32chars"),
        },
        # Fail fast if Tabularis provisioning fails so DBA connections are guaranteed ready.
        check=True,
        dev_mount=dev_mount,
        ui=ui,
    )


def _open_browser(url: str) -> None:
    """Best-effort OS-native default browser launch for the Landing Portal URL.

    Args:
        url: Landing Portal HTTPS URL to open.
    """
    # Dispatch to Windows `os.startfile`, macOS `open`, or Linux `wslview`/`xdg-open`.
    system = platform.system()
    if system == "Windows":
        # Invoke Windows ShellExecute wrapper when available.
        startfile = getattr(os, "startfile", None)
        if startfile is not None:
            startfile(url)
    elif system == "Darwin" and shutil.which("open"):
        # Launch macOS default browser asynchronously without blocking terminal return.
        subprocess.Popen(["open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif system == "Linux":
        # Prefer `wslview` on WSL2 hosts before falling back to `xdg-open`.
        opener = shutil.which("wslview") or shutil.which("xdg-open")
        if opener:
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _local_image_exists(image_ref: str) -> bool:
    """Return ``True`` when ``image_ref`` is already cached in the local Docker image store.

    Args:
        image_ref: Full Docker image reference string.

    Returns:
        ``True`` if ``docker image inspect`` exits zero, else ``False``.
    """
    # Run `docker image inspect` quietly and interpret zero exit code as local cache hit.
    res = subprocess.run(
        ["docker", "image", "inspect", image_ref],
        # Suppress stdout/stderr when probing local Docker image cache.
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
    """Pull prebuilt GHCR & upstream images first; build unique custom images sequentially without tag races.

    Args:
        repo_root: Repository root directory.
        env: Merged Compose environment mapping.
        profiles: Active Compose profile tuple.
        build: Force local Docker build of all services with ``build:`` blocks when ``True``.
        ui: Optional ``StepProgress`` UI controller.

    Returns:
        ``None``.

    Raises:
        RuntimeError: If ``EDUOSS_PULL_POLICY=always`` fails to pull required images.
    """
    # Render resolved Compose YAML as JSON to inspect service `image` and `build` specs.
    cfg_cmd = [*_compose_cmd(repo_root, profiles=profiles), "config", "--format", "json"]
    cfg_res = subprocess.run(cfg_cmd, cwd=repo_root, env=env, capture_output=True, text=True, check=False)
    services_map: dict[str, dict[str, object]] = {}
    if cfg_res.returncode == 0 and cfg_res.stdout.strip():
        # Parse rendered Compose service map; fall back to empty map on parse errors.
        try:
            loaded = json.loads(cfg_res.stdout)
            # Extract `services` dictionary from rendered Compose config JSON.
            raw_services = loaded.get("services") if isinstance(loaded, dict) else None
            # Assign resolved Compose service map when JSON shape matches.
            if isinstance(raw_services, dict):
                services_map = raw_services
        except json.JSONDecodeError:
            services_map = {}

    def _run_cmd(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        """Execute Compose build/pull command via ``StepProgress`` when active, else directly.

        Args:
            cmd: Docker Compose command argument list.
            check: Raise ``CalledProcessError`` on non-zero exit when ``True``.

        Returns:
            CompletedProcess result from ``StepProgress.run`` or ``subprocess.run``.
        """
        if ui is not None:
            return ui.run(cmd, cwd=repo_root, env=env, check=check)
        return subprocess.run(cmd, cwd=repo_root, env=env, check=check, text=True)

    # When `--build` is explicitly requested, build each unique custom image tag once.
    if build:
        seen_imgs: set[str] = set()
        unique_build: list[str] = []
        # Collect first service owning each unique custom `build` image tag.
        for svc_name, svc_cfg in services_map.items():
            # Deduplicate services sharing a base image (e.g. dagster-webserver & daemon).
            if not isinstance(svc_cfg, dict) or not svc_cfg.get("build"):
                continue
            img = str(svc_cfg.get("image") or svc_name).strip()
            # Record first service owning each unique custom image tag.
            if img not in seen_imgs:
                seen_imgs.add(img)
                unique_build.append(svc_name)
        # Execute sequential `docker compose build` for deduplicated custom services.
        if unique_build:
            # Print CLI banner or update spinner label before running `compose build`.
            if ui is None:
                print("==> [0/5] Building unique local custom images: " + ", ".join(unique_build))
            else:
                ui.update("Building " + ", ".join(unique_build))
            # Execute sequential `compose build` for unique custom service images.
            _run_cmd([*_compose_cmd(repo_root, profiles=profiles), "build", *unique_build], check=True)
        return

    # Skip registry pulls entirely when `EDUOSS_PULL_POLICY=never`.
    pull_policy = (env.get("EDUOSS_PULL_POLICY") or "missing").strip().lower() or "missing"
    if pull_policy == "never":
        return

    # Collect services whose declared container images are absent from local Docker cache.
    missing_services: list[str] = []
    for svc_name, svc_cfg in services_map.items():
        # Skip malformed service entries and check local image cache for each declared tag.
        if not isinstance(svc_cfg, dict):
            continue
        # Queue unique custom build services whose image could not be pulled from GHCR.
        img = str(svc_cfg.get("image") or "").strip()
        # Queue service when its declared image tag is missing from local Docker cache.
        if img and not _local_image_exists(img):
            missing_services.append(svc_name)

    # Pull all images (`always`) or only missing service images (`missing`).
    if pull_policy == "always" or missing_services:
        # Update spinner detail or emit stdout header before running `compose pull`.
        if ui is None:
            print(f"==> [0/5] Pulling prebuilt GHCR & upstream container images (pull_policy={pull_policy})...")
        else:
            ui.update(f"Pulling images (policy={pull_policy})")
        # Fail with GHCR stale-token guidance if explicit `always` pull fails.
        if pull_policy == "always":
            pull_cmd = [*_compose_cmd(repo_root, profiles=profiles), "pull", "--policy", "always"]
            res = _run_cmd(pull_cmd, check=False)
            # Surface `docker logout ghcr.io` remediation when public GHCR pull fails.
            if res.returncode != 0:
                raise RuntimeError(
                    "Failed to pull latest GHCR/upstream images. "
                    "If GHCR returned unauthorized on a public image, run 'docker logout ghcr.io' and retry."
                )
        else:
            # Pull missing images best-effort so local build fallback can handle unpublished tags.
            pull_cmd = [*_compose_cmd(repo_root, profiles=profiles), "pull", "--ignore-pull-failures", *missing_services]
            _run_cmd(pull_cmd, check=False)

    # Build any custom-built service image still missing locally after registry pull fallback.
    seen_fallback_imgs: set[str] = set()
    fallback_build: list[str] = []
    for svc_name, svc_cfg in services_map.items():
        # Skip non-dict service definitions when scanning for missing custom images.
        if not isinstance(svc_cfg, dict):
            continue
        # Queue build-enabled service images absent from the local Docker cache.
        img = str(svc_cfg.get("image") or "").strip()
        if svc_cfg.get("build") and img and not _local_image_exists(img) and img not in seen_fallback_imgs:
            seen_fallback_imgs.add(img)
            fallback_build.append(svc_name)
    # Build missing fallback custom images sequentially.
    if fallback_build:
        # Notify operator before falling back to local Dockerfile builds.
        if ui is None:
            print(
                "   ⚠️  Prebuilt image(s) unavailable from registry; building locally for: "
                + ", ".join(fallback_build)
            )
        else:
            # Record fallback local-build note in StepProgress UI log.
            ui.note("Prebuilt image(s) unavailable from registry; building locally for: " + ", ".join(fallback_build))
        # Execute sequential local Docker build for unpulled custom images.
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
    """Load ``.env`` + provision manifest + hardware-aware profiles without side effects.

    Args:
        repo_root: Repository root directory.
        scale: Requested synthetic seed scale (``"ci"`` or ``"full"``).
        dry_run: Skip Docker VM memory detection when ``True``.
        config_path: Optional path to ``eduoss.provision.json``.
        extra_profiles: Additional Compose profile names requested via CLI.
        duckdb_memory_limit: Optional DuckDB memory limit override.
        ollama_model: Optional Ollama model tag override.
        pull_policy: Optional image pull policy override.

    Returns:
        Tuple ``(env_dict, active_profiles, effective_scale, resolved_cfg_path, mem_gib)``.
    """
    # Load `.env`, probe Docker VM RAM unless dry-run, and discover optional `PROVISION_CONFIG`.
    file_env = _load_env_file(repo_root)
    mem_gib = None if dry_run else _get_docker_mem_gib()
    resolved_cfg_path = config_path
    # Check `.env` and `os.environ` for `PROVISION_CONFIG` when `--config` wasn't passed.
    if resolved_cfg_path is None:
        raw_cfg_env = (file_env.get("PROVISION_CONFIG") or os.environ.get("PROVISION_CONFIG", "")).strip()
        if raw_cfg_env:
            resolved_cfg_path = Path(raw_cfg_env)

    # Load and validate `eduoss.provision.json` overrides when a manifest path is resolved.
    provision_env: dict[str, str] = {}
    provision_profiles: tuple[str, ...] = ()
    effective_scale = scale
    prov_mode = "demo"
    # Extract derived env vars, profiles, and seed scale from validated manifest.
    if resolved_cfg_path is not None:
        prov_cfg = load_provision_config(resolved_cfg_path)
        prov_mode = prov_cfg.mode
        # Convert validated manifest into Compose environment overrides and profile list.
        provision_env = provision_to_env_overrides(prov_cfg, detected_mem_gib=mem_gib)
        provision_profiles = tuple(p for p in provision_env.get("COMPOSE_PROFILES", "").split(",") if p)
        if scale == "full":
            effective_scale = prov_cfg.runtime.seed_scale

    # Combine base demo profiles, manifest profiles, and CLI extra profiles without duplicates.
    base_profiles = DEMO_PROFILES if (resolved_cfg_path is None or prov_mode == "demo") else ()
    raw_profiles = [*base_profiles, *provision_profiles, *extra_profiles]
    if resolved_cfg_path is None:
        # Restrict auto-resolution inputs to typed ProfileName literals defined by provision_schema.
        known_set = frozenset({"ods", "demo-auth", "idp-mfa", "admin", "ide", "ml", "gpu", "decider", "mail-demo"})
        known_profiles: list[ProfileName] = []
        # Filter recognized `ProfileName` values before passing to `resolve_profiles`.
        for p in raw_profiles:
            if p in known_set:
                known_profiles.append(cast("ProfileName", p))
        # Expand auto-enabled profiles based on detected Docker VM RAM.
        resolved_profiles = resolve_profiles(known_profiles, detected_mem_gib=mem_gib)
        merged_profiles = tuple(dict.fromkeys([*resolved_profiles, *raw_profiles]))
    else:
        # Preserve exact manifest + CLI profile order when `--config` was supplied.
        merged_profiles = tuple(dict.fromkeys(raw_profiles))
    # Normalize RFC 3986 hostnames and expand generic `HOST=lan` / `HOST=auto` shorthands.
    host_clean = (host or "").strip().lower()
    if host_clean in {"lan", "auto"}:
        host_clean = resolve_lan_hostname()
    # Apply normalized hostname across Caddy site address and public OIDC origin overrides.
    if host_clean:
        provision_env = {
            **provision_env,
            # Bind Caddy site address, OIDC redirect origin, and public base URL to `host_clean`.
            "EDUOSS_DOMAIN": host_clean,
            "EDUOSS_SITE_ADDRESS": host_clean,
            "EDUOSS_BASE_URL": f"https://{host_clean}",
        }
    # Merge `.env`, host env, and provision overrides into final Compose environment.
    env = build_demo_env(file_env, extra_profiles=merged_profiles, config_overrides=provision_env)
    if ollama_model:
        env["OLLAMA_MODEL"] = ollama_model.strip()
    # Apply explicit CLI pull policy override when supplied.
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
    """Return NVIDIA GPU Compose overlay path only when ``gpu`` profile and runtime are active.

    Args:
        repo_root: Repository root directory.
        active_profiles: Enabled Compose profile tuple.
        dry_run: Skip live NVIDIA daemon inspection when ``True``.

    Returns:
        Single-element tuple with GPU overlay path when supported, else empty tuple.
    """
    # Skip NVIDIA runtime detection if `gpu` profile wasn't requested or in dry-run mode.
    if "gpu" not in active_profiles or dry_run:
        return ()
    overlay_rel = "deploy/docker-compose.gpu-nvidia.yml"
    # Return empty tuple if GPU Compose overlay file is not present in `deploy/`.
    if not (repo_root / overlay_rel).is_file():
        return ()
    # Attach GPU Compose overlay only when Docker daemon exposes `nvidia` runtime.
    _, has_nvidia_runtime = detect_nvidia_gpu_and_runtime()
    return (overlay_rel,) if has_nvidia_runtime else ()


def _is_demo_loopback_tls(env: dict[str, str]) -> bool:
    """Return ``True`` only when running demo mode with internal TLS on ``localhost``/``127.0.0.1``.

    Args:
        env: Active merged environment dictionary.

    Returns:
        ``True`` if persistent loopback demo CA overlay applies, else ``False``.
    """
    # Enable persistent loopback Root CA only in demo/internal-TLS localhost launches.
    return (
        (env.get("EDUOSS_ENV") or "demo").strip().lower() == "demo"
        and (env.get("EDUOSS_SECURITY_PROFILE") or "demo").strip().lower() == "demo"
        # Require internal TLS mode and loopback hostname (`localhost` or `127.0.0.1`).
        and (env.get("EDUOSS_TLS_MODE") or "internal").strip().lower() == "internal"
        and (env.get("EDUOSS_DOMAIN") or "localhost").strip().lower() in _DEMO_LOOPBACK_HOSTS
    )


def ensure_demo_local_ca(
    tls_dir: Path | None = None,
    *,
    rotate: bool = False,
) -> dict[str, Path]:
    """Ensure a persistent user-local ECDSA Root CA and Caddy PKI snippet exist.

    Generates an ECDSA P-256 Root CA outside the repository (default
    ``~/.eduoss/demo-tls/``) so ``make demo-reset`` preserves browser/keychain
    trust across volume wipes while still rotating Caddy leaf certs.

    Args:
        tls_dir: Optional directory override for ``root.crt``, ``root.key``, and
            ``demo-pki.caddy``.
        rotate: Force regeneration of the Root CA keypair and certificate.

    Returns:
        Dictionary mapping ``"dir"``, ``"cert"``, ``"key"``, and ``"caddy"`` to
        their resolved filesystem paths.
    """
    # Resolve target directory and restrict private CA directory to owner-only on POSIX.
    target = (tls_dir or DEFAULT_DEMO_TLS_DIR).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    # Make public Root CA cert world-readable (0644) for Caddy/host verification.
    if os.name != "nt":
        # Restrict private CA directory to owner-only on POSIX.
        os.chmod(target, 0o700)

    cert_path = target / "root.crt"
    key_path = target / "root.key"
    caddy_snip = target / "demo-pki.caddy"

    # Regenerate Root CA if missing, rotation requested, or legacy path_length == 0.
    needs_regen = rotate or not cert_path.is_file() or not key_path.is_file()
    if not needs_regen:
        # Inspect BasicConstraints extension on existing Root CA certificate.
        try:
            existing = x509.load_pem_x509_certificate(cert_path.read_bytes())
            bc = existing.extensions.get_extension_for_class(x509.BasicConstraints).value
            # INVARIANT: Caddy's `pki.ca.local` signs an intermediate CA under
            # this root; a root with path_length == 0 causes browsers/TLS to
            # reject the intermediate certificate chain. Regenerate if legacy 0.
            if bc.path_length == 0:
                needs_regen = True
        except (OSError, ValueError, x509.ExtensionNotFound):
            needs_regen = True

    # Generate new ECDSA P-256 Root CA keypair and self-signed cert when missing or rotated.
    if needs_regen:
        private_key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.now(UTC)
        # Build matching subject/issuer X.509 Name for EduOSS Demo Local Authority.
        subject = issuer = x509.Name(
            [
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "EduOSS Local Demo"),
                x509.NameAttribute(NameOID.COMMON_NAME, "EduOSS Demo Local Authority"),
            ]
        )
        ski = x509.SubjectKeyIdentifier.from_public_key(private_key.public_key())
        # Construct 10-year self-signed Root CA cert with `path_length=1` for Caddy intermediate.
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            # Bind public key and random X.509 serial number.
            .public_key(private_key.public_key())
            .serial_number(x509.random_serial_number())
            # Backdate not_valid_before by 5 min to tolerate container clock skew.
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=3650))
            # INVARIANT: path_length=1 permits Caddy's intermediate signing CA (depth 1).
            .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
            .add_extension(
                # Restrict KeyUsage strictly to CA certificate and CRL signing.
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    # Disable non-CA key usages; allow `key_cert_sign` and `crl_sign`.
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    # Enable CRL signing and leave encipher/decipher-only flags False.
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            # Attach SubjectKeyIdentifier and AuthorityKeyIdentifier extensions, then sign.
            .add_extension(ski, critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
                critical=False,
            )
            # Sign Root CA certificate with its own ECDSA P-256 private key.
            .sign(private_key, hashes.SHA256())
        )
        # Serialize private key (PKCS8 PEM) and Root CA certificate, enforcing 0600 on key.
        key_bytes = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            # Encode unencrypted PKCS8 PEM private key (directory is already 0700).
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        # Encode public Root CA certificate as PEM and write key/cert files to disk.
        cert_bytes = cert.public_bytes(serialization.Encoding.PEM)
        key_path.write_bytes(key_bytes)
        # Mark Caddy PKI snippet readable inside container before returning paths dict.
        if os.name != "nt":
            os.chmod(key_path, 0o600)
        # Write public Root CA PEM file with 0644 permissions on POSIX.
        cert_path.write_bytes(cert_bytes)
        if os.name != "nt":
            os.chmod(cert_path, 0o644)

    # Emit Caddy `pki.ca.local` configuration snippet pointing to persistent Root CA files.
    caddy_snip.write_text(
        "pki {\n"
        "\tca local {\n"
        "\t\troot {\n"
        "\t\t\tformat pem_file\n"
        # Reference mounted persistent Root CA certificate and private key inside Caddy.
        "\t\t\tcert /etc/caddy/demo-ca/root.crt\n"
        "\t\t\tkey /etc/caddy/demo-ca/root.key\n"
        "\t\t}\n"
        "\t}\n"
        "}\n",
        encoding="utf-8",
    )
    # Mark Caddy PKI snippet world-readable on POSIX so non-root Caddy workers can load it.
    if os.name != "nt":
        os.chmod(caddy_snip, 0o644)
    return {"dir": target, "cert": cert_path, "key": key_path, "caddy": caddy_snip}


def _is_loopback_or_lan_demo_host(domain: str) -> bool:
    """Return ``True`` only for loopback, ``.local`` mDNS LAN hosts, or private RFC 1918 IPs.

    Args:
        domain: Target hostname or IP literal.

    Returns:
        ``True`` if local demo TLS is safe for this host, ``False`` for public campus domains.
    """
    # Allow loopback literals and `.localhost` / `.local` mDNS LAN hostnames.
    host = domain.strip().lower().strip("[]")
    if host in {"", "localhost", "127.0.0.1", "::1"} or host.endswith((".localhost", ".local")):
        return True
    # Allow RFC 1918 private LAN IP addresses while rejecting public DNS names and public IPs.
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False


def _is_demo_internal_tls(env: dict[str, str]) -> bool:
    """Return ``True`` when running demo mode with internal TLS on loopback or a LAN dev host.

    Args:
        env: Effective Compose environment dictionary.

    Returns:
        ``True`` when the local demo TLS overlay should be mounted.
    """
    # Require demo env, demo security profile, internal TLS mode, and a local/LAN host.
    return (
        (env.get("EDUOSS_ENV") or "demo").strip().lower() == "demo"
        and (env.get("EDUOSS_SECURITY_PROFILE") or "demo").strip().lower() == "demo"
        # Ensure TLS mode is internal and host is loopback or private LAN (never public DNS).
        and (env.get("EDUOSS_TLS_MODE") or "internal").strip().lower() == "internal"
        and _is_loopback_or_lan_demo_host(env.get("EDUOSS_DOMAIN") or "localhost")
    )


def _demo_tls_overlay_files(
    repo_root: Path,
    env: dict[str, str],
    *,
    dry_run: bool = False,
) -> tuple[str, ...]:
    """Return optional demo TLS Compose overlay path and sync the local CA and localhost redirect.

    Args:
        repo_root: Repository root directory.
        env: Mutable Compose environment mapping updated with ``EDUOSS_DEMO_TLS_DIR``.
        dry_run: When ``True``, skip filesystem mutations while still returning overlay files.

    Returns:
        Tuple containing ``deploy/docker-compose.demo-tls.yml`` when active, else empty tuple.
    """
    if not _is_demo_internal_tls(env):
        return ()
    overlay_rel = "deploy/docker-compose.demo-tls.yml"
    # Return empty tuple if overlay Compose file is missing.
    if not (repo_root / overlay_rel).is_file():
        return ()
    # Ensure Root CA exists unless dry-run, and export resolved `EDUOSS_DEMO_TLS_DIR`.
    tls_dir = Path(env.get("EDUOSS_DEMO_TLS_DIR") or DEFAULT_DEMO_TLS_DIR)
    if not dry_run:
        # Generate or reuse persistent demo Root CA and keep localhost redirect synced.
        paths = ensure_demo_local_ca(tls_dir)
        sync_demo_localhost_redirect(env.get("EDUOSS_DOMAIN", "localhost"), tls_dir=paths["dir"])
        env["EDUOSS_DEMO_TLS_DIR"] = str(paths["dir"])
    else:
        # Populate fallback TLS dir variable without touching disk during dry-run plans.
        env.setdefault("EDUOSS_DEMO_TLS_DIR", str(tls_dir))
    return (overlay_rel,)


def _cert_matches_eduoss_demo_ca(cert: x509.Certificate) -> bool:
    """Return ``True`` only when both Subject and Issuer match EduOSS Local Demo Authority.

    Args:
        cert: Parsed X.509 certificate object.

    Returns:
        ``True`` if both Subject and Issuer equal ``("EduOSS Local Demo", "EduOSS Demo Local Authority")``.
    """
    def _attrs(name: x509.Name) -> tuple[str | None, str | None]:
        """Extract Organization and CommonName attributes from an X.509 Name.

        Args:
            name: X.509 Distinguished Name object.

        Returns:
            Tuple ``(organization_name, common_name)``.
        """
        # Read Organization and CommonName OIDs from the X.509 Name.
        orgs = name.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)
        cns = name.get_attributes_for_oid(NameOID.COMMON_NAME)
        # Return `(Organization, CommonName)` tuple with None for missing OIDs.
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
    """Delete superseded EduOSS Demo Local Authority certs from login keychain.

    Strictly verifies both Subject and Issuer match ``("EduOSS Local Demo",
    "EduOSS Demo Local Authority")`` and never touches the System keychain,
    keeping only the active SHA-256 fingerprint matching ``keep_cert``.

    Args:
        keep_cert: Active Root CA PEM file whose SHA-256 fingerprint is retained.
        login_keychain: Optional keychain file override (defaults to user
            ``~/Library/Keychains/login.keychain-db``).

    Returns:
        List of deleted SHA-256 certificate fingerprints (uppercase hex).
    """
    # Skip keychain cleanup outside macOS or when user login keychain doesn't exist.
    if platform.system() != "Darwin":
        return []
    # Default to current user's login keychain database when omitted.
    kc = login_keychain or (Path.home() / "Library" / "Keychains" / "login.keychain-db")
    if not kc.is_file():
        return []

    # Compute active SHA-256 fingerprint to retain when `keep_cert` is supplied.
    keep_fp: str | None = None
    if keep_cert is not None and keep_cert.is_file():
        # Load active Root CA PEM bytes to compute SHA-256 retention fingerprint.
        try:
            active_cert = x509.load_pem_x509_certificate(keep_cert.read_bytes())
            # Compute SHA-256 fingerprint matching macOS `security delete-certificate -Z`.
            keep_fp = active_cert.fingerprint(hashes.SHA256()).hex().upper()
        except ValueError:
            keep_fp = None

    # Export all matching PEM blocks from the user's login keychain.
    res = subprocess.run(
        ["security", "find-certificate", "-a", "-c", "EduOSS Demo Local Authority", "-p", str(kc)],
        # Capture PEM output quietly without raising if no certs match.
        capture_output=True,
        text=True,
        check=False,
    )
    # Abort early if security command failed or returned no matching certificates.
    if res.returncode != 0 or not res.stdout.strip():
        return []

    # Parse each exported PEM block, verify exact Subject/Issuer, and delete stale certs.
    deleted: list[str] = []
    marker = "-----BEGIN CERTIFICATE-----"
    for block in res.stdout.split(marker):
        # Skip leading empty fragment before the first PEM header.
        if not block.strip():
            # Skip malformed PEM fragments cleanly.
            continue
        # Reassemble PEM certificate text and skip unparseable blocks safely.
        pem_bytes = (marker + block).encode("utf-8")
        try:
            # Parse PEM block into an X.509 certificate object.
            cert = x509.load_pem_x509_certificate(pem_bytes)
        except ValueError:
            continue
        # Only delete certificates issued strictly by/for EduOSS Demo Local Authority.
        if not _cert_matches_eduoss_demo_ca(cert):
            continue
        fp = cert.fingerprint(hashes.SHA256()).hex().upper()
        # Retain currently active Root CA fingerprint so browser/keychain trust persists.
        if keep_fp is not None and fp == keep_fp:
            continue
        # Delete stale certificate by uppercase SHA-256 hash (`-Z`) from login keychain.
        del_res = subprocess.run(
            ["security", "delete-certificate", "-Z", fp, str(kc)],
            # Suppress stdout/stderr while deleting superseded login-keychain cert.
            capture_output=True,
            text=True,
            check=False,
        )
        # Record deleted SHA-256 fingerprint when `security delete-certificate` succeeds.
        if del_res.returncode == 0:
            deleted.append(fp)
    return deleted


def _ensure_macos_login_keychain_trust(ca_cert: Path) -> tuple[bool, str | None]:
    """Trust the local demo Root CA in macOS user login keychain (no sudo); returns ``(trusted, fallback_hint)``.

    Args:
        ca_cert: Path to the local demo Root CA certificate PEM file.

    Returns:
        Tuple ``(trusted_bool, manual_command_hint_or_none)``.
    """
    # Skip non-macOS hosts or missing CA certificate files.
    if platform.system() != "Darwin" or not ca_cert.is_file():
        return False, None
    # Prune stale Demo CA certs from login keychain before verifying trust.
    login_kc = Path.home() / "Library" / "Keychains" / "login.keychain-db"
    _cleanup_stale_macos_demo_ca_certs(keep_cert=ca_cert, login_keychain=login_kc)
    # Check if active Root CA is already trusted by macOS Security framework.
    verify = subprocess.run(
        ["security", "verify-cert", "-c", str(ca_cert), "-p", "basic"],
        # Capture non-interactive security CLI verification status quietly.
        capture_output=True,
        text=True,
        check=False,
    )
    # Return immediately when active Demo Root CA is already trusted.
    if verify.returncode == 0:
        return True, None
    # Attempt non-sudo user login keychain trust insertion and re-verify.
    add_cmd = ["security", "add-trusted-cert", "-r", "trustRoot", "-k", str(login_kc), str(ca_cert)]
    add_res = subprocess.run(add_cmd, capture_output=True, text=True, check=False)
    # Re-verify trust policy after adding certificate to user login keychain.
    if add_res.returncode == 0:
        reverify = subprocess.run(
            ["security", "verify-cert", "-c", str(ca_cert), "-p", "basic"],
            # Capture re-verification output cleanly without raising.
            capture_output=True,
            text=True,
            check=False,
        )
        # Return `(True, None)` once `security verify-cert` confirms trust.
        if reverify.returncode == 0:
            return True, None
    # Return manual `security add-trusted-cert` hint if GUI keychain prompt was cancelled.
    return False, f"Trust Demo Root CA once in Keychain: {' '.join(add_cmd)}"


def _macos_ca_trust_hint(repo_root: Path, env: dict[str, str]) -> str | None:
    """Export Caddy's internal Root CA on macOS and ensure/explain trust for Safari.

    Args:
        repo_root: Repository root directory.
        env: Active merged environment mapping.

    Returns:
        Manual trust command hint string if untrusted, else ``None``.
    """
    # Skip outside macOS or when TLS mode uses public ACME certificates instead of internal PKI.
    if platform.system() != "Darwin":
        return None
    tls_mode = (env.get("EDUOSS_TLS_MODE") or "internal").strip().lower()
    # Public ACME / custom TLS certificates do not need local CA trust tips.
    if tls_mode != "internal":
        return None
    # Prefer persistent loopback demo CA trust inside user login keychain without sudo.
    if _is_demo_loopback_tls(env) and (env.get("EDUOSS_DEMO_TLS_DIR") or "").strip():
        demo_cert = Path(env["EDUOSS_DEMO_TLS_DIR"]) / "root.crt"
        # Trust persistent demo Root CA in user login keychain without sudo when present.
        if demo_cert.is_file():
            trusted, hint = _ensure_macos_login_keychain_trust(demo_cert)
            return None if trusted else hint
    # Otherwise export ephemeral Caddy Root CA and verify macOS trust store status.
    try:
        res = export_caddy_root_ca(repo_root=repo_root, project_name=DEMO_PROJECT)
    except OSError:
        return None
    # Abort silently if Caddy container CA export failed or file does not exist.
    ca_path = str(res.get("ca_cert_path") or "")
    if not res.get("exported") or not ca_path or not Path(ca_path).is_file():
        return None
    # Check if exported Caddy Root CA is already trusted; emit sudo command hint if not.
    verify = subprocess.run(
        ["security", "verify-cert", "-c", ca_path, "-p", "basic"],
        # Capture macOS trust verification result silently.
        capture_output=True,
        text=True,
        check=False,
    )
    # Omit Safari manual trust prompt when Caddy Root CA already passes verification.
    if verify.returncode == 0:
        return None
    # Return copy-pasteable `sudo security add-trusted-cert` instruction for Safari.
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
    r"""Bring up the unified turnkey Portal stack (Caddy + Dex OIDC + all consoles + Tabularis).

    Args:
        repo_root: Repository root directory.
        scale: Synthetic SIS seed scale (``"ci"`` or ``"full"``).
        open_browser: Launch OS browser pointing to the Landing Portal when live.
        build: Rebuild custom container images locally instead of pulling prebuilt GHCR images.
        dry_run: Return resolved configuration and Compose command without mutating containers.
        config_path: Optional path to declarative ``eduoss.provision.json``.
        extra_profiles: Extra Compose profiles appended to active profile list.
        duckdb_memory_limit: Optional ``EDUOSS_DUCKDB_MEM_LIMIT`` override.
        ollama_model: Optional ``OLLAMA_MODEL`` override.
        pull_policy: Optional ``EDUOSS_PULL_POLICY`` override.

    Returns:
        Summary dictionary containing ``dry_run``, ``project``, and ``portal_url``.

    Raises:
        RuntimeError: If Caddy HTTPS healthcheck or Dex OIDC discovery times out.
    """
    # Auto-bootstrap `.env` via `eduoss_cli.py` on fresh clones before resolving context.
    if not dry_run and not _load_env_file(repo_root):
        subprocess.run([sys.executable, str(repo_root / "scripts" / "eduoss_cli.py"), "bootstrap"], cwd=repo_root, check=True)

    # Resolve merged environment, active profiles, GPU/TLS overlays, and Ollama model topology.
    env, active_profiles, effective_scale, resolved_cfg_path, mem_gib = _resolve_demo_context(
        repo_root,
        scale=scale,
        dry_run=dry_run,
        # Forward optional provision manifest, profiles, DuckDB/Ollama overrides, and pull policy.
        config_path=config_path,
        extra_profiles=extra_profiles,
        # Apply CLI DuckDB memory cap, Ollama tag, and image pull policy overrides.
        duckdb_memory_limit=duckdb_memory_limit,
        ollama_model=ollama_model,
        pull_policy=pull_policy,
        host=host,
    )
    # Collect GPU and loopback demo-TLS Compose overlay filenames.
    extra_compose = (
        *_gpu_overlay_files(repo_root, active_profiles, dry_run=dry_run),
        *_demo_tls_overlay_files(repo_root, env, dry_run=dry_run),
    )
    # Detect optimal Ollama model tag (MLX vs GPU vs 2-bit CPU) when unset.
    if not dry_run and not env.get("OLLAMA_MODEL"):
        # Select Apple MLX, NVIDIA GPU, or 2-bit CPU Gemma 4 tag automatically.
        topo = resolve_ollama_topology(
            eduoss_env=env.get("EDUOSS_ENV", "demo"),
            security_profile=env.get("EDUOSS_SECURITY_PROFILE", "demo"),
            # Forward configured upstream, empty model, GPU request flag, and CPU fallback flag.
            configured_upstream=env.get("EDUOSS_OLLAMA_UPSTREAM", ""),
            configured_model=env.get("OLLAMA_MODEL", ""),
            gpu_profile_requested="gpu" in active_profiles,
            allow_cpu_fallback=env.get("EDUOSS_ALLOW_CPU_FALLBACK", "true").lower() not in {"0", "false", "no"},
        )
        # Store resolved Ollama model tag before building `docker compose up` command.
        env["OLLAMA_MODEL"] = str(topo["model"])
    cmd = [*_compose_cmd(repo_root, profiles=active_profiles, extra_compose_files=extra_compose), "up", "-d"]
    cmd.append("--build" if build else "--no-build")

    # Return resolved dry-run execution plan without starting containers or touching disk.
    if dry_run:
        return {
            "dry_run": True,
            "project": DEMO_PROJECT,
            # Include active profiles, seed scale, build flag, and pull policy.
            "profiles": list(active_profiles),
            "scale": effective_scale,
            "build": build,
            "pull_policy": env["EDUOSS_PULL_POLICY"],
            # Include config manifest path, Compose argv, and public Portal URL.
            "config_path": str(resolved_cfg_path) if resolved_cfg_path else None,
            "command": cmd,
            "portal_url": f"{env['EDUOSS_BASE_URL']}/",
        }

    # Apply VM-RAM-aware DuckDB memory/thread sizing and create host mount directories.
    env["EDUOSS_DUCKDB_MEM_LIMIT"] = _recommended_duckdb_mem_limit(
        mem_gib, duckdb_memory_limit or env.get("EDUOSS_DUCKDB_MEM_LIMIT")
    )
    # Scale dbt threads to 4 on >=10 GiB Docker VMs or 2 on smaller laptops.
    env.setdefault("EDUOSS_DBT_THREADS", "4" if (mem_gib is None or mem_gib >= 10.0) else "2")
    # Pre-create host bind-mount directories so Docker creates them owned by the current user.
    (repo_root / "data" / "bi").mkdir(parents=True, exist_ok=True)
    (repo_root / "data" / "analyst").mkdir(parents=True, exist_ok=True)
    # Audit ledger & shared L2 ML export / SQL handoff mount points.
    (repo_root / "data" / "audit").mkdir(parents=True, exist_ok=True)
    (repo_root / "data" / "exports" / "ml").mkdir(parents=True, exist_ok=True)
    (repo_root / "workspace" / "sql").mkdir(parents=True, exist_ok=True)

    # Execute 6-step turnkey Portal launch under animated terminal progress UI.
    with StepProgress(
        "edu-oss Turnkey Portal Setup",
        total_steps=6,
        # Route Compose subprocess logs to `logs/eduoss-setup.log`.
        log_path=repo_root / "logs" / "eduoss-setup.log",
    ) as ui:
        # Warn when Docker VM RAM is below the 12 GiB full-stack recommendation.
        if mem_gib is not None and mem_gib < 9.5:
            # Emit persistent RAM notice without disturbing the step counter.
            ui.note(
                f"Docker VM RAM is {mem_gib:.1f} GiB (12 GiB+ recommended); "
                f"using EDUOSS_DUCKDB_MEM_LIMIT={env['EDUOSS_DUCKDB_MEM_LIMIT']}."
            )

        # Step 1: Pull prebuilt GHCR/upstream images or build local custom images.
        img_label = "Building custom container images" if build else "Checking & pulling container images"
        img_done = "Custom container images built" if build else "Container images ready"
        with ui.step(img_label, done_label=img_done):
            # Include the ephemeral bootstrap profile so eduoss-bootstrap is pulled or built too.
            _ensure_demo_images(
                repo_root,
                env,
                # Deduplicate profile list before inspecting/pulling all required images.
                tuple(dict.fromkeys([*active_profiles, "bootstrap"])),
                build=build,
                ui=ui,
            )

        # Step 3: Launch core data services (MinIO, Dagster, and local Postgres ODS when enabled).
        with ui.step("Starting core data services (MinIO, Dagster, optional Postgres ODS)", done_label="Core data services healthy"):
            stop_compose_stacks(action="stop")
            # Stage A: Start core data/ELT containers (and slow non-DuckDB DB/init services when RAM >= 10 GiB).
            include_local_ods = "ods" in active_profiles
            stage_a_cmd = [*_compose_cmd(repo_root, profiles=active_profiles), "up", "-d", "--no-build"]
            stage_a_cmd.extend(_stage_a_services(active_profiles, mem_gib, include_local_ods=include_local_ods))
            # Start Stage A containers and wait for required healthchecks to pass.
            ui.run(stage_a_cmd, cwd=repo_root, env=env)
            ui.update("Waiting for core data service healthchecks")
            if include_local_ods:
                _wait_for_container_healthy(_container_name("sis-postgres"), timeout_s=120)
            # Ensure Dagster webserver is healthy before invoking lakehouse seed/build jobs.
            _wait_for_container_healthy(_container_name("dagster-webserver"), timeout_s=180)

        # Step 4: Seed synthetic demo data and build DuckDB lakehouse when not yet initialized.
        fresh_seed = _seed_demo_if_needed(repo_root, env, scale=effective_scale, ui=ui, dev_mount=dev_mount)

        # Step 5: Launch full unified Portal stack including Caddy, Dex, and all web consoles.
        with ui.step("Starting unified Portal stack (Caddy, Dex, Superset, OpenMetadata, Frappe, Tabularis)", done_label="Unified Portal containers started"):
            up_cmd = [
                *_compose_cmd(repo_root, profiles=active_profiles, extra_compose_files=extra_compose),
                "up",
                # Run detached and avoid rebuilding already-prepared images.
                "-d",
                "--no-build",
            ]
            # Launch unified Portal stack and wait for Caddy HTTPS healthcheck.
            ui.run(up_cmd, cwd=repo_root, env=env)
            ui.update("Waiting for Caddy HTTPS gateway")
            _wait_for_container_healthy(_container_name("caddy"), timeout_s=120)

        # Step 6: Bootstrap all consoles concurrently and poll Caddy + Dex OIDC discovery.
        with ui.step("Bootstrapping consoles & verifying HTTPS/OIDC", done_label="Consoles & HTTPS/OIDC ready"):
            _bootstrap_consoles(repo_root, env, fresh_seed=fresh_seed, ui=ui, dev_mount=dev_mount)
            ui.update("Verifying Caddy HTTPS & Dex OIDC discovery")
            # Resolve public URL, classify loopback vs remote host, and export remote Root CA before probing.
            base_url = env["EDUOSS_BASE_URL"]
            domain = (env.get("EDUOSS_DOMAIN") or "localhost").strip().lower()
            is_remote_host = domain not in _DEMO_LOOPBACK_HOSTS
            tls_mode = (env.get("EDUOSS_TLS_MODE") or "internal").strip().lower()
            # Export Caddy's internal Root CA ahead of the strict-TLS readiness loop for non-loopback hosts.
            remote_ca_info: dict[str, object] = {}
            if is_remote_host and tls_mode == "internal":
                remote_ca_info = export_caddy_root_ca(repo_root, project_name=DEMO_PROJECT)
            # Pick the matching local/exported CA bundle for HTTPS verification.
            ca_verify = resolve_local_ca_verify(repo_root, env)
            probe_verify: bool | str = ca_verify if isinstance(ca_verify, str) else False
            # Poll local Caddy HTTPS healthz and Dex `.well-known/openid-configuration` up to 60s.
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                # Ignore transient TLS/connection errors while Caddy and Dex finalize startup.
                try:
                    # Retry remote Caddy Root CA export inside the probe window if Caddy just finished PKI init.
                    if is_remote_host and tls_mode == "internal" and not remote_ca_info.get("exported"):
                        remote_ca_info = export_caddy_root_ca(repo_root, project_name=DEMO_PROJECT)
                        ca_verify = resolve_local_ca_verify(repo_root, env)
                        probe_verify = ca_verify if isinstance(ca_verify, str) else False
                    # Suppress self-signed HTTPS warnings only when probing without local CA cert.
                    with warnings.catch_warnings():
                        if probe_verify is False:
                            warnings.simplefilter("ignore")
                        # Probe Caddy healthcheck and Dex OIDC discovery over configured `base_url` (SAN-safe).
                        hz = requests.get(f"{base_url}/caddy-healthz", verify=probe_verify, timeout=5)
                        disc = requests.get(f"{base_url}/dex/.well-known/openid-configuration", verify=probe_verify, timeout=5)
                    # Break immediately once both Caddy TLS healthz and Dex discovery return 200.
                    if hz.status_code == 200 and disc.status_code == 200:
                        break
                except requests.RequestException:
                    pass
                # Pause briefly between HTTPS/OIDC readiness polls.
                time.sleep(2)
            else:
                raise RuntimeError(f"Timed out waiting for {base_url}/caddy-healthz and /dex OIDC discovery.")

    # Print live Portal URL, optional macOS CA trust tip, and demo persona credentials.
    portal_url = f"{base_url}/"
    # Ensure Caddy's internal Root CA is exported for remote hosts if not already captured during probing.
    if is_remote_host and tls_mode == "internal" and not remote_ca_info.get("exported"):
        remote_ca_info = export_caddy_root_ca(repo_root, project_name=DEMO_PROJECT)
    # Check macOS trust hint and print launch banner.
    ca_hint = _macos_ca_trust_hint(repo_root, env)
    print()
    # Display landing URL and optional Safari CA trust command.
    print("✅ edu-oss Turnkey Portal is LIVE!")
    # Display landing URL and Safari CA trust hint when needed.
    print(f"   Landing Portal : {portal_url}")
    if ca_hint:
        print(f"   Safari TLS Tip : {ca_hint}")
    # Print remote Root CA path, SHA-256 fingerprint, Ollama firewall reminder, and verify command.
    if is_remote_host:
        if remote_ca_info.get("exported"):
            print(f"   Remote Root CA : {remote_ca_info.get('ca_cert_path')}")
            # Surface SHA-256 fingerprint so remote clients can verify CA authenticity out-of-band.
            if remote_ca_info.get("sha256_fingerprint"):
                print(f"   CA SHA-256     : {remote_ca_info.get('sha256_fingerprint')}")
        # Print host Ollama lockdown and remote one-command certification shortcuts.
        print("   Ollama Guard   : Lock down :11434 via `.venv/bin/python scripts/setup_center_node.py --platform auto --dry-run`")
        print(f"   Remote Verify  : make verify-remote BASE_URL={base_url}")
    # Display clickable demo persona logins.
    print("   Demo Personas  : provost_user@eduoss.local / provost (Provost)")
    # Display Dean, Analyst, Admin credentials and lifecycle Makefile shortcuts.
    print("                    dean_eng_user@eduoss.local / deaneng (Dean)")
    print("                    ir_analyst@eduoss.local / analyst (Analyst)")
    print("                    admin@eduoss.local / admin (Admin / DBA)")
    # Print spin-down, image refresh, and factory-reset Makefile shortcuts.
    print("   Spin Down      : make stop   (pause, keep state) | make down (remove containers, keep volumes)")
    print("   Refresh Images : make demo-pull  |  Factory Reset: make reset")

    # Open browser automatically unless `--no-open` was passed.
    if open_browser:
        _open_browser(portal_url)
    return {"dry_run": False, "project": DEMO_PROJECT, "portal_url": portal_url}


def demo_pull(
    repo_root: Path = REPO_ROOT,
    config_path: Path | None = None,
    extra_profiles: tuple[str, ...] = (),
) -> None:
    """Force-pull latest GHCR & upstream images for all active demo profiles.

    Args:
        repo_root: Repository root directory.
        config_path: Optional path to ``eduoss.provision.json``.
        extra_profiles: Extra Compose profiles included in the pull.
    """
    # Resolve active demo context with `pull_policy="always"` and pull all images.
    env, active_profiles, _, _, _ = _resolve_demo_context(
        repo_root,
        config_path=config_path,
        # Forward extra profiles and force `always` pull policy.
        extra_profiles=extra_profiles,
        pull_policy="always",
    )
    # Run pull step under single-step `StepProgress` banner.
    with (
        StepProgress(
            "edu-oss Container Image Pull",
            total_steps=1,
            # Stream Compose pull logs to setup log file in quiet mode.
            log_path=repo_root / "logs" / "eduoss-setup.log",
        ) as ui,
        # Wrap image pull in single named progress step.
        ui.step("Pulling latest GHCR & upstream container images", done_label="Latest container images pulled"),
    ):
        # Pull all active runtime profiles plus the ephemeral eduoss-bootstrap image.
        _ensure_demo_images(
            repo_root,
            env,
            # Deduplicate active profile names with the bootstrap profile.
            tuple(dict.fromkeys([*active_profiles, "bootstrap"])),
            build=False,
            ui=ui,
        )


def _clean_dlt_staging_dirs(repo_root: Path) -> None:
    """Remove host bind-mounted ``dlt`` staging and temporary directories under ``data/``.

    Args:
        repo_root: Repository root directory containing ``data/``.
    """
    # Wipe `.dlt-staging` and `.tmp` so stale normalize packages never wedge fresh runs.
    data_dir = repo_root / "data"
    for rel in (".dlt-staging", ".tmp"):
        target = data_dir / rel
        # Ignore transient permission errors if Docker already removed part of the scratch tree.
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)


def _clean_demo_data_artifacts(repo_root: Path) -> None:
    """Clear bind-mounted demo databases, ``dlt`` staging, markers, and exports on reset.

    Args:
        repo_root: Repository root directory containing ``data/``.
    """
    # Delegate full runtime cleanup to the shared CLI helper after clearing dlt staging dirs.
    from scripts.eduoss_cli import clean_runtime_data

    _clean_dlt_staging_dirs(repo_root)
    clean_runtime_data(repo_root)


def demo_down(repo_root: Path = REPO_ROOT, remove_volumes: bool = False, rotate_ca: bool = False) -> None:
    """Stop/remove the unified turnkey Portal stack (``eduoss_demo``).

    Args:
        repo_root: Repository root directory containing ``deploy/docker-compose.prod.yml``.
        remove_volumes: When ``True``, pass ``-v`` to wipe named volumes and host demo artifacts.
        rotate_ca: When ``True`` with ``remove_volumes``, remove local demo Root CA files and
            purge stale macOS login-keychain trust entries.
    """
    # Build Compose down command spanning all production profiles so optional containers stop cleanly.
    cmd = [*_compose_cmd(repo_root, profiles=ALL_PROD_PROFILES), "down"]
    if remove_volumes:
        cmd.append("-v")
    # Pick progress banner and step labels matching stop vs. destructive volume reset.
    title = "edu-oss Turnkey Portal Reset" if remove_volumes else "edu-oss Turnkey Portal Stop"
    label = "Stopping containers & wiping demo volumes" if remove_volumes else "Stopping turnkey Portal containers"
    done = "Demo containers & volumes wiped" if remove_volumes else "Turnkey Portal containers stopped"
    # Execute teardown under a single-step progress banner logging Compose output to disk.
    with (
        StepProgress(
            title,
            total_steps=1,
            # Stream teardown logs to the shared setup log file for post-mortem inspection.
            log_path=repo_root / "logs" / "eduoss-setup.log",
        ) as ui,
        # Wrap container removal and optional artifact cleanup inside one UI step.
        ui.step(label, done_label=done),
    ):
        # Remove dynamically spawned user-workspace containers before tearing down Compose networks.
        cleanup_managed_user_workspaces(remove=True)
        ui.run(cmd, cwd=repo_root, check=False)
        if remove_volumes:
            _clean_demo_data_artifacts(repo_root)
        # Rotate persistent demo local CA only when both full reset and rotate_ca are requested.
        if remove_volumes and rotate_ca:
            _cleanup_stale_macos_demo_ca_certs(keep_cert=None)
            tls_dir = Path(os.getenv("EDUOSS_DEMO_TLS_DIR") or DEFAULT_DEMO_TLS_DIR).expanduser()
            # Unlink Root CA cert, private key, and Caddy PKI snippet so next boot mints fresh keys.
            for fname in ("root.crt", "root.key", "demo-pki.caddy"):
                fpath = tls_dir / fname
                if fpath.is_file():
                    fpath.unlink()


def main() -> int:
    """CLI entry point for turnkey ``up``, ``pull``, ``down``, and ``reset`` demo lifecycle commands.

    Returns:
        Exit status code ``0``.
    """
    # Parse demo lifecycle subcommand and Compose/tuning CLI flags.
    parser = argparse.ArgumentParser(description="Manage the turnkey edu-oss Portal + Dex OIDC demo stack.")
    parser.add_argument("action", choices=("up", "pull", "down", "reset"), help="Lifecycle action")
    parser.add_argument("--config", type=Path, default=None, help="Path to declarative eduoss.provision.json")
    # Seed scale, extra profiles, DuckDB memory limit, and Ollama model overrides.
    parser.add_argument("--scale", choices=("ci", "full"), default="full", help="Synthetic SIS seed scale on first boot")
    parser.add_argument("--profiles", default="", help="Comma-separated extra Compose profiles (e.g. ml,gpu)")
    parser.add_argument("--memory-limit", default=None, help="Override EDUOSS_DUCKDB_MEM_LIMIT (e.g. 1200MB)")
    parser.add_argument("--ollama-model", default=None, help="Override OLLAMA_MODEL")
    # Image pull policy, browser launch suppress, and local build overrides.
    parser.add_argument("--pull-policy", choices=("missing", "always", "never"), default=None, help="Override EDUOSS_PULL_POLICY")
    parser.add_argument("--no-open", action="store_true", help="Do not launch default browser after startup")
    # Add `--build` flag to force local Dockerfile rebuilds instead of pulling GHCR images.
    parser.add_argument(
        "--build",
        action="store_true",
        help="Force rebuilding custom Docker images locally instead of pulling prebuilt GHCR images",
    )
    # Register optional `:ro` bootstrap dev mount and remote host binding flags.
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Overlay deploy/docker-compose.dev.yml (:ro local seeding script mounts into bootstrap container)",
    )
    # Allow binding EDUOSS_DOMAIN / EDUOSS_BASE_URL for remote testing from CLI.
    parser.add_argument(
        "--host",
        default=None,
        help="Bind EDUOSS_DOMAIN / EDUOSS_BASE_URL for remote testing (e.g. mac-mini.local or demo.university.edu)",
    )
    # Support non-mutating `--dry-run` preview alongside CA rotation during reset.
    parser.add_argument("--dry-run", action="store_true", help="Return resolved configuration without mutating containers")
    # Add `--rotate-ca` option to delete `~/.eduoss/demo-tls` CA during `reset`.
    parser.add_argument(
        "--rotate-ca",
        action="store_true",
        help="With `reset`, also delete the persistent demo Root CA in ~/.eduoss/demo-tls",
    )
    # Parse CLI arguments before dispatching action handler.
    args = parser.parse_args()

    # Split comma-separated `--profiles` and dispatch chosen lifecycle action.
    extra = tuple(p.strip() for p in args.profiles.split(",") if p.strip())
    if args.action == "up":
        # Enable optional `:ro` bootstrap script mounts via `--dev` or `EDUOSS_DEV_MOUNT=1`.
        dev_flag = bool(args.dev or os.getenv("EDUOSS_DEV_MOUNT", "").strip().lower() in {"1", "true", "yes"})
        # Launch turnkey demo stack with resolved scale, build, pull, and dev-mount options.
        demo_up(
            scale=args.scale,
            open_browser=not args.no_open,
            build=bool(args.build),
            # Pass dry-run flag and optional declarative provision manifest path.
            dry_run=args.dry_run,
            config_path=args.config,
            # Forward extra Compose profiles, DuckDB memory cap, Ollama tag, and pull policy.
            extra_profiles=extra,
            duckdb_memory_limit=args.memory_limit,
            ollama_model=args.ollama_model,
            pull_policy=args.pull_policy,
            # Forward dev-mount boolean to control `deploy/docker-compose.dev.yml` overlay.
            dev_mount=dev_flag,
            host=args.host,
        )
    # Handle `pull`, `down`, and `reset` subcommands.
    elif args.action == "pull":
        demo_pull(config_path=args.config, extra_profiles=extra)
    elif args.action == "down":
        # Stop and remove containers while preserving named Docker volumes.
        demo_down(remove_volumes=False)
    elif args.action == "reset":
        # Wipe Compose volumes and optionally rotate persistent demo Root CA.
        demo_down(remove_volumes=True, rotate_ca=bool(args.rotate_ca))
    return 0


if __name__ == "__main__":
    sys.exit(main())
