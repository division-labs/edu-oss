#!/usr/bin/env python3
"""Multi-user Workspace Broker: authenticated HTTP/WebSocket proxy & hardened container spawner.

Exposes two internal reverse-proxy listeners behind Caddy on `eduoss_data_internal`:
  - Port 8090 (`/ide/*`): per-user hardened `eduoss-vscodium-<uid>` containers (`1000:1000`).
  - Port 8091 (`/dba/*`): per-user hardened `eduoss-tabularis-<uid>` containers (`10001:10001`)
    with private SQL notebooks/queries and role/office-scoped DB connections.

All container creation/lifecycle uses `eduoss_socket_proxy` (`DOCKER_HOST=tcp://docker-socket-proxy:2375`)
with zero raw `/var/run/docker.sock` access and introspects live Compose mounts/networks from Docker.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import re
import secrets
import selectors
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, quote, urlparse

import requests
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from scripts.api_contracts import WorkspaceResolveQuery, format_validation_error
from scripts.console_provisioners import (
    TabularisCapabilities,
    build_tabularis_connection_specs,
    sync_tabularis_instance,
)
from scripts.http_security import (
    ALLOWED_PROXY_RESPONSE_HEADERS,
    parse_connection_hop_headers,
    sanitize_header_pair,
    sanitize_header_value,
    sanitize_request_target,
)
from scripts.provision_schema import OfficeWorkspaceSpec, UserQuotaConfig
from scripts.runtime_secrets import get_secret
from scripts.structured_log import get_logger, log_event

LOGGER = get_logger("eduoss.workspace_broker")

WorkspaceKind = Literal["ide", "tabularis"]

_SLUG_SAFE_RE = re.compile(r"[^a-z0-9]+")
_MAX_PROXY_BODY_BYTES = 50 * 1024 * 1024
_DEFAULT_ADMIN_GROUPS = frozenset({"eduoss-admin"})
_DEFAULT_IDE_GROUPS = frozenset({"eduoss-admin", "eduoss-ir-analyst"})
_VSCODIUM_UID = 1000
_TABULARIS_UID = 10001
_OFFICE_SHARED_GID = 10001


@dataclass(frozen=True)
class MountSource:
    """Resolved Docker mount backing for either a named volume (with Subpath) or a bind directory."""

    mount_type: Literal["volume", "bind"]
    source: str


@dataclass(frozen=True)
class BrokerConfig:
    """Runtime configuration for the multi-user Workspace Broker."""

    docker_host: str
    vscodium_image: str
    tabularis_image: str
    internal_network: str
    users_root: Path
    offices_root: Path
    bi_data_root: Path
    users_mount: MountSource
    offices_mount: MountSource
    bi_data_mount: MountSource
    offices: tuple[OfficeWorkspaceSpec, ...]
    quotas: UserQuotaConfig
    admin_groups: frozenset[str] = _DEFAULT_ADMIN_GROUPS
    allowed_ide_groups: frozenset[str] = _DEFAULT_IDE_GROUPS
    mlflow_tracking_uri: str = "http://mlflow:5000/mlflow"
    minio_endpoint: str = "http://minio:9000"
    ollama_host: str = "http://caddy:11434"
    ollama_model: str = "gemma4:26b"
    pgbouncer_host: str = "sis-pgbouncer"
    pgbouncer_port: int = 5432
    postgres_host: str = "sis-postgres"
    postgres_db: str = "sis_oltp"
    postgres_user: str = "sis_admin"
    postgres_password: str = ""
    analyst_db_user: str = "ir_analyst_user"
    analyst_db_password: str = ""
    tabularis_public_url: str = "https://localhost"
    tabularis_allowed_origins: str = "https://localhost"
    tabularis_trusted_proxies: str = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.1/32"
    tabularis_proxy_secret: str = ""
    tabularis_secret_key: str = ""
    tabularis_provisioning_token: str = ""
    analyst_allow_high_risk: bool = False
    office_minio_creds: tuple[tuple[str, str, str], ...] = ()
    statutory_reporting_mount: MountSource | None = None
    statutory_bucket: str = "lakehouse-statutory-filings"
    workspace_container_port: int = 8080
    container_ready_timeout_s: float = 45.0
    reap_interval_s: float = 60.0

    @classmethod
    def from_env(cls) -> BrokerConfig:
        """Build a validated `BrokerConfig` from container environment variables.

        Returns:
            Populated immutable ``BrokerConfig`` parsed from process environment variables.

        Raises:
            ValueError: If ``EDUOSS_OFFICES_JSON`` is not a JSON array or schema validation fails.
        """
        # Parse and Pydantic-validate per-office workspace definitions from JSON config.
        raw_offices = os.getenv("EDUOSS_OFFICES_JSON", "[]").strip() or "[]"
        parsed_offices = json.loads(raw_offices)
        if not isinstance(parsed_offices, list):
            raise ValueError("EDUOSS_OFFICES_JSON must be a JSON array.")
        # Materialize validated immutable OfficeWorkspaceSpec records for RBAC matching.
        offices = tuple(OfficeWorkspaceSpec.model_validate(item) for item in parsed_offices)

        # Load per-user cgroup resource limits and idle-reaper timeout defaults.
        quotas = UserQuotaConfig(
            max_cpu=float(os.getenv("EDUOSS_USER_MAX_CPU", "2.0")),
            max_memory_gb=float(os.getenv("EDUOSS_USER_MAX_MEMORY_GB", "2.0")),
            pids_limit=int(os.getenv("EDUOSS_USER_PIDS_LIMIT", "256")),
            # Cap private user directory usage and idle lifetime to prevent host exhaustion.
            private_storage_gb=float(os.getenv("EDUOSS_USER_PRIVATE_STORAGE_GB", "10.0")),
            idle_timeout_minutes=int(os.getenv("EDUOSS_USER_IDLE_TIMEOUT_MINUTES", "45")),
        )
        # Resolve default VSCodium and Tabularis image coordinates from registry + release tag.
        registry = os.getenv("EDUOSS_IMAGE_REGISTRY", "ghcr.io/division-labs").strip().rstrip("/")
        tag = os.getenv("EDUOSS_IMAGE_TAG", "0.6.0-rc.2").strip() or "0.6.0-rc.2"
        default_vsc_img = f"{registry}/eduoss-vscodium:{tag}"
        default_tab_img = f"{registry}/eduoss-tabularis:{tag}"

        # Normalize admin and IDE-eligible OIDC group allowlists to lowercase frozensets.
        admin_groups = frozenset(
            g.strip().lower()
            for g in os.getenv("EDUOSS_ADMIN_GROUPS", "eduoss-admin").split(",")
            # Ignore blank tokens from trailing commas and default to `eduoss-admin`.
            if g.strip()
        ) or _DEFAULT_ADMIN_GROUPS
        # Fall back to built-in default groups when the env var is blank.
        allowed_ide_groups = frozenset(
            g.strip().lower()
            for g in os.getenv("EDUOSS_IDE_GROUPS", "eduoss-admin,eduoss-ir-analyst").split(",")
            # Drop empty entries so malformed comma lists never authorize blank groups.
            if g.strip()
        ) or _DEFAULT_IDE_GROUPS

        # Collect office-scoped MinIO credentials only when both access and secret keys are set.
        office_creds: list[tuple[str, str, str]] = []
        for off in offices:
            env_slug = off.office_id.upper().replace("-", "_")
            ak = os.getenv(f"MINIO_OFFICE_{env_slug}_ACCESS_KEY", "").strip()
            # Skip incomplete key pairs rather than injecting broken S3 credentials into containers.
            sk = os.getenv(f"MINIO_OFFICE_{env_slug}_SECRET_KEY", "").strip()
            if ak and sk:
                office_creds.append((off.office_id, ak, sk))

        # Resolve broker-side filesystem roots where user homes, office shares, and BI snapshots live.
        users_root = Path(os.getenv("EDUOSS_USERS_ROOT", "/var/lib/eduoss/users"))
        offices_root = Path(os.getenv("EDUOSS_OFFICES_ROOT", "/var/lib/eduoss/offices"))
        bi_data_root = Path(os.getenv("EDUOSS_BI_DATA_ROOT", "/app/data/bi"))

        # Select named Docker volumes by default or host bind paths when explicitly overridden.
        users_mount = MountSource(
            mount_type="bind" if os.getenv("EDUOSS_HOST_USERS_MOUNT", "").strip() else "volume",
            source=os.getenv("EDUOSS_HOST_USERS_MOUNT", "workspace_users").strip(),
        )
        # Resolve shared offices backing independently so hosts may bind-mount office dirs.
        offices_mount = MountSource(
            mount_type="bind" if os.getenv("EDUOSS_HOST_OFFICES_MOUNT", "").strip() else "volume",
            source=os.getenv("EDUOSS_HOST_OFFICES_MOUNT", "workspace_offices").strip(),
        )
        # BI data is always mounted read-only from the host or shared bind directory.
        bi_mount = MountSource(
            mount_type="bind",
            source=os.getenv("EDUOSS_HOST_BI_DATA_MOUNT", str(bi_data_root)).strip(),
        )

        # Assemble the immutable BrokerConfig dataclass for container specs and proxy routing.
        return cls(
            docker_host=os.getenv("DOCKER_HOST", "tcp://docker-socket-proxy:2375").strip(),
            vscodium_image=os.getenv("EDUOSS_VSCODIUM_IMAGE", default_vsc_img).strip(),
            tabularis_image=os.getenv("EDUOSS_TABULARIS_IMAGE", default_tab_img).strip(),
            # Bind spawned user containers exclusively to the internal Compose network.
            internal_network=os.getenv("EDUOSS_INTERNAL_NETWORK", "eduoss_data_internal").strip(),
            # Bind broker filesystem paths alongside their Docker host-side mount sources.
            users_root=users_root,
            offices_root=offices_root,
            bi_data_root=bi_data_root,
            users_mount=users_mount,
            # Propagate resolved mount specs, office definitions, and RBAC group sets.
            offices_mount=offices_mount,
            bi_data_mount=bi_mount,
            offices=offices,
            quotas=quotas,
            # Internal data-plane service endpoints injected into spawned IDE containers.
            admin_groups=admin_groups,
            allowed_ide_groups=allowed_ide_groups,
            mlflow_tracking_uri=os.getenv("MLFLOW_TRACKING_URI", "http://mlflow:5000/mlflow").strip(),
            minio_endpoint=os.getenv("MINIO_ENDPOINT", "http://minio:9000").strip(),
            # Local LLM proxy and PgBouncer/PostgreSQL connection parameters.
            ollama_host=os.getenv("OLLAMA_HOST", "http://caddy:11434").strip(),
            ollama_model=os.getenv("OLLAMA_MODEL", "gemma4:26b").strip(),
            pgbouncer_host=os.getenv("PGBOUNCER_HOST", "sis-pgbouncer").strip(),
            pgbouncer_port=int(os.getenv("PGBOUNCER_PORT", "5432")),
            # Database credentials used to auto-provision role-scoped Tabularis connections.
            postgres_host=os.getenv("SIS_POSTGRES_HOST", "sis-postgres").strip(),
            postgres_db=os.getenv("SIS_POSTGRES_DB", "sis_oltp").strip(),
            postgres_user=os.getenv("SIS_POSTGRES_USER", "sis_admin").strip(),
            postgres_password=get_secret("SIS_POSTGRES_PASSWORD", "").strip(),
            # Read-only analyst DB role and public origin allowlist for Tabularis web sessions.
            analyst_db_user=os.getenv("SIS_ANALYST_USER", "ir_analyst_user").strip(),
            analyst_db_password=get_secret("SIS_ANALYST_PASSWORD", "test_analyst_pw").strip(),
            tabularis_public_url=os.getenv("TABULARIS_PUBLIC_URL", "https://localhost").strip(),
            tabularis_allowed_origins=os.getenv("TABULARIS_ALLOWED_ORIGINS", "https://localhost").strip(),
            # Trust only RFC1918/loopback reverse proxies in front of Tabularis web mode.
            tabularis_trusted_proxies=os.getenv(
                "TABULARIS_TRUSTED_PROXIES",
                "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.1/32",
            ).strip(),
            # Shared proxy secret, encryption key, and ephemeral machine provisioning bearer token.
            tabularis_proxy_secret=get_secret("TABULARIS_WEB_PROXY_SECRET", "").strip(),
            tabularis_secret_key=get_secret("TABULARIS_SECRET_KEY", "").strip(),
            # Fall back to a random per-process bearer token when no static token is configured.
            tabularis_provisioning_token=(
                os.getenv("TABULARIS_PROVISIONING_TOKEN", "").strip()
                or secrets.token_urlsafe(32)
            ),
            # High-risk analyst capabilities stay disabled by default in standup mode.
            analyst_allow_high_risk=(
                os.getenv("TABULARIS_ANALYST_ALLOW_HIGH_RISK", "false").strip().lower() in {"1", "true", "yes"}
            ),
            # Per-office MinIO credential tuples and optional read-only statutory code bind mount.
            office_minio_creds=tuple(office_creds),
            statutory_reporting_mount=(
                MountSource(mount_type="bind", source=os.getenv("EDUOSS_STATUTORY_REPORTING_HOST_PATH", "").strip())
                # Enable read-only Phase 6 code mount only when host path is explicitly configured.
                if os.getenv("EDUOSS_STATUTORY_REPORTING_HOST_PATH", "").strip()
                else None
            ),
            # Target MinIO bucket for statutory filings and internal workspace container port.
            statutory_bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings").strip() or "lakehouse-statutory-filings",
            workspace_container_port=int(os.getenv("EDUOSS_WORKSPACE_CONTAINER_PORT", "8080")),
        )


def derive_user_slug(email: str) -> str:
    """Derive a collision-resistant, DNS/path-safe identifier from a verified OIDC email.

    Args:
        email: Verified caller email address from ``X-Auth-Request-Email``.

    Returns:
        Lowercase ASCII slug ``<sanitized-local>-<sha256-10>`` safe for Docker names and paths.

    Raises:
        ValueError: If ``email`` is empty or lacks an ``@`` separator.
    """
    # Normalize case/whitespace and reject malformed identity headers before deriving paths.
    normalized = email.strip().lower()
    if not normalized or "@" not in normalized:
        raise ValueError(f"Invalid verified user email: {email!r}")
    # Append a 10-hex SHA-256 suffix so punctuation-distinct emails never collide on disk.
    local_part = normalized.split("@", 1)[0]
    prefix = _SLUG_SAFE_RE.sub("-", local_part).strip("-")[:24] or "user"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}-{digest}"


def parse_groups_header(raw_groups: str) -> tuple[str, ...]:
    """Parse comma- or space-delimited OIDC group assertions into normalized lowercase tokens.

    Args:
        raw_groups: Raw ``X-Auth-Request-Groups`` header value from oauth2-proxy/Caddy.

    Returns:
        Order-preserving tuple of unique, non-empty lowercase group names.
    """
    # Split on whitespace or commas and deduplicate while preserving caller group order.
    out: list[str] = []
    for token in re.split(r"[\s,]+", raw_groups.strip()):
        cleaned = token.strip().lower()
        # Omit empty tokens and duplicates before returning an immutable tuple.
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return tuple(out)


def authorize_offices(
    groups: tuple[str, ...],
    offices: tuple[OfficeWorkspaceSpec, ...],
    admin_groups: frozenset[str] = _DEFAULT_ADMIN_GROUPS,
) -> tuple[OfficeWorkspaceSpec, ...]:
    """Return the subset of configured office workspaces authorized for the caller's OIDC groups.

    Args:
        groups: Normalized OIDC group names asserted for the caller.
        offices: Configured ``OfficeWorkspaceSpec`` definitions across the deployment.
        admin_groups: Group names granted automatic access to every configured office.

    Returns:
        Tuple of ``OfficeWorkspaceSpec`` entries the caller is permitted to mount.
    """
    # Platform admins receive access to all configured office directories without explicit listing.
    caller_set = {g.lower() for g in groups}
    if caller_set & admin_groups:
        return offices
    # Otherwise intersect caller groups with each office's declared `oidc_groups`.
    authorized: list[OfficeWorkspaceSpec] = []
    for spec in offices:
        spec_groups = {g.lower() for g in spec.oidc_groups}
        # Grant mount access only when at least one OIDC group matches the office ACL.
        if caller_set & spec_groups:
            authorized.append(spec)
    return tuple(authorized)


def is_user_authorized_for_ide(
    email: str,
    groups: tuple[str, ...],
    cfg: BrokerConfig,
) -> tuple[bool, tuple[OfficeWorkspaceSpec, ...]]:
    """Check whether the verified caller is permitted to launch a personal IDE container.

    Args:
        email: Verified caller email address.
        groups: Normalized OIDC group tokens asserted for the caller.
        cfg: Active ``BrokerConfig`` containing offices, admin groups, and IDE allowlist.

    Returns:
        Tuple ``(is_allowed, authorized_offices)``.
    """
    # Require a valid email identity before evaluating office or IDE group entitlements.
    if not email.strip() or "@" not in email:
        return False, ()
    # Allow launch if the caller belongs to any authorized office or explicit IDE group.
    offices = authorize_offices(groups, cfg.offices, cfg.admin_groups)
    caller_set = {g.lower() for g in groups}
    allowed = bool(offices) or bool(caller_set & cfg.allowed_ide_groups)
    return allowed, offices


def validate_allowed_image(image: str, allowed_image: str, expected_marker: str = "eduoss-") -> None:
    """Enforce strict allowlist so the broker can only spawn approved non-privileged workspace images."""
    clean = image.strip()
    if not clean or clean != allowed_image.strip() or expected_marker not in clean:
        raise ValueError(f"Blocked disallowed workspace image {image!r}; only {allowed_image!r} is permitted.")


def _safe_chown(path: Path, uid: int, gid: int) -> None:
    """Apply target UID/GID ownership when running with CAP_CHOWN; skip silently in unprivileged tests.

    Args:
        path: Filesystem directory whose ownership should be updated.
        uid: Target numeric POSIX user ID.
        gid: Target numeric POSIX group ID.
    """
    # Tolerate PermissionError when unit tests execute as a non-root developer user.
    try:
        os.chown(path, uid, gid)
    except PermissionError:
        pass


def compute_dir_usage_bytes(root: Path) -> int:
    """Recursively sum regular-file byte sizes under `root` for storage quota checks.

    Args:
        root: Directory path whose regular files are summed.

    Returns:
        Total regular-file size in bytes (``0`` if ``root`` does not exist).
    """
    # Return zero cleanly for brand-new users whose home directory has not been created yet.
    if not root.exists():
        return 0
    total = 0
    # Ignore symlinks to prevent double-counting or escaping outside the user directory.
    for entry in root.rglob("*"):
        if entry.is_file() and not entry.is_symlink():
            # Skip transient files deleted concurrently during active IDE sessions.
            try:
                total += entry.stat().st_size
            except OSError:
                continue
    return total


def ensure_user_and_office_dirs(
    uid: str,
    authorized_offices: tuple[OfficeWorkspaceSpec, ...],
    users_root: Path,
    offices_root: Path,
) -> tuple[Path, list[Path]]:
    """Create `0700` per-user IDE/Tabularis homes and `02770` authorized shared office directories.

    Args:
        uid: Collision-resistant user slug derived from the caller's verified email.
        authorized_offices: Office workspace specifications the caller is permitted to access.
        users_root: Base directory holding isolated per-user home subdirectories.
        offices_root: Base directory holding shared office workspace directories.

    Returns:
        Tuple ``(user_dir, authorized_office_paths)``.

    Raises:
        ValueError: If ``uid`` or an ``office_id`` attempts path traversal outside its root.
    """
    # Canonicalize base roots first so `is_relative_to` enforces strict containment.
    users_base = users_root.resolve()
    offices_base = offices_root.resolve()
    users_base.mkdir(parents=True, exist_ok=True)
    offices_base.mkdir(parents=True, exist_ok=True)

    # Guard against path traversal before creating any per-user directory structure.
    user_dir = (users_base / uid).resolve()
    if not user_dir.is_relative_to(users_base) or user_dir == users_base:
        raise ValueError(f"Refusing path traversal for user slug {uid!r}.")

    # Use 0711 on the outer user dir so separate VSCodium (1000) and Tabularis (10001) UIDs can traverse.
    user_dir.mkdir(mode=0o711, parents=True, exist_ok=True)
    os.chmod(user_dir, 0o711)

    # Provision private 0700 VSCodium tree owned strictly by UID 1000.
    ide_root = user_dir / "ide"
    ide_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(ide_root, 0o700)
    _safe_chown(ide_root, _VSCODIUM_UID, _VSCODIUM_UID)
    # Pre-create workspace and server-data directories so read-only rootfs containers write cleanly.
    for sub in ("projects", "scratch", ".vscodium-server", ".vscodium-server/data", ".vscodium-server/data/User", ".vscodium-server/data/Machine"):
        sub_path = ide_root / sub
        sub_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Re-apply strict 0700 mode and UID 1000 ownership in case umask widened permissions.
        os.chmod(sub_path, 0o700)
        _safe_chown(sub_path, _VSCODIUM_UID, _VSCODIUM_UID)

    # Provision private 0700 Tabularis tree owned strictly by UID 10001.
    tab_root = user_dir / "tabularis"
    tab_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(tab_root, 0o700)
    _safe_chown(tab_root, _TABULARIS_UID, _TABULARIS_UID)
    # Pre-create Tabularis state and ML export directories under the user's private quota root.
    for sub in ("data", "exports"):
        sub_path = tab_root / sub
        sub_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Enforce 0700 permissions and UID 10001 ownership on each Tabularis subdirectory.
        os.chmod(sub_path, 0o700)
        _safe_chown(sub_path, _TABULARIS_UID, _TABULARIS_UID)

    # Provision setgid 02770 shared office directories so newly written files inherit shared GID 10001.
    office_paths: list[Path] = []
    for spec in authorized_offices:
        odir = (offices_base / spec.office_id).resolve()
        # Reject relative escapes or collisions with the shared offices root itself.
        if not odir.is_relative_to(offices_base) or odir == offices_base:
            raise ValueError(f"Refusing path traversal for office_id {spec.office_id!r}.")
        # Enforce setgid permissions and shared office group ownership on every authorized mount.
        odir.mkdir(mode=0o2770, parents=True, exist_ok=True)
        os.chmod(odir, 0o2770)
        _safe_chown(odir, _VSCODIUM_UID, _OFFICE_SHARED_GID)
        office_paths.append(odir)
    # Return the provisioned per-user root and authorized shared office directory list.
    return user_dir, office_paths


def _make_mount_entry(
    source_spec: MountSource,
    subpath: str | None,
    target: str,
    *,
    read_only: bool,
) -> dict[str, Any]:
    """Build a Docker Engine `HostConfig.Mounts` entry supporting named-volume `Subpath` or bind paths.

    Args:
        source_spec: Resolved ``MountSource`` indicating named volume vs host bind backing.
        subpath: Optional relative subdirectory within the volume or bind root.
        target: Absolute mount target path inside the spawned container.
        read_only: Mount the target read-only when ``True``.

    Returns:
        Docker Engine API ``HostConfig.Mounts`` dictionary.
    """
    # Use Docker Engine VolumeOptions.Subpath for named volumes so each user sees only their own subtree.
    if source_spec.mount_type == "volume":
        entry: dict[str, Any] = {
            "Type": "volume",
            "Source": source_spec.source,
            # Bind target path and read-only enforcement inside the named-volume mount spec.
            "Target": target,
            "ReadOnly": read_only,
        }
        # Strip leading/trailing slashes because Docker rejects absolute Subpath values.
        if subpath:
            entry["VolumeOptions"] = {"Subpath": subpath.strip("/")}
        return entry
    # Join host bind base path and optional relative subpath for local bind-mount deployments.
    base = source_spec.source.rstrip("/\\")
    src_path = f"{base}/{subpath.strip('/')}" if subpath else base
    # Construct Docker Engine bind-mount descriptor pointing at the resolved host directory.
    return {
        "Type": "bind",
        "Source": src_path,
        # Bind target path and read-only flag into the Docker Engine mount payload.
        "Target": target,
        "ReadOnly": read_only,
    }


def _resolve_office_minio_creds(
    authorized_offices: tuple[OfficeWorkspaceSpec, ...],
    cfg: BrokerConfig,
) -> tuple[str, str]:
    """Return scoped MinIO credentials for the caller's first authorized office with provisioned keys.

    Args:
        authorized_offices: Office workspaces authorized for the caller.
        cfg: Active ``BrokerConfig`` holding provisioned per-office MinIO credentials.

    Returns:
        Tuple ``(access_key, secret_key)``, or ``("", "")`` if no matching office has keys.
    """
    # Index provisioned office credentials once and match in caller authorization order.
    creds_map = {oid: (ak, sk) for oid, ak, sk in cfg.office_minio_creds}
    for spec in authorized_offices:
        if spec.office_id in creds_map:
            return creds_map[spec.office_id]
    # Return empty strings when no office-scoped S3 keys are configured for this user.
    return "", ""


def build_user_container_spec(
    *,
    email: str,
    uid: str,
    authorized_offices: tuple[OfficeWorkspaceSpec, ...],
    cfg: BrokerConfig,
    kind: WorkspaceKind = "ide",
    is_admin: bool = False,
    image_override: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Construct a CIS/NIST-hardened Docker Engine API payload for per-user VSCodium or Tabularis.

    Args:
        email: Verified caller email address for audit labels and workspace environment metadata.
        uid: Collision-resistant user slug used for container naming and volume subpaths.
        authorized_offices: Office workspaces mounted into the container.
        cfg: Active ``BrokerConfig`` supplying images, mounts, quotas, and service endpoints.
        kind: Workspace runtime type (``"ide"`` for VSCodium or ``"tabularis"`` for DBA console).
        is_admin: Whether the caller belongs to an admin OIDC group.
        image_override: Optional candidate image validated strictly against the configured allowlist.

    Returns:
        Tuple ``(container_name, docker_create_payload)``.

    Raises:
        ValueError: If ``image_override`` violates the approved workspace image allowlist.
    """
    # Derive comma-delimited office metadata and cgroup memory/CPU limits shared by both kinds.
    office_ids = ",".join(spec.office_id for spec in authorized_offices)
    minio_prefixes = ",".join(spec.minio_prefix for spec in authorized_offices)
    pg_roles = ",".join(dict.fromkeys(spec.pgbouncer_role for spec in authorized_offices if spec.pgbouncer_role))
    pg_role = pg_roles.split(",", 1)[0] if pg_roles else ""
    # Convert GiB and vCPU quotas into Docker Engine integer byte and NanoCpus units.
    mem_bytes = int(cfg.quotas.max_memory_gb * 1024 * 1024 * 1024)
    nano_cpus = int(cfg.quotas.max_cpu * 1_000_000_000)

    # Branch 1: build hardened per-user Tabularis SQL workbench container spec.
    if kind == "tabularis":
        image = (image_override or cfg.tabularis_image).strip()
        validate_allowed_image(image, cfg.tabularis_image, "eduoss-tabularis")
        container_name = f"eduoss-tabularis-{uid}"
        # Mount BI DuckDB read-only plus private per-user Tabularis data and ML export dirs.
        mounts = [
            _make_mount_entry(cfg.bi_data_mount, None, "/ro-data", read_only=True),
            _make_mount_entry(cfg.users_mount, f"{uid}/tabularis/data", "/data", read_only=False),
            _make_mount_entry(cfg.users_mount, f"{uid}/tabularis/exports", "/exports/ml", read_only=False),
        ]
        # Attach each authorized shared office workspace under `/workspace/offices/<id>`.
        for spec in authorized_offices:
            mounts.append(
                _make_mount_entry(
                    cfg.offices_mount,
                    # Bind only the caller's authorized office subpath.
                    spec.office_id,
                    f"/workspace/offices/{spec.office_id}",
                    read_only=False,
                )
            )
        # Gate high-risk features (direct file access / admin DDL) to admins or explicit override.
        allow_high_risk = is_admin or cfg.analyst_allow_high_risk
        env_pairs: dict[str, str] = {
            "TABULARIS_AUTH": "proxy",
            "TABULARIS_PUBLIC_URL": cfg.tabularis_public_url,
            # Restrict CORS/origin checks to the configured public portal origin.
            "TABULARIS_ALLOWED_ORIGINS": cfg.tabularis_allowed_origins,
            # Enforce trusted proxy CIDR validation and signed proxy-auth headers.
            "TABULARIS_TRUSTED_PROXIES": cfg.tabularis_trusted_proxies,
            "TABULARIS_WEB_PROXY_SECRET": cfg.tabularis_proxy_secret,
            "TABULARIS_SECRET_KEY": cfg.tabularis_secret_key,
            "TABULARIS_ALLOW_HIGH_RISK": "true" if allow_high_risk else "false",
            # Disable runtime plugin auto-downloads to keep containers air-gapped and deterministic.
            "TABULARIS_DISABLE_PLUGIN_AUTO_INSTALL": "true",
            "EDUOSS_WORKSPACE_USER": email.strip().lower(),
            "EDUOSS_WORKSPACE_UID": uid,
            "EDUOSS_WORKSPACE_OFFICES": office_ids,
        }
        # Serve Tabularis web UI under `/dba/` behind Caddy reverse proxy.
        tab_cmd = ["web", "--base-path", "/dba/"]
        if not allow_high_risk:
            # Strict standup analyst Tabularis runs locked in managed-only mode via machine provisioning API.
            env_pairs["TABULARIS_PROVISIONING_TOKEN"] = cfg.tabularis_provisioning_token or secrets.token_urlsafe(32)
            tab_cmd.extend(["--connection-mode", "managed-only"])
        # Return hardened non-root Tabularis payload with read-only rootfs and internal-only networking.
        return container_name, {
            "Image": image,
            "User": f"{_TABULARIS_UID}:{_TABULARIS_UID}",
            # Launch Tabularis with explicit base path and optional managed-only lock flags.
            "Cmd": tab_cmd,
            "Env": [f"{k}={v}" for k, v in env_pairs.items()],
            # Attach EduOSS ownership labels for office-drift detection and auditability.
            "Labels": {
                "eduoss.managed": "true",
                "eduoss.component": "user-workspace",
                "eduoss.kind": "tabularis",
                # Record user identity and exact office ACL snapshot for recreate-on-drift checks.
                "eduoss.uid": uid,
                "eduoss.email": email.strip().lower(),
                "eduoss.offices": office_ids,
            },
            # Enforce CIS/NIST container isolation: drop all caps, read-only rootfs, no-new-privileges.
            "HostConfig": {
                "Mounts": mounts,
                "Privileged": False,
                # Mount root filesystem read-only and drop every Linux kernel capability.
                "ReadonlyRootfs": True,
                "CapDrop": ["ALL"],
                # Prohibit privilege escalation and cap CPU, memory (no swap), and PIDs.
                "CapAdd": [],
                "SecurityOpt": ["no-new-privileges:true"],
                "NanoCpus": nano_cpus,
                "Memory": mem_bytes,
                # Set MemorySwap == Memory to disable swap usage for predictable memory isolation.
                "MemorySwap": mem_bytes,
                "PidsLimit": cfg.quotas.pids_limit,
                # Provide noexec/nosuid `/tmp` tmpfs and disable automatic container restarts.
                "Tmpfs": {
                    "/tmp": "rw,noexec,nosuid,mode=1777",
                },
                "RestartPolicy": {"Name": "no"},
            },
            # Attach exclusively to the internal Compose network with a deterministic DNS alias.
            "NetworkingConfig": {
                "EndpointsConfig": {
                    cfg.internal_network: {
                        # Register container name as its internal DNS alias for reverse proxying.
                        "Aliases": [container_name],
                    }
                }
            },
        }

    # Branch 2: build hardened per-user VSCodium IDE container spec.
    image = (image_override or cfg.vscodium_image).strip()
    validate_allowed_image(image, cfg.vscodium_image, "eduoss-vscodium")
    container_name = f"eduoss-vscodium-{uid}"
    # Mount private projects/scratch/server-state rw and the certified BI DuckDB snapshot ro.
    mounts = [
        _make_mount_entry(cfg.users_mount, f"{uid}/ide/projects", "/home/eduoss/workspace/projects", read_only=False),
        _make_mount_entry(cfg.users_mount, f"{uid}/ide/scratch", "/home/eduoss/workspace/scratch", read_only=False),
        # Persist VSCodium server state across idle container reaps and expose BI DuckDB read-only.
        _make_mount_entry(cfg.users_mount, f"{uid}/ide/.vscodium-server", "/home/eduoss/.vscodium-server", read_only=False),
        _make_mount_entry(cfg.bi_data_mount, None, "/app/data/bi", read_only=True),
    ]
    # Mount Phase 6 statutory reporting code read-only for engineering workspaces when configured.
    if cfg.statutory_reporting_mount is not None:
        mounts.append(
            _make_mount_entry(
                cfg.statutory_reporting_mount,
                # Expose statutory reporting scripts read-only so analysts inspect without mutating code.
                None,
                "/home/eduoss/workspace/statutory_reporting",
                read_only=True,
            )
        )
    # Mount each authorized shared office directory under `/home/eduoss/workspace/offices/<id>`.
    for spec in authorized_offices:
        mounts.append(
            _make_mount_entry(
                cfg.offices_mount,
                # Expose only the office subpath authorized by the caller's OIDC groups.
                spec.office_id,
                f"/home/eduoss/workspace/offices/{spec.office_id}",
                read_only=False,
            )
        )

    # Inject read-only BI path, local Ollama/MLflow/MinIO endpoints, and scoped PgBouncer roles.
    ak, sk = _resolve_office_minio_creds(authorized_offices, cfg)
    env_pairs = {
        "DUCKDB_PATH": "/app/data/bi/university_lakehouse_bi.duckdb",
        "JUPYTER_PATH": "/opt/eduoss-venv/share/jupyter",
        # Keep Jupyter runtime sockets inside writable `/tmp` tmpfs under read-only rootfs.
        "JUPYTER_RUNTIME_DIR": "/tmp/jupyter-runtime",
        # Route IDE AI and experiment tracking strictly to internal platform services.
        "OLLAMA_HOST": cfg.ollama_host,
        "OLLAMA_MODEL": cfg.ollama_model,
        "MLFLOW_TRACKING_URI": cfg.mlflow_tracking_uri,
        "MLFLOW_S3_ENDPOINT_URL": cfg.minio_endpoint,
        # Expose MinIO endpoint, statutory filing bucket, and allowed office prefixes.
        "MINIO_ENDPOINT": cfg.minio_endpoint,
        "MINIO_BUCKET_STATUTORY": cfg.statutory_bucket,
        "MINIO_OFFICE_PREFIXES": minio_prefixes,
        # Expose PgBouncer host/port so workspace SQL clients connect through pooled roles.
        "PGBOUNCER_HOST": cfg.pgbouncer_host,
        "PGBOUNCER_PORT": str(cfg.pgbouncer_port),
        # Propagate role/user/office metadata and disable cloud EC2 IMDS lookups.
        "PGBOUNCER_ROLE": pg_role,
        "PGBOUNCER_ROLES": pg_roles,
        "EDUOSS_WORKSPACE_USER": email.strip().lower(),
        "EDUOSS_WORKSPACE_UID": uid,
        # Surface quota limit and disable AWS IMDS probes inside internal containers.
        "EDUOSS_WORKSPACE_OFFICES": office_ids,
        "EDUOSS_PRIVATE_STORAGE_GB": str(cfg.quotas.private_storage_gb),
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_DEFAULT_REGION": "us-east-1",
    }
    # Inject office-scoped MinIO credentials only when provisioned for an authorized office.
    if ak and sk:
        env_pairs["AWS_ACCESS_KEY_ID"] = ak
        env_pairs["AWS_SECRET_ACCESS_KEY"] = sk

    # Return hardened non-root VSCodium payload with telemetry disabled and /ide base path.
    return container_name, {
        "Image": image,
        "User": f"{_VSCODIUM_UID}:{_VSCODIUM_UID}",
        # Launch VSCodium server bound to port 8080 under `/ide` with telemetry disabled.
        "Cmd": [
            "--host",
            # Listen on container-internal port 8080 behind Caddy + OIDC auth (no extra token).
            "0.0.0.0",
            "--port",
            "8080",
            "--without-connection-token",
            # Disable telemetry and workspace-trust prompts for seamless browser IDE startup.
            "--accept-server-license-terms",
            "--telemetry-level",
            "off",
            "--disable-workspace-trust",
            # Serve under `/ide` and store extensions/data outside the read-only rootfs.
            "--server-base-path",
            "/ide",
            "--extensions-dir",
            "/opt/eduoss-vscodium/extensions",
            # Persist server and user settings inside the user's private mounted home.
            "--server-data-dir",
            "/home/eduoss/.vscodium-server",
            "--user-data-dir",
            "/home/eduoss/.vscodium-server/data",
        ],
        # Serialize environment dictionary into Docker Engine `KEY=VALUE` string list.
        "Env": [f"{k}={v}" for k, v in env_pairs.items()],
        # Label container with user/office provenance so office ACL drift triggers recreation.
        "Labels": {
            "eduoss.managed": "true",
            "eduoss.component": "user-workspace",
            "eduoss.kind": "ide",
            # Track user identity and office ACL set for idle reaping and drift checks.
            "eduoss.uid": uid,
            "eduoss.email": email.strip().lower(),
            "eduoss.offices": office_ids,
        },
        # Apply CIS/NIST hardening, supplementary office GID, and ephemeral tmpfs scratch dirs.
        "HostConfig": {
            "Mounts": mounts,
            "GroupAdd": [str(_OFFICE_SHARED_GID)],
            # Disallow privileged execution and enforce immutable root filesystem.
            "Privileged": False,
            "ReadonlyRootfs": True,
            # Drop all Linux capabilities and prevent setuid/file-cap privilege escalation.
            "CapDrop": ["ALL"],
            "CapAdd": [],
            "SecurityOpt": ["no-new-privileges:true"],
            "NanoCpus": nano_cpus,
            # Enforce memory ceiling without swap and bound fork-bomb PID counts.
            "Memory": mem_bytes,
            "MemorySwap": mem_bytes,
            "PidsLimit": cfg.quotas.pids_limit,
            "Tmpfs": {
                # Provide writable tmpfs mounts for runtime caches while keeping rootfs read-only.
                "/tmp": "rw,noexec,nosuid,mode=1777",
                "/home/eduoss/.local": "rw,nosuid,mode=1777",
                "/home/eduoss/.cache": "rw,nosuid,mode=1777",
                "/home/eduoss/.config": "rw,nosuid,mode=1777",
            },
            # Idle workspaces are reaped and lazily respawned rather than restarted by Docker.
            "RestartPolicy": {"Name": "no"},
        },
        # Isolate container on the internal Compose network with a stable per-user DNS alias.
        "NetworkingConfig": {
            "EndpointsConfig": {
                cfg.internal_network: {
                    # Register deterministic DNS alias so the broker proxies directly by container name.
                    "Aliases": [container_name],
                }
            }
        },
    }


class DockerSocketProxyClient:
    """Least-privilege Docker Engine HTTP client targeting `eduoss_socket_proxy` (`tcp://docker-socket-proxy:2375`)."""

    def __init__(self, docker_host: str, timeout: float = 15.0) -> None:
        """Initialize the HTTP client while forbidding raw Unix Docker socket URIs.

        Args:
            docker_host: ``tcp://`` or ``http(s)://`` URI pointing at ``docker-socket-proxy``.
            timeout: Default per-request HTTP timeout in seconds.

        Raises:
            ValueError: If ``docker_host`` targets ``/var/run/docker.sock`` or an unsupported scheme.
        """
        # Refuse direct Unix socket URIs to enforce least-privilege socket-proxy mediation.
        raw = docker_host.strip()
        if raw.startswith("unix://") or raw.startswith("/var/run/docker.sock"):
            raise ValueError("Direct /var/run/docker.sock access is forbidden; route via tcp://docker-socket-proxy:2375.")
        # Normalize Docker `tcp://` scheme into `http://` for the `requests` HTTP client.
        if raw.startswith("tcp://"):
            raw = "http://" + raw[len("tcp://") :]
        if not raw.startswith(("http://", "https://")):
            raise ValueError(f"Unsupported DOCKER_HOST URI for socket proxy: {docker_host!r}")
        # Reuse a persistent HTTP session across container lifecycle calls.
        self.base_url = raw.rstrip("/")
        self.timeout = timeout
        self._session = requests.Session()

    def inspect_container(self, name: str) -> dict[str, Any] | None:
        """Inspect a container by name; return `None` when not found (404).

        Args:
            name: Docker container name or ID to inspect.

        Returns:
            Parsed Docker Engine container JSON dictionary, or ``None`` on HTTP 404.
        """
        # URL-encode container name and treat 404 as absent rather than an error.
        resp = self._session.get(f"{self.base_url}/containers/{quote(name, safe='')}/json", timeout=self.timeout)
        if resp.status_code == 404:
            return None
        # Raise for proxy/daemon errors and guard against non-object JSON responses.
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else None

    def create_container(self, name: str, spec: dict[str, Any]) -> str:
        """Create a hardened workspace container via the socket proxy and return its container ID.

        Args:
            name: Deterministic container name (e.g. ``eduoss-vscodium-<uid>``).
            spec: Docker Engine ``/containers/create`` JSON payload.

        Returns:
            Created Docker container ID string.

        Raises:
            RuntimeError: If Docker Engine rejects container creation.
        """
        # Post the full hardened HostConfig/NetworkingConfig payload to Docker Engine.
        resp = self._session.post(
            f"{self.base_url}/containers/create",
            params={"name": name},
            # Send full hardened container spec JSON to the socket proxy.
            json=spec,
            timeout=self.timeout,
        )
        # Include HTTP status and daemon body in RuntimeError for operator diagnostics.
        if not resp.ok:
            raise RuntimeError(f"Docker create_container({name}) failed ({resp.status_code}): {resp.text.strip()}")
        return str(resp.json()["Id"])

    def start_container(self, name: str) -> None:
        """Start an existing container (`304 Not Modified` treated as already running).

        Args:
            name: Docker container name or ID to start.

        Raises:
            RuntimeError: If Docker Engine returns a non-2xx/304 status.
        """
        # Treat HTTP 304 idempotently because concurrent requests may race on startup.
        resp = self._session.post(f"{self.base_url}/containers/{quote(name, safe='')}/start", timeout=self.timeout)
        if resp.status_code == 304:
            return
        # Surface unexpected daemon startup failures with HTTP status and message body.
        if not resp.ok:
            raise RuntimeError(f"Docker start_container({name}) failed ({resp.status_code}): {resp.text.strip()}")

    def stop_container(self, name: str, timeout_s: int = 10) -> None:
        """Gracefully stop a running workspace container (`304`/`404` ignored).

        Args:
            name: Docker container name or ID to stop.
            timeout_s: Grace period in seconds before Docker sends SIGKILL.
        """
        # Extend HTTP read timeout past Docker's graceful stop window to avoid premature disconnect.
        resp = self._session.post(
            f"{self.base_url}/containers/{quote(name, safe='')}/stop",
            params={"t": timeout_s},
            timeout=self.timeout + timeout_s,
        )
        # Ignore already-stopped (304) and already-removed (404) containers during reaping.
        if resp.status_code in {304, 404}:
            return
        resp.raise_for_status()

    def remove_container(self, name: str, force: bool = True) -> None:
        """Remove a stopped workspace container (`404` ignored).

        Args:
            name: Docker container name or ID to delete.
            force: Force removal even if still stopping when ``True``.
        """
        # Issue DELETE via the socket proxy and treat HTTP 404 as idempotently removed.
        resp = self._session.delete(
            f"{self.base_url}/containers/{quote(name, safe='')}",
            params={"force": "true" if force else "false"},
            timeout=self.timeout,
        )
        # Ignore 404 responses when a concurrent reaper or restart already removed the container.
        if resp.status_code == 404:
            return
        resp.raise_for_status()

    def get_container_network_bytes(self, name: str) -> int | None:
        """Return total rx+tx network bytes for a running container, or `None` if unavailable.

        Args:
            name: Docker container name or ID whose stats should be sampled.

        Returns:
            Cumulative ``rx_bytes + tx_bytes`` across all attached interfaces, or ``None``.
        """
        # Fetch a single non-streaming stats snapshot so idle reaping detects active WebSockets.
        try:
            resp = self._session.get(
                f"{self.base_url}/containers/{quote(name, safe='')}/stats",
                params={"stream": "false"},
                timeout=3.0,
            )
            # Return None cleanly when stats are unsupported or the container is stopping.
            if resp.status_code != 200:
                return None
            networks = resp.json().get("networks") or {}
            # Guard against unexpected non-mapping `networks` payloads from Docker Engine.
            if not isinstance(networks, dict):
                return None
            # Sum rx and tx byte counters across all network interfaces attached to the container.
            return sum(int(v.get("rx_bytes", 0)) + int(v.get("tx_bytes", 0)) for v in networks.values() if isinstance(v, dict))
        except (requests.RequestException, ValueError, TypeError):
            return None


def resolve_runtime_topology(cfg: BrokerConfig, docker: DockerSocketProxyClient) -> BrokerConfig:
    """Introspect this broker container's live Docker Mounts and internal network from Docker Engine.

    Args:
        cfg: Initial ``BrokerConfig`` parsed from environment variables.
        docker: Socket-proxy client used to inspect the broker's own container metadata.

    Returns:
        Updated ``BrokerConfig`` reflecting live Compose volume/bind mounts, network name, and tag.
    """
    # Inspect the broker's own container by hostname; leave config unchanged outside Docker.
    self_info = docker.inspect_container(socket.gethostname())
    if not self_info:
        return cfg

    # Map live container mount destinations to their Docker Engine mount descriptors.
    mounts_by_dest = {
        str(m.get("Destination") or ""): m
        for m in (self_info.get("Mounts") or [])
        if isinstance(m, dict)
    }

    def _from_dest(dest: Path, fallback: MountSource) -> MountSource:
        """Resolve a live ``MountSource`` by container destination path, falling back if absent.

        Args:
            dest: Container-side mount destination path inside the broker container.
            fallback: Default ``MountSource`` used when no matching mount exists.

        Returns:
            Resolved ``MountSource`` for spawning sibling user containers with matching backing.
        """
        # Look up mount metadata by exact container destination string.
        rec = mounts_by_dest.get(str(dest))
        if not rec:
            return fallback
        # Preserve named-volume vs host-bind semantics so sibling containers share exact storage.
        mtype = str(rec.get("Type") or "")
        if mtype == "volume" and rec.get("Name"):
            return MountSource(mount_type="volume", source=str(rec["Name"]))
        # Mirror host bind path directly when the broker itself was launched with a bind mount.
        if mtype == "bind" and rec.get("Source"):
            return MountSource(mount_type="bind", source=str(rec["Source"]))
        return fallback

    # Discover the Compose-prefixed `data_internal` network name from live NetworkSettings.
    networks = ((self_info.get("NetworkSettings") or {}).get("Networks") or {})
    resolved_net = next(
        (str(n) for n in networks if "data_internal" in str(n)),
        # Fall back to configured internal network name if no matching attachment is found.
        cfg.internal_network,
    )

    # Align legacy default `:0.4.0` image tags with the running broker tag unless explicitly pinned.
    self_image = str(((self_info.get("Config") or {}).get("Image") or "")).strip()
    vsc_img = cfg.vscodium_image
    tab_img = cfg.tabularis_image
    # Only infer the sibling tag when `EDUOSS_IMAGE_TAG` was not explicitly overridden.
    if ":" in self_image and not os.getenv("EDUOSS_IMAGE_TAG", "").strip():
        _, running_tag = self_image.rsplit(":", 1)
        # Keep sibling VSCodium and Tabularis image tags synchronized with the running broker.
        legacy_tags = (":0.4.0", ":0.5.0", ":0.5.0-rc.4", ":0.6.0-rc.1", ":0.6.0-rc.2")
        if ":" in vsc_img and vsc_img.endswith(legacy_tags) and running_tag:
            vsc_img = vsc_img.rsplit(":", 1)[0] + f":{running_tag}"
        # Align Tabularis image tag to the same running broker tag when still on a release default.
        if ":" in tab_img and tab_img.endswith(legacy_tags) and running_tag:
            tab_img = tab_img.rsplit(":", 1)[0] + f":{running_tag}"

    # Rebuild immutable BrokerConfig with introspected network, mounts, and image tags.
    return BrokerConfig(
        docker_host=cfg.docker_host,
        vscodium_image=vsc_img,
        tabularis_image=tab_img,
        # Attach spawned containers to the discovered Compose-prefixed internal network.
        internal_network=resolved_net,
        # Carry broker-side paths alongside freshly resolved host/volume mount descriptors.
        users_root=cfg.users_root,
        offices_root=cfg.offices_root,
        bi_data_root=cfg.bi_data_root,
        users_mount=_from_dest(cfg.users_root, cfg.users_mount),
        # Resolve shared offices and BI snapshot mounts directly from live Compose topology.
        offices_mount=_from_dest(cfg.offices_root, cfg.offices_mount),
        bi_data_mount=_from_dest(cfg.bi_data_root, cfg.bi_data_mount),
        offices=cfg.offices,
        quotas=cfg.quotas,
        # Preserve RBAC group allowlists and internal data-plane endpoints unchanged.
        admin_groups=cfg.admin_groups,
        allowed_ide_groups=cfg.allowed_ide_groups,
        mlflow_tracking_uri=cfg.mlflow_tracking_uri,
        minio_endpoint=cfg.minio_endpoint,
        # Preserve Ollama and PgBouncer connection settings.
        ollama_host=cfg.ollama_host,
        ollama_model=cfg.ollama_model,
        pgbouncer_host=cfg.pgbouncer_host,
        pgbouncer_port=cfg.pgbouncer_port,
        # Preserve OLTP admin and analyst DB credentials.
        postgres_host=cfg.postgres_host,
        postgres_db=cfg.postgres_db,
        postgres_user=cfg.postgres_user,
        postgres_password=cfg.postgres_password,
        # Preserve Tabularis public origin and proxy-auth configuration.
        analyst_db_user=cfg.analyst_db_user,
        analyst_db_password=cfg.analyst_db_password,
        tabularis_public_url=cfg.tabularis_public_url,
        tabularis_allowed_origins=cfg.tabularis_allowed_origins,
        # Preserve trusted proxy CIDRs, secrets, and provisioning bearer token.
        tabularis_trusted_proxies=cfg.tabularis_trusted_proxies,
        tabularis_proxy_secret=cfg.tabularis_proxy_secret,
        tabularis_secret_key=cfg.tabularis_secret_key,
        tabularis_provisioning_token=cfg.tabularis_provisioning_token,
        # Preserve capability flags, office S3 keys, port, and lifecycle timers.
        analyst_allow_high_risk=cfg.analyst_allow_high_risk,
        office_minio_creds=cfg.office_minio_creds,
        workspace_container_port=cfg.workspace_container_port,
        # Keep readiness probe timeout and background idle-reaper interval unchanged.
        container_ready_timeout_s=cfg.container_ready_timeout_s,
        reap_interval_s=cfg.reap_interval_s,
    )


@dataclass
class WorkspaceSession:
    """Tracked runtime metadata for an active per-user workspace container (`ide` or `tabularis`)."""

    key: str
    kind: WorkspaceKind
    uid: str
    email: str
    container_name: str
    office_ids: tuple[str, ...]
    last_active_mono: float
    upstream_host: str
    upstream_port: int = 8080
    last_net_bytes: int | None = None


class WorkspaceManager:
    """Thread-safe lifecycle coordinator for per-user VSCodium & Tabularis spawning, quotas, and reaping."""

    def __init__(
        self,
        cfg: BrokerConfig,
        docker_client: DockerSocketProxyClient | None = None,
        readiness_probe: Any = None,
        tabularis_provisioner: Any = None,
    ) -> None:
        """Initialize the thread-safe workspace lifecycle coordinator.

        Args:
            cfg: Validated ``BrokerConfig`` governing images, mounts, and quotas.
            docker_client: Optional socket-proxy client override for unit tests.
            readiness_probe: Optional HTTP readiness probe callback override.
            tabularis_provisioner: Optional Tabularis connection sync callback override.
        """
        # Bind runtime dependencies and default probes when not injected by tests.
        self.cfg = cfg
        self.docker = docker_client or DockerSocketProxyClient(cfg.docker_host)
        self._readiness_probe = readiness_probe or self._default_readiness_probe
        self._tabularis_provisioner = tabularis_provisioner or self._default_tabularis_provisioner
        # Track active sessions and per-session mutexes to serialize concurrent user spawns.
        self._sessions: dict[str, WorkspaceSession] = {}
        self._lock = threading.Lock()
        self._user_locks: dict[str, threading.Lock] = {}

    def _get_lock(self, key: str) -> threading.Lock:
        """Return or lazily allocate a per-session lock for ``<kind>:<uid>``.

        Args:
            key: Composite session key ``<kind>:<uid>``.

        Returns:
            ``threading.Lock`` dedicated to serializing lifecycle operations for ``key``.
        """
        # Guard lock-table creation under the global manager mutex to prevent double allocation.
        with self._lock:
            lock = self._user_locks.get(key)
            if lock is None:
                # Allocate a dedicated per-user lock so spawns for distinct users run concurrently.
                lock = threading.Lock()
                self._user_locks[key] = lock
            return lock

    def _default_readiness_probe(self, host: str, port: int, timeout_s: float, kind: WorkspaceKind = "ide") -> bool:
        """Poll a newly started workspace container until its HTTP listener responds.

        Args:
            host: Internal Docker DNS alias of the workspace container.
            port: Internal HTTP listening port inside the container.
            timeout_s: Maximum wall-clock seconds to wait before failing readiness.
            kind: Workspace kind (``"ide"`` or ``"tabularis"``) selecting probe path and headers.

        Returns:
            ``True`` once the container responds with an expected status code, else ``False``.
        """
        # Select kind-specific health endpoint and acceptable status codes.
        deadline = time.monotonic() + timeout_s
        if kind == "tabularis":
            pub_host = urlparse(self.cfg.tabularis_public_url).netloc or "localhost"
            url = f"http://{host}:{port}/healthz"
            # Forward public Host header because Tabularis validates Host against PUBLIC_URL.
            hdrs = {"Host": pub_host}
            ok_codes = {200}
        else:
            # VSCodium server returns 200/302/404 once its HTTP server begins accepting requests.
            url = f"http://{host}:{port}/ide/"
            hdrs = {}
            ok_codes = {200, 302, 404}
        # Poll until monotonic deadline expires, ignoring transient connection-refused errors.
        while time.monotonic() < deadline:
            try:
                resp = requests.get(url, headers=hdrs, timeout=1.5, allow_redirects=False)
                if resp.status_code in ok_codes:
                    return True
            # Ignore connection refused / reset while container startup completes.
            except requests.RequestException:
                # Wait briefly before retrying while the container finishes booting.
                pass
            time.sleep(0.35)
        return False

    def _default_tabularis_provisioner(
        self,
        container_name: str,
        email: str,
        is_admin: bool,
        authorized_offices: tuple[OfficeWorkspaceSpec, ...],
    ) -> None:
        """Provision role- and office-scoped database connections inside a user's Tabularis container.

        Args:
            container_name: Internal DNS alias of the user's Tabularis container.
            email: Verified caller email used for proxy-auth header injection.
            is_admin: Whether the caller has admin privileges (enabling OLTP write + BI export).
            authorized_offices: Office workspace specifications determining PgBouncer role labels.

        Raises:
            RuntimeError: If the managed-only Tabularis provisioning API returns an HTTP error.
        """
        # Skip provisioning when proxy-auth shared secret is unconfigured (e.g. minimal local tests).
        if not self.cfg.tabularis_proxy_secret:
            return
        # Admin workspaces receive full OLTP write and BI Parquet export connection specs.
        if is_admin:
            specs = build_tabularis_connection_specs(
                "admin",
                pg_db=self.cfg.postgres_db,
                # Supply admin OLTP credentials alongside analyst fallback settings.
                pg_user=self.cfg.postgres_user,
                # Fall back to standard local dev OLTP password only when env is blank.
                pg_pw=self.cfg.postgres_password or "change_me_local_oltp",
                analyst_user=self.cfg.analyst_db_user,
                analyst_pw=self.cfg.analyst_db_password or "test_analyst_pw",
                capabilities=TabularisCapabilities(allow_oltp_write=True, allow_bi_parquet_export=True),
            )
            # Synchronize admin connections via signed proxy-authenticated API requests.
            sync_tabularis_instance(
                f"http://{container_name}:8080",
                email,
                specs,
                # Pass public URL and proxy shared secret so Tabularis accepts the sync call.
                base_url=self.cfg.tabularis_public_url,
                proxy_secret=self.cfg.tabularis_proxy_secret,
            )
            return

        # High-risk analyst mode permits read-only OLTP plus BI DuckDB Parquet exports.
        if self.cfg.analyst_allow_high_risk:
            specs = build_tabularis_connection_specs(
                "analyst",
                pg_db=self.cfg.postgres_db,
                # Bind read-only analyst PgBouncer role while enabling BI export queries.
                analyst_user=self.cfg.analyst_db_user,
                # Use read-only analyst DB credentials with BI export capability enabled.
                analyst_pw=self.cfg.analyst_db_password or "test_analyst_pw",
                capabilities=TabularisCapabilities(allow_oltp_write=False, allow_bi_parquet_export=True),
            )
            # Annotate the primary OLTP connection label with the caller's authorized office roles.
            office_roles = [o.pgbouncer_role for o in authorized_offices if o.pgbouncer_role]
            if office_roles:
                specs[0]["name"] = f"EduOSS OLTP — {', '.join(dict.fromkeys(office_roles))} (PgBouncer)"
            # Push analyst specs via the standard proxy-authenticated sync endpoint.
            sync_tabularis_instance(
                f"http://{container_name}:8080",
                email,
                specs,
                # Pass public origin and signed proxy-auth secret to the container API.
                base_url=self.cfg.tabularis_public_url,
                proxy_secret=self.cfg.tabularis_proxy_secret,
            )
            return

        # Strict standup managed-only mode: omit file-based DuckDB (requires local-admin) and provision PgBouncer only.
        specs = build_tabularis_connection_specs(
            "analyst",
            pg_db=self.cfg.postgres_db,
            analyst_user=self.cfg.analyst_db_user,
            # Restrict analyst connections to read-only PgBouncer without filesystem access.
            analyst_pw=self.cfg.analyst_db_password or "test_analyst_pw",
            capabilities=TabularisCapabilities(allow_oltp_write=False, allow_bi_parquet_export=False),
        )
        # Reflect caller's office PgBouncer roles in the managed connection display name.
        office_roles = [o.pgbouncer_role for o in authorized_offices if o.pgbouncer_role]
        if office_roles:
            specs[0]["name"] = f"EduOSS OLTP — {', '.join(dict.fromkeys(office_roles))} (PgBouncer)"

        # Authenticate against Tabularis's machine provisioning endpoint with bearer token + Host.
        pub_host = urlparse(self.cfg.tabularis_public_url).netloc or "localhost"
        prov_headers = {
            "Host": pub_host,
            "Authorization": f"Bearer {self.cfg.tabularis_provisioning_token}",
        }
        # Upsert each managed connection idempotently by sanitized external reference slug.
        for spec in specs:
            params = dict(spec.get("params") or {})
            driver = str(params.get("driver") or "")
            ext_ref = re.sub(r"[^A-Za-z0-9_-]+", "-", str(spec["name"]).lower()).strip("-")[:96] or driver
            # Filter connection parameters to the exact subset accepted by the provisioning API.
            prov_params: dict[str, Any] = {"driver": driver}
            for k in ("host", "port", "database", "username", "password", "read_only"):
                if k in params and params[k] is not None:
                    prov_params[k] = params[k]
            # Send PUT request to create or update the locked managed connection.
            resp = requests.put(
                f"http://{container_name}:8080/api/v1/provisioning/connections/{ext_ref}",
                headers=prov_headers,
                # Send display name and sanitized connection params with a bounded 10s timeout.
                json={"name": spec["name"], "params": prov_params},
                timeout=10,
            )
            # Fail workspace startup if managed connection provisioning does not succeed.
            if not resp.ok:
                raise RuntimeError(
                    f"Tabularis provisioning failed ({resp.status_code}) for {ext_ref}: {resp.text.strip()}"
                )

    def ensure_workspace(
        self,
        *,
        email: str,
        groups: tuple[str, ...],
        kind: WorkspaceKind = "ide",
        now_mono: float | None = None,
    ) -> WorkspaceSession:
        """Authorize caller, check quotas, provision dirs, lazily spawn container, and return session.

        Args:
            email: Verified caller email from ``X-Auth-Request-Email``.
            groups: Normalized OIDC group tokens from ``X-Auth-Request-Groups``.
            kind: Workspace runtime type (``"ide"`` or ``"tabularis"``).
            now_mono: Optional monotonic timestamp override for deterministic tests.

        Returns:
            Active ``WorkspaceSession`` ready to receive proxied HTTP/WebSocket traffic.

        Raises:
            PermissionError: If the caller lacks admin, IR analyst, or office group authorization.
            OverflowError: If the user's private directory exceeds ``quotas.private_storage_gb``.
            RuntimeError: If container startup or readiness probing fails.
        """
        # Enforce RBAC authorization before touching disk or Docker Engine.
        allowed, offices = is_user_authorized_for_ide(email, groups, self.cfg)
        if not allowed:
            raise PermissionError("Forbidden: Admin, IR Analyst, or authorized Office group required.")

        # Compute deterministic session key and role flags outside the per-user lock.
        uid = derive_user_slug(email)
        sess_key = f"{kind}:{uid}"
        now = time.monotonic() if now_mono is None else now_mono
        # Capture ordered authorized office IDs and admin boolean for container spec labels.
        office_ids = tuple(o.office_id for o in offices)
        is_admin = bool({g.lower() for g in groups} & self.cfg.admin_groups)

        # Serialize directory setup, quota enforcement, and Docker lifecycle per `(kind, uid)`.
        with self._get_lock(sess_key):
            user_dir, _ = ensure_user_and_office_dirs(uid, offices, self.cfg.users_root, self.cfg.offices_root)
            used_bytes = compute_dir_usage_bytes(user_dir)
            quota_bytes = int(self.cfg.quotas.private_storage_gb * 1024 * 1024 * 1024)
            # Refuse launch with HTTP 507 upstream when private workspace storage exceeds quota.
            if used_bytes > quota_bytes:
                raise OverflowError(
                    f"Private workspace storage quota exceeded ({used_bytes} > {quota_bytes} bytes)."
                )

            # Construct hardened container spec matching the caller's live authorized office set.
            container_name, spec = build_user_container_spec(
                email=email,
                uid=uid,
                authorized_offices=offices,
                # Pass active broker config plus workspace kind and admin capability flag.
                cfg=self.cfg,
                # Propagate workspace kind and admin status into env/mount policy.
                kind=kind,
                is_admin=is_admin,
            )

            # Inspect any existing container to determine running state and previously mounted offices.
            existing = self.docker.inspect_container(container_name)
            existing_offices = ""
            running = False
            if existing is not None:
                # Extract running boolean and `eduoss.offices` label safely from Docker inspect JSON.
                state = existing.get("State") or {}
                running = bool(state.get("Running", False))
                labels = (existing.get("Config") or {}).get("Labels") or {}
                existing_offices = str(labels.get("eduoss.offices", ""))

            # Recreate container if caller's authorized office group set changed since last spawn.
            if existing is not None and existing_offices != ",".join(office_ids):
                self.docker.stop_container(container_name)
                self.docker.remove_container(container_name, force=True)
                # Reset local flags so the branch below creates a fresh container with updated mounts.
                existing = None
                running = False

            # Lazily create or resume the container and emit structured audit logs.
            spawned_or_resumed = False
            if existing is None:
                self.docker.create_container(container_name, spec)
                self.docker.start_container(container_name)
                # Mark container newly spawned so Tabularis connections are provisioned below.
                spawned_or_resumed = True
                # Record container creation with caller slug and mounted office IDs.
                log_event(
                    LOGGER,
                    logging.INFO,
                    "Spawned per-user workspace container",
                    # Tag log event with workspace kind (`ide` or `tabularis`) and user metadata.
                    kind=kind,
                    # Emit non-secret workspace metadata for audit trails.
                    uid=uid,
                    container=container_name,
                    offices=list(office_ids),
                )
            elif not running:
                # Resume a previously stopped container whose office ACL labels still match.
                self.docker.start_container(container_name)
                spawned_or_resumed = True
                log_event(LOGGER, logging.INFO, "Resumed stopped workspace container", kind=kind, uid=uid, container=container_name)

            # Support both 4-arg (with `kind`) and legacy 3-arg test readiness probe callbacks.
            try:
                ready = bool(self._readiness_probe(container_name, self.cfg.workspace_container_port, self.cfg.container_ready_timeout_s, kind))
            except TypeError:
                ready = bool(self._readiness_probe(container_name, self.cfg.workspace_container_port, self.cfg.container_ready_timeout_s))
            # Abort proxy handoff if the container fails to become HTTP-ready before timeout.
            if not ready:
                raise RuntimeError(f"Workspace container {container_name} failed readiness check within timeout.")

            # Sync Tabularis DB connections on first registration or whenever the container restarted.
            if kind == "tabularis" and (spawned_or_resumed or sess_key not in self._sessions):
                self._tabularis_provisioner(container_name, email.strip().lower(), is_admin, offices)

            # Record active session metadata under the manager lock for idle-reaper tracking.
            session = WorkspaceSession(
                key=sess_key,
                kind=kind,
                uid=uid,
                # Store normalized caller email alongside container name and authorized offices.
                email=email.strip().lower(),
                # Store container DNS alias and internal upstream port for reverse proxying.
                container_name=container_name,
                office_ids=office_ids,
                last_active_mono=now,
                # Route upstream traffic to the container's internal Docker DNS alias and port.
                upstream_host=container_name,
                upstream_port=self.cfg.workspace_container_port,
            )
            # Publish updated session atomically to the shared active-session map.
            with self._lock:
                self._sessions[sess_key] = session
            return session

    def touch_workspace(self, sess_key: str, now_mono: float | None = None) -> None:
        """Update last-activity timestamp for an active workspace (`<kind>:<uid>`).

        Args:
            sess_key: Composite session key ``<kind>:<uid>``.
            now_mono: Optional monotonic timestamp override for deterministic tests.
        """
        # Refresh last-active timestamp under lock so active proxy traffic postpones reaping.
        now = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            sess = self._sessions.get(sess_key)
            # Only update sessions that have not already been evicted by the idle reaper.
            if sess is not None:
                sess.last_active_mono = now

    def active_count(self) -> int:
        """Return count of currently tracked active user workspaces."""
        with self._lock:
            return len(self._sessions)

    def reap_idle_workspaces(self, now_mono: float | None = None) -> list[str]:
        """Stop and remove workspaces idle past `quotas.idle_timeout_minutes` while preserving disk state.

        Args:
            now_mono: Optional monotonic timestamp override for deterministic tests.

        Returns:
            List of reaped Docker container names.
        """
        # Snapshot current sessions under lock so slow Docker stats calls never block requests.
        now = time.monotonic() if now_mono is None else now_mono
        idle_limit_s = float(self.cfg.quotas.idle_timeout_minutes) * 60.0
        with self._lock:
            sessions_snapshot = list(self._sessions.values())

        # Refresh activity when Caddy-proxied long-lived WebSocket containers show live network I/O.
        net_fetcher = getattr(self.docker, "get_container_network_bytes", None)
        if callable(net_fetcher):
            for sess in sessions_snapshot:
                # Sample current rx+tx byte counter outside the global manager lock.
                cur_bytes = net_fetcher(sess.container_name)
                if isinstance(cur_bytes, int):
                    # Compare against prior byte watermark; strictly increasing traffic resets idle clock.
                    with self._lock:
                        live = self._sessions.get(sess.key)
                        if live is not None:
                            # Advance `last_active_mono` only when new bytes flowed since the last sweep.
                            if live.last_net_bytes is not None and cur_bytes > live.last_net_bytes:
                                live.last_active_mono = now
                            live.last_net_bytes = cur_bytes

        # Identify sessions whose inactivity meets or exceeds the configured idle ceiling.
        candidates: list[WorkspaceSession] = []
        with self._lock:
            for sess in self._sessions.values():
                # Collect idle candidates first so Docker stop/remove calls happen without `_lock`.
                if (now - sess.last_active_mono) >= idle_limit_s:
                    candidates.append(sess)

        # Re-verify idleness under each session's lock before stopping/removing to avoid races.
        reaped: list[str] = []
        for sess in candidates:
            with self._get_lock(sess.key):
                # Re-check `last_active_mono` after acquiring the per-user lock to prevent TOCTOU eviction.
                with self._lock:
                    cur = self._sessions.get(sess.key)
                    # Skip if a request touched or removed this session while waiting for the lock.
                    if cur is None or (now - cur.last_active_mono) < idle_limit_s:
                        continue
                # Stop and remove the ephemeral container while leaving mounted volumes intact.
                self.docker.stop_container(sess.container_name)
                self.docker.remove_container(sess.container_name, force=True)
                with self._lock:
                    self._sessions.pop(sess.key, None)
                # Record container name and emit structured audit log for the reaped workspace.
                reaped.append(sess.container_name)
                log_event(
                    LOGGER,
                    logging.INFO,
                    # Emit structured reaper event with kind, user slug, and removed container name.
                    "Reaped idle workspace container",
                    # Include workspace kind, user slug, and container name in audit output.
                    kind=sess.kind,
                    uid=sess.uid,
                    container=sess.container_name,
                )
        return reaped


def _tunnel_bidirectional_sockets(client_sock: socket.socket, upstream_sock: socket.socket) -> None:
    """Bidirectionally proxy raw TCP bytes for upgraded WebSocket connections until either peer closes.

    Args:
        client_sock: Downstream client TCP socket accepted by the broker HTTP server.
        upstream_sock: Upstream workspace container TCP socket connected over Docker DNS.
    """
    # Register both sockets with DefaultSelector to multiplex full-duplex WebSocket frames.
    sel = selectors.DefaultSelector()
    sel.register(client_sock, selectors.EVENT_READ, upstream_sock)
    sel.register(upstream_sock, selectors.EVENT_READ, client_sock)
    try:
        while True:
            # Poll with a finite timeout so signals/teardown stay responsive during quiet periods.
            events = sel.select(timeout=30.0)
            if not events:
                continue
            for key, _ in events:
                # Forward each readable 64 KiB chunk directly to its paired peer socket.
                src = key.fileobj
                dst = key.data
                assert isinstance(src, socket.socket) and isinstance(dst, socket.socket)
                chunk = src.recv(65536)
                # EOF on either peer terminates the bidirectional tunnel cleanly.
                if not chunk:
                    return
                dst.sendall(chunk)
    except OSError:
        # Treat peer resets and broken pipes as normal tunnel termination.
        return
    finally:
        sel.close()


_sanitize_header_pair = sanitize_header_pair
_sanitize_request_target = sanitize_request_target


class WorkspaceBrokerHandler(BaseHTTPRequestHandler):
    """Authenticated HTTP + WebSocket reverse proxy handler for per-user VSCodium (`ide`) or Tabularis (`tabularis`)."""

    protocol_version = "HTTP/1.1"
    manager: WorkspaceManager
    workspace_kind: WorkspaceKind = "ide"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — stdlib BaseHTTPRequestHandler signature
        """Route stdlib HTTP request access logs through the structured broker debug logger."""
        LOGGER.debug(format, *args)

    def _send_json(self, payload: dict[str, object], status: int = HTTPStatus.OK) -> None:
        """Serialize ``payload`` as UTF-8 JSON with ``Cache-Control: no-store``.

        Args:
            payload: JSON-serializable response body dictionary.
            status: HTTP status code (defaults to ``200 OK``).
        """
        # Encode JSON payload and emit explicit Content-Length for HTTP/1.1 keep-alive safety.
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        # Disallow caching of broker control-plane and error responses.
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authenticate(self) -> tuple[str, tuple[str, ...]] | None:
        """Extract and validate verified OIDC identity headers injected by Caddy/oauth2-proxy.

        Returns:
            Tuple ``(normalized_email, normalized_groups)``, or ``None`` after sending 401.
        """
        # Require a syntactically valid email asserted by the upstream OIDC auth proxy.
        email = self.headers.get("X-Auth-Request-Email", "").strip().lower()
        if not email or "@" not in email:
            self._send_json({"error": "Missing verified X-Auth-Request-Email identity header."}, HTTPStatus.UNAUTHORIZED)
            return None
        # Parse caller OIDC group memberships for office and IDE authorization checks.
        groups = parse_groups_header(self.headers.get("X-Auth-Request-Groups", ""))
        return email, groups

    def _is_websocket_upgrade(self) -> bool:
        return self.headers.get("Upgrade", "").strip().lower() == "websocket"

    def _proxy_websocket(self, session: WorkspaceSession) -> None:
        """Forward a sanitized HTTP/1.1 WebSocket upgrade handshake and tunnel raw frames.

        Args:
            session: Active ``WorkspaceSession`` identifying the upstream container host/port.
        """
        # Validate request method/target against CRLF injection before opening upstream TCP socket.
        method, path = sanitize_request_target(self.command, self.path)
        upstream = socket.create_connection((session.upstream_host, session.upstream_port), timeout=10.0)
        try:
            # Reconstruct the upgrade request line and sanitize every forwarded header pair.
            req_lines = [f"{method} {path} HTTP/1.1"]
            for k, v in self.headers.items():
                pair = sanitize_header_pair(k, v)
                # Drop invalid or control-character headers rather than forwarding them upstream.
                if pair is None:
                    continue
                # Rewrite Host for VSCodium while preserving Caddy's public Host for Tabularis.
                hk, hv = pair
                if hk.lower() == "host" and self.workspace_kind != "tabularis":
                    req_lines.append(f"Host: {session.upstream_host}:{session.upstream_port}")
                else:
                    req_lines.append(f"{hk}: {hv}")
            # Send the HTTP/1.1 upgrade preamble and switch both sockets into blocking tunnel mode.
            raw_req = ("\r\n".join(req_lines) + "\r\n\r\n").encode("latin-1")
            upstream.sendall(raw_req)
            upstream.settimeout(None)
            # Disable read timeouts before handing both sockets to the full-duplex tunnel.
            self.connection.settimeout(None)
            _tunnel_bidirectional_sockets(self.connection, upstream)
        finally:
            # Close upstream socket and record activity timestamp when the WebSocket closes.
            upstream.close()
            self.manager.touch_workspace(session.key)

    def _proxy_http(self, session: WorkspaceSession) -> None:
        """Reverse-proxy a standard HTTP request to the user's workspace container.

        Args:
            session: Active ``WorkspaceSession`` identifying the upstream container host/port.
        """
        # Reject malformed request targets or control characters before proxying upstream.
        try:
            method, path = sanitize_request_target(self.command, self.path)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        # Parse Content-Length strictly and cap request body size to prevent memory exhaustion.
        raw_cl = self.headers.get("Content-Length", "0") or "0"
        try:
            content_len = int(raw_cl)
        # Reject non-integer Content-Length headers with HTTP 400 Bad Request.
        except ValueError:
            self._send_json({"error": "Invalid Content-Length header."}, HTTPStatus.BAD_REQUEST)
            return
        # Enforce `_MAX_PROXY_BODY_BYTES` ceiling before reading the client payload into memory.
        if content_len < 0 or content_len > _MAX_PROXY_BODY_BYTES:
            self._send_json({"error": "Request entity too large."}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        body = self.rfile.read(content_len) if content_len > 0 else None

        # Strip RFC 9110 hop-by-hop headers and sanitize all remaining forwarded request headers.
        req_hop_headers = parse_connection_hop_headers(list(self.headers.items()))
        fwd_headers: dict[str, str] = {}
        for k, v in self.headers.items():
            pair = sanitize_header_pair(k, v)
            # Skip headers rejected by CR/LF/NUL sanitization.
            if pair is None:
                continue
            # Drop hop-by-hop headers listed in `Connection` before forwarding upstream.
            hk, hv = pair
            kl = hk.lower()
            if kl in req_hop_headers:
                continue
            # Tabularis checks Host/Origin strictly against TABULARIS_PUBLIC_URL; preserve them as forwarded by Caddy.
            if kl == "host" and self.workspace_kind != "tabularis":
                continue
            fwd_headers[hk] = hv

        # Forward the sanitized HTTP request to the user's container over the internal network.
        conn = http.client.HTTPConnection(session.upstream_host, session.upstream_port, timeout=30.0)
        try:
            conn.request(method, path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
            resp_body = resp.read()
            # Parse upstream response headers and sanitize the HTTP status reason phrase.
            resp_headers = resp.getheaders()
            resp_hop_headers = parse_connection_hop_headers(resp_headers)
            safe_reason = sanitize_header_value(str(resp.reason or ""))
            self.send_response(resp.status, safe_reason)
            # Filter response headers strictly through the safe proxy allowlist and drop CR/LF/NUL.
            for k, v in resp_headers:
                kl = k.strip().lower()
                if kl in resp_hop_headers or kl == "content-length":
                    continue
                # Emit only canonical allowlisted headers to prevent response-splitting/header leaks.
                canonical_name = ALLOWED_PROXY_RESPONSE_HEADERS.get(kl)
                if canonical_name is None:
                    continue
                # Drop any upstream header value containing raw CR, LF, or NUL bytes.
                if "\r" in v or "\n" in v or "\x00" in v:
                    continue
                # Normalize and emit each safe response header before writing the body.
                safe_val = v.replace("\r", "").replace("\n", "").replace("\x00", "")
                self.send_header(canonical_name, safe_val)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            # Omit response payload for HEAD requests per HTTP/1.1 semantics.
            if method != "HEAD":
                self.wfile.write(resp_body)
        finally:
            conn.close()
            self.manager.touch_workspace(session.key)

    def _dispatch(self) -> None:
        """Route health probes, broker control APIs, and authenticated workspace proxy requests."""
        # Serve unauthenticated `/healthz` for Docker healthchecks without touching user containers.
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/healthz":
            # Report broker kind and currently tracked workspace count in JSON health payload.
            self._send_json(
                {
                    "status": "ok",
                    # Identify listener type (`ide` vs `tabularis`) and live workspace count.
                    "kind": self.workspace_kind,
                    "active_workspaces": self.manager.active_count(),
                }
            )
            return

        # All non-health endpoints require verified OIDC email + group headers from Caddy/oauth2-proxy.
        auth = self._authenticate()
        if auth is None:
            return
        email, groups = auth

        # Caddy `forward_auth` / resolver endpoint returning `X-Eduoss-Workspace-Upstream`.
        if clean_path == "/api/workspaces/resolve":
            qs = parse_qs(urlparse(self.path).query)
            req_kind = (qs.get("kind") or [self.workspace_kind])[0].strip().lower()
            # Validate workspace kind, verified email, and OIDC groups via `WorkspaceResolveQuery`.
            try:
                resolved_req = WorkspaceResolveQuery.model_validate(
                    {"kind": req_kind, "email": email, "groups": groups}
                )
            # Reject invalid workspace kind or malformed identity assertions with HTTP 400.
            except ValidationError as exc:
                self._send_json({"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
                return
            # Lazily spawn or resume the target workspace and map exceptions to HTTP status codes.
            try:
                session = self.manager.ensure_workspace(
                    email=resolved_req.email,
                    groups=resolved_req.groups,
                    kind=resolved_req.kind,
                )
            # Map unauthorized group/role assertions to HTTP 403 Forbidden.
            except PermissionError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                return
            # Map private-storage quota exhaustion to HTTP 507 Insufficient Storage.
            except OverflowError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.INSUFFICIENT_STORAGE)
                return
            except (RuntimeError, ValueError, requests.RequestException) as exc:
                # Log spawn failure details and surface HTTP 502 Bad Gateway to the caller.
                log_event(LOGGER, logging.ERROR, "Workspace resolve failed", kind=resolved_req.kind, email=email, error=str(exc))
                self._send_json({"error": f"Workspace unavailable: {exc}"}, HTTPStatus.BAD_GATEWAY)
                return

            # Emit upstream `host:port` both as JSON and as a sanitized response header for Caddy.
            upstream_addr = sanitize_header_value(f"{session.upstream_host}:{session.upstream_port}")
            body = json.dumps({"upstream": upstream_addr, "kind": resolved_req.kind, "uid": session.uid}).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            # Emit explicit length, no-store cache policy, and upstream target header.
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Eduoss-Workspace-Upstream", upstream_addr)
            self.end_headers()
            # Suppress response body for HEAD probes.
            if self.command != "HEAD":
                self.wfile.write(body)
            return

        # Self-service metadata endpoint exposing the caller's authorized offices and quota usage.
        if clean_path == "/api/workspaces/me":
            allowed, offices = is_user_authorized_for_ide(email, groups, self.manager.cfg)
            if not allowed:
                # Return HTTP 403 when the authenticated user lacks IDE/office entitlements.
                self._send_json({"error": "Forbidden: Admin, IR Analyst, or authorized Office group required."}, HTTPStatus.FORBIDDEN)
                return
            # Compute live disk usage for the caller's private home and authorized shared offices.
            uid = derive_user_slug(email)
            user_dir = self.manager.cfg.users_root / uid
            used_bytes = compute_dir_usage_bytes(user_dir)
            # Tally per-office directory bytes only for offices authorized for this caller.
            office_usage = {
                o.office_id: compute_dir_usage_bytes(self.manager.cfg.offices_root / o.office_id)
                for o in offices
            }
            # Return non-sensitive container names, office ACLs, quotas, and byte usage totals.
            self._send_json(
                {
                    "uid": uid,
                    "email": email,
                    "ide_container": f"eduoss-vscodium-{uid}",
                    # Include Tabularis container name, office definitions, and active resource quotas.
                    "tabularis_container": f"eduoss-tabularis-{uid}",
                    "authorized_offices": [o.model_dump() for o in offices],
                    "quotas": self.manager.cfg.quotas.model_dump(),
                    # Include live private and shared office byte counts for UI quota meters.
                    "private_used_bytes": used_bytes,
                    "office_used_bytes": office_usage,
                }
            )
            return

        # Ensure the caller's per-user workspace container is running before proxying traffic.
        try:
            session = self.manager.ensure_workspace(email=email, groups=groups, kind=self.workspace_kind)
        except PermissionError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
            return
        # Return HTTP 507 on storage quota exceeded and HTTP 502 on runtime spawn failures.
        except OverflowError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.INSUFFICIENT_STORAGE)
            return
        # Log unexpected Docker/network errors and return HTTP 502 Bad Gateway.
        except (RuntimeError, ValueError, requests.RequestException) as exc:
            log_event(LOGGER, logging.ERROR, "Workspace spawn failed", kind=self.workspace_kind, email=email, error=str(exc))
            self._send_json({"error": f"Workspace unavailable: {exc}"}, HTTPStatus.BAD_GATEWAY)
            return

        # Dispatch upgraded WebSocket streams separately from standard request/response HTTP traffic.
        if self._is_websocket_upgrade():
            self._proxy_websocket(session)
        else:
            self._proxy_http(session)

    do_GET = _dispatch
    do_POST = _dispatch
    do_PUT = _dispatch
    do_PATCH = _dispatch
    do_DELETE = _dispatch
    do_HEAD = _dispatch
    do_OPTIONS = _dispatch


def create_broker_server(
    host: str,
    port: int,
    manager: WorkspaceManager,
    workspace_kind: WorkspaceKind = "ide",
) -> ThreadingHTTPServer:
    """Create a configured threaded HTTP/WebSocket broker server bound to `(host, port)`.

    Args:
        host: Local interface address to bind (e.g. ``127.0.0.1`` or ``0.0.0.0``).
        port: TCP listening port (``8090`` for IDE or ``8091`` for Tabularis).
        manager: Shared ``WorkspaceManager`` coordinating container lifecycles.
        workspace_kind: Default workspace runtime served by this listener.

    Returns:
        Configured ``ThreadingHTTPServer`` instance ready for ``serve_forever()``.
    """

    class _BoundHandler(WorkspaceBrokerHandler):
        """Request handler subclass bound to a specific ``WorkspaceManager`` and workspace kind."""

        pass

    # Attach shared manager and listener kind to the dynamically created handler subclass.
    _BoundHandler.manager = manager
    _BoundHandler.workspace_kind = workspace_kind
    return ThreadingHTTPServer((host, port), _BoundHandler)


def main() -> int:
    """Run dual IDE (:8090) + Tabularis (:8091) Workspace Broker listeners and idle reaper.

    Returns:
        Process exit code ``0`` after clean signal-driven shutdown.
    """
    # Load config from env, introspect live Docker mounts/network, and initialize workspace manager.
    raw_cfg = BrokerConfig.from_env()
    docker = DockerSocketProxyClient(raw_cfg.docker_host)
    cfg = resolve_runtime_topology(raw_cfg, docker)
    manager = WorkspaceManager(cfg, docker_client=docker)

    # Bind separate threaded listeners for VSCodium (`/ide/*`) and Tabularis (`/dba/*`).
    host = os.getenv("WORKSPACE_BROKER_HOST", "127.0.0.1")
    ide_port = int(os.getenv("WORKSPACE_BROKER_PORT", "8090"))
    tab_port = int(os.getenv("WORKSPACE_BROKER_TABULARIS_PORT", "8091"))
    # Create dedicated HTTP/WebSocket servers sharing the single thread-safe WorkspaceManager.
    ide_server = create_broker_server(host, ide_port, manager, workspace_kind="ide")
    tab_server = create_broker_server(host, tab_port, manager, workspace_kind="tabularis")

    # Coordinate background reaper and HTTP listener shutdown via a shared Event.
    stop_event = threading.Event()

    def _reaper_loop() -> None:
        """Periodically reap idle user workspace containers until ``stop_event`` is signaled."""
        # Wake every `reap_interval_s` seconds and swallow transient Docker proxy faults.
        while not stop_event.wait(timeout=cfg.reap_interval_s):
            try:
                manager.reap_idle_workspaces()
            except Exception as exc:  # noqa: BLE001 — background reaper must stay alive across transient proxy errors
                log_event(LOGGER, logging.WARNING, "Idle workspace reaper error", error=str(exc))

    # Start daemon reaper thread and register SIGINT/SIGTERM handlers for graceful teardown.
    threading.Thread(target=_reaper_loop, name="workspace-reaper", daemon=True).start()

    def _handle_signal(_sig: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    # Launch both reverse-proxy HTTP servers as daemon threads and log resolved topology.
    threading.Thread(target=ide_server.serve_forever, name="broker-ide-http", daemon=True).start()
    threading.Thread(target=tab_server.serve_forever, name="broker-tabularis-http", daemon=True).start()
    # Emit startup telemetry summarizing bound listeners, internal network, and mount backing.
    log_event(
        LOGGER,
        logging.INFO,
        "Workspace Broker started",
        # Emit bound ports, internal network, and resolved storage mounts for startup verification.
        host=host,
        ide_port=ide_port,
        tabularis_port=tab_port,
        network=cfg.internal_network,
        # Record active mount backing types (volume vs bind) for operator diagnostics.
        users_mount=f"{cfg.users_mount.mount_type}:{cfg.users_mount.source}",
        bi_mount=f"{cfg.bi_data_mount.mount_type}:{cfg.bi_data_mount.source}",
    )
    # Block until SIGINT/SIGTERM sets `stop_event`, then cleanly close both listeners.
    stop_event.wait()
    log_event(LOGGER, logging.INFO, "Workspace Broker shutting down")
    ide_server.shutdown()
    ide_server.server_close()
    # Close the Tabularis proxy socket after the IDE listener has drained.
    tab_server.shutdown()
    tab_server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
