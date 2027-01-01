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
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, quote, urlparse

import requests
from eduoss.core.clients import get_http_session
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]

from eduoss.contracts.api import WorkspaceResolveQuery, format_validation_error
from eduoss.ops.provisioners import (
    TabularisCapabilities,
    build_tabularis_connection_specs,
    sync_tabularis_instance,
)
from eduoss.core.http_security import (
    ALLOWED_PROXY_RESPONSE_HEADERS,
    parse_connection_hop_headers,
    sanitize_header_pair,
    sanitize_header_value,
    sanitize_request_target,
)
from eduoss.contracts.provision import OfficeWorkspaceSpec, UserQuotaConfig
from eduoss.core.env import DEFAULT_EMBED_MODEL, is_ai_enabled, resolve_schema_discovery_mode, DEFAULT_GEMMA_GPU_MODEL
from eduoss.core.secrets import get_secret
from eduoss.core.logging import get_logger, log_event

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
    ollama_model: str = DEFAULT_GEMMA_GPU_MODEL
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
        """Build a validated `BrokerConfig` from container environment variables."""
        raw_offices = os.getenv("EDUOSS_OFFICES_JSON", "[]").strip() or "[]"
        parsed_offices = json.loads(raw_offices)
        if not isinstance(parsed_offices, list):
            raise ValueError("EDUOSS_OFFICES_JSON must be a JSON array.")
        offices = tuple(OfficeWorkspaceSpec.model_validate(item) for item in parsed_offices)

        quotas = UserQuotaConfig(
            max_cpu=float(os.getenv("EDUOSS_USER_MAX_CPU", "2.0")),
            max_memory_gb=float(os.getenv("EDUOSS_USER_MAX_MEMORY_GB", "2.0")),
            pids_limit=int(os.getenv("EDUOSS_USER_PIDS_LIMIT", "256")),
            private_storage_gb=float(os.getenv("EDUOSS_USER_PRIVATE_STORAGE_GB", "10.0")),
            idle_timeout_minutes=int(os.getenv("EDUOSS_USER_IDLE_TIMEOUT_MINUTES", "45")),
        )
        registry = os.getenv("EDUOSS_IMAGE_REGISTRY", "ghcr.io/division-labs").strip().rstrip("/")
        tag = os.getenv("EDUOSS_IMAGE_TAG", "0.6.0").strip() or "0.6.0"
        default_vsc_img = f"{registry}/eduoss-vscodium:{tag}"
        default_tab_img = f"{registry}/eduoss-tabularis:{tag}"

        admin_groups = frozenset(
            g.strip().lower()
            for g in os.getenv("EDUOSS_ADMIN_GROUPS", "eduoss-admin").split(",")
            if g.strip()
        ) or _DEFAULT_ADMIN_GROUPS
        allowed_ide_groups = frozenset(
            g.strip().lower()
            for g in os.getenv("EDUOSS_IDE_GROUPS", "eduoss-admin,eduoss-ir-analyst").split(",")
            if g.strip()
        ) or _DEFAULT_IDE_GROUPS

        office_creds: list[tuple[str, str, str]] = []
        for off in offices:
            env_slug = off.office_id.upper().replace("-", "_")
            ak = os.getenv(f"MINIO_OFFICE_{env_slug}_ACCESS_KEY", "").strip()
            sk = os.getenv(f"MINIO_OFFICE_{env_slug}_SECRET_KEY", "").strip()
            if ak and sk:
                office_creds.append((off.office_id, ak, sk))

        users_root = Path(os.getenv("EDUOSS_USERS_ROOT", "/var/lib/eduoss/users"))
        offices_root = Path(os.getenv("EDUOSS_OFFICES_ROOT", "/var/lib/eduoss/offices"))
        bi_data_root = Path(os.getenv("EDUOSS_BI_DATA_ROOT", "/app/data/bi"))

        users_mount = MountSource(
            mount_type="bind" if os.getenv("EDUOSS_HOST_USERS_MOUNT", "").strip() else "volume",
            source=os.getenv("EDUOSS_HOST_USERS_MOUNT", "workspace_users").strip(),
        )
        offices_mount = MountSource(
            mount_type="bind" if os.getenv("EDUOSS_HOST_OFFICES_MOUNT", "").strip() else "volume",
            source=os.getenv("EDUOSS_HOST_OFFICES_MOUNT", "workspace_offices").strip(),
        )
        bi_mount = MountSource(
            mount_type="bind",
            source=os.getenv("EDUOSS_HOST_BI_DATA_MOUNT", str(bi_data_root)).strip(),
        )

        return cls(
            docker_host=os.getenv("DOCKER_HOST", "tcp://docker-socket-proxy:2375").strip(),
            vscodium_image=os.getenv("EDUOSS_VSCODIUM_IMAGE", default_vsc_img).strip(),
            tabularis_image=os.getenv("EDUOSS_TABULARIS_IMAGE", default_tab_img).strip(),
            internal_network=os.getenv("EDUOSS_INTERNAL_NETWORK", "eduoss_data_internal").strip(),
            users_root=users_root,
            offices_root=offices_root,
            bi_data_root=bi_data_root,
            users_mount=users_mount,
            offices_mount=offices_mount,
            bi_data_mount=bi_mount,
            offices=offices,
            quotas=quotas,
            admin_groups=admin_groups,
            allowed_ide_groups=allowed_ide_groups,
            mlflow_tracking_uri=os.getenv("MLFLOW_TRACKING_URI", "http://mlflow:5000/mlflow").strip(),
            minio_endpoint=os.getenv("MINIO_ENDPOINT", "http://minio:9000").strip(),
            ollama_host=os.getenv("OLLAMA_HOST", "http://caddy:11434").strip(),
            ollama_model=os.getenv("OLLAMA_MODEL", DEFAULT_GEMMA_GPU_MODEL).strip(),
            pgbouncer_host=os.getenv("PGBOUNCER_HOST", "sis-pgbouncer").strip(),
            pgbouncer_port=int(os.getenv("PGBOUNCER_PORT", "5432")),
            postgres_host=os.getenv("SIS_POSTGRES_HOST", "sis-postgres").strip(),
            postgres_db=os.getenv("SIS_POSTGRES_DB", "sis_oltp").strip(),
            postgres_user=os.getenv("SIS_POSTGRES_USER", "sis_admin").strip(),
            postgres_password=get_secret("SIS_POSTGRES_PASSWORD", "").strip(),
            analyst_db_user=os.getenv("SIS_ANALYST_USER", "ir_analyst_user").strip(),
            analyst_db_password=get_secret("SIS_ANALYST_PASSWORD", "test_analyst_pw").strip(),
            tabularis_public_url=os.getenv("TABULARIS_PUBLIC_URL", "https://localhost").strip(),
            tabularis_allowed_origins=os.getenv("TABULARIS_ALLOWED_ORIGINS", "https://localhost").strip(),
            tabularis_trusted_proxies=os.getenv(
                "TABULARIS_TRUSTED_PROXIES",
                "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.1/32",
            ).strip(),
            tabularis_proxy_secret=get_secret("TABULARIS_WEB_PROXY_SECRET", "").strip(),
            tabularis_secret_key=get_secret("TABULARIS_SECRET_KEY", "").strip(),
            tabularis_provisioning_token=(
                os.getenv("TABULARIS_PROVISIONING_TOKEN", "").strip()
                or secrets.token_urlsafe(32)
            ),
            analyst_allow_high_risk=(
                os.getenv("TABULARIS_ANALYST_ALLOW_HIGH_RISK", "false").strip().lower() in {"1", "true", "yes"}
            ),
            office_minio_creds=tuple(office_creds),
            statutory_reporting_mount=(
                MountSource(mount_type="bind", source=os.getenv("EDUOSS_STATUTORY_REPORTING_HOST_PATH", "").strip())
                if os.getenv("EDUOSS_STATUTORY_REPORTING_HOST_PATH", "").strip()
                else None
            ),
            statutory_bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings").strip() or "lakehouse-statutory-filings",
            workspace_container_port=int(os.getenv("EDUOSS_WORKSPACE_CONTAINER_PORT", "8080")),
        )


def derive_user_slug(email: str) -> str:
    r"""Derive a collision-resistant, DNS/path-safe identifier from a verified OIDC email."""
    normalized = email.strip().lower()
    if not normalized or "@" not in normalized:
        raise ValueError(f"Invalid verified user email: {email!r}")
    local_part = normalized.split("@", 1)[0]
    prefix = _SLUG_SAFE_RE.sub("-", local_part).strip("-")[:24] or "user"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}-{digest}"


def parse_groups_header(raw_groups: str) -> tuple[str, ...]:
    r"""Parse comma- or space-delimited OIDC group assertions into normalized lowercase tokens."""
    out: list[str] = []
    for token in re.split(r"[\s,]+", raw_groups.strip()):
        cleaned = token.strip().lower()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return tuple(out)


def authorize_offices(
    groups: tuple[str, ...],
    offices: tuple[OfficeWorkspaceSpec, ...],
    admin_groups: frozenset[str] = _DEFAULT_ADMIN_GROUPS,
) -> tuple[OfficeWorkspaceSpec, ...]:
    """Return the subset of configured office workspaces authorized for the caller's OIDC groups."""
    caller_set = {g.lower() for g in groups}
    if caller_set & admin_groups:
        return offices
    authorized: list[OfficeWorkspaceSpec] = []
    for spec in offices:
        spec_groups = {g.lower() for g in spec.oidc_groups}
        if caller_set & spec_groups:
            authorized.append(spec)
    return tuple(authorized)


def is_user_authorized_for_ide(
    email: str,
    groups: tuple[str, ...],
    cfg: BrokerConfig,
) -> tuple[bool, tuple[OfficeWorkspaceSpec, ...]]:
    """Check whether the verified caller is permitted to launch a personal IDE container."""
    if not email.strip() or "@" not in email:
        return False, ()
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
    """Apply target UID/GID ownership when running with CAP_CHOWN; skip silently in unprivileged tests."""
    try:
        os.chown(path, uid, gid)
    except PermissionError:
        pass


def compute_dir_usage_bytes(root: Path) -> int:
    """Recursively sum regular-file byte sizes under `root` for storage quota checks."""
    if not root.exists():
        return 0
    total = 0
    for entry in root.rglob("*"):
        if entry.is_file() and not entry.is_symlink():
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
    """Create `0700` per-user IDE/Tabularis homes and `02770` authorized shared office directories."""
    users_base = users_root.resolve()
    offices_base = offices_root.resolve()
    users_base.mkdir(parents=True, exist_ok=True)
    offices_base.mkdir(parents=True, exist_ok=True)

    user_dir = (users_base / uid).resolve()
    if not user_dir.is_relative_to(users_base) or user_dir == users_base:
        raise ValueError(f"Refusing path traversal for user slug {uid!r}.")

    user_dir.mkdir(mode=0o711, parents=True, exist_ok=True)
    os.chmod(user_dir, 0o711)

    ide_root = user_dir / "ide"
    ide_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(ide_root, 0o700)
    _safe_chown(ide_root, _VSCODIUM_UID, _VSCODIUM_UID)
    for sub in ("projects", "scratch", ".vscodium-server", ".vscodium-server/data", ".vscodium-server/data/User", ".vscodium-server/data/Machine"):
        sub_path = ide_root / sub
        sub_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(sub_path, 0o700)
        _safe_chown(sub_path, _VSCODIUM_UID, _VSCODIUM_UID)

    tab_root = user_dir / "tabularis"
    tab_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(tab_root, 0o700)
    _safe_chown(tab_root, _TABULARIS_UID, _TABULARIS_UID)
    for sub in ("data", "exports"):
        sub_path = tab_root / sub
        sub_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(sub_path, 0o700)
        _safe_chown(sub_path, _TABULARIS_UID, _TABULARIS_UID)

    office_paths: list[Path] = []
    for spec in authorized_offices:
        odir = (offices_base / spec.office_id).resolve()
        if not odir.is_relative_to(offices_base) or odir == offices_base:
            raise ValueError(f"Refusing path traversal for office_id {spec.office_id!r}.")
        odir.mkdir(mode=0o2770, parents=True, exist_ok=True)
        os.chmod(odir, 0o2770)
        _safe_chown(odir, _VSCODIUM_UID, _OFFICE_SHARED_GID)
        office_paths.append(odir)
    return user_dir, office_paths


def _make_mount_entry(
    source_spec: MountSource,
    subpath: str | None,
    target: str,
    *,
    read_only: bool,
) -> dict[str, Any]:
    """Build a Docker Engine `HostConfig.Mounts` entry supporting named-volume `Subpath` or bind paths."""
    if source_spec.mount_type == "volume":
        entry: dict[str, Any] = {
            "Type": "volume",
            "Source": source_spec.source,
            "Target": target,
            "ReadOnly": read_only,
        }
        if subpath:
            entry["VolumeOptions"] = {"Subpath": subpath.strip("/")}
        return entry
    base = source_spec.source.rstrip("/\\")
    src_path = f"{base}/{subpath.strip('/')}" if subpath else base
    return {
        "Type": "bind",
        "Source": src_path,
        "Target": target,
        "ReadOnly": read_only,
    }


def _resolve_office_minio_creds(
    authorized_offices: tuple[OfficeWorkspaceSpec, ...],
    cfg: BrokerConfig,
) -> tuple[str, str]:
    """Return scoped MinIO credentials for the caller's first authorized office with provisioned keys."""
    creds_map = {oid: (ak, sk) for oid, ak, sk in cfg.office_minio_creds}
    for spec in authorized_offices:
        if spec.office_id in creds_map:
            return creds_map[spec.office_id]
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
    """Construct a CIS/NIST-hardened Docker Engine API payload for per-user VSCodium or Tabularis."""
    office_ids = ",".join(spec.office_id for spec in authorized_offices)
    minio_prefixes = ",".join(spec.minio_prefix for spec in authorized_offices)
    pg_roles = ",".join(dict.fromkeys(spec.pgbouncer_role for spec in authorized_offices if spec.pgbouncer_role))
    pg_role = pg_roles.split(",", 1)[0] if pg_roles else ""
    mem_bytes = int(cfg.quotas.max_memory_gb * 1024 * 1024 * 1024)
    nano_cpus = int(cfg.quotas.max_cpu * 1_000_000_000)

    if kind == "tabularis":
        image = (image_override or cfg.tabularis_image).strip()
        validate_allowed_image(image, cfg.tabularis_image, "eduoss-tabularis")
        container_name = f"eduoss-tabularis-{uid}"
        mounts = [
            _make_mount_entry(cfg.bi_data_mount, None, "/ro-data", read_only=True),
            _make_mount_entry(cfg.users_mount, f"{uid}/tabularis/data", "/data", read_only=False),
            _make_mount_entry(cfg.users_mount, f"{uid}/tabularis/exports", "/exports/ml", read_only=False),
        ]
        for spec in authorized_offices:
            mounts.append(
                _make_mount_entry(
                    cfg.offices_mount,
                    spec.office_id,
                    f"/workspace/offices/{spec.office_id}",
                    read_only=False,
                )
            )
        allow_high_risk = is_admin or cfg.analyst_allow_high_risk
        env_pairs: dict[str, str] = {
            "TABULARIS_AUTH": "proxy",
            "TABULARIS_PUBLIC_URL": cfg.tabularis_public_url,
            "TABULARIS_ALLOWED_ORIGINS": cfg.tabularis_allowed_origins,
            "TABULARIS_TRUSTED_PROXIES": cfg.tabularis_trusted_proxies,
            "TABULARIS_WEB_PROXY_SECRET": cfg.tabularis_proxy_secret,
            "TABULARIS_SECRET_KEY": cfg.tabularis_secret_key,
            "TABULARIS_ALLOW_HIGH_RISK": "true" if allow_high_risk else "false",
            "TABULARIS_DISABLE_PLUGIN_AUTO_INSTALL": "true",
            "EDUOSS_WORKSPACE_USER": email.strip().lower(),
            "EDUOSS_WORKSPACE_UID": uid,
            "EDUOSS_WORKSPACE_OFFICES": office_ids,
        }
        tab_cmd = ["web", "--base-path", "/dba/"]
        if not allow_high_risk:
            # Strict standup analyst Tabularis runs locked in managed-only mode via machine provisioning API.
            env_pairs["TABULARIS_PROVISIONING_TOKEN"] = cfg.tabularis_provisioning_token or secrets.token_urlsafe(32)
            tab_cmd.extend(["--connection-mode", "managed-only"])
        return container_name, {
            "Image": image,
            "User": f"{_TABULARIS_UID}:{_TABULARIS_UID}",
            "Cmd": tab_cmd,
            "Env": [f"{k}={v}" for k, v in env_pairs.items()],
            "Labels": {
                "eduoss.managed": "true",
                "eduoss.component": "user-workspace",
                "eduoss.kind": "tabularis",
                "eduoss.uid": uid,
                "eduoss.email": email.strip().lower(),
                "eduoss.offices": office_ids,
            },
            "HostConfig": {
                "Mounts": mounts,
                "Privileged": False,
                "ReadonlyRootfs": True,
                "CapDrop": ["ALL"],
                "CapAdd": [],
                "SecurityOpt": ["no-new-privileges:true"],
                "NanoCpus": nano_cpus,
                "Memory": mem_bytes,
                "MemorySwap": mem_bytes,
                "PidsLimit": cfg.quotas.pids_limit,
                "Tmpfs": {
                    "/tmp": "rw,noexec,nosuid,mode=1777",
                },
                "RestartPolicy": {"Name": "no"},
            },
            "NetworkingConfig": {
                "EndpointsConfig": {
                    cfg.internal_network: {
                        "Aliases": [container_name],
                    }
                }
            },
        }

    image = (image_override or cfg.vscodium_image).strip()
    validate_allowed_image(image, cfg.vscodium_image, "eduoss-vscodium")
    container_name = f"eduoss-vscodium-{uid}"
    mounts = [
        _make_mount_entry(cfg.users_mount, f"{uid}/ide/projects", "/home/eduoss/workspace/projects", read_only=False),
        _make_mount_entry(cfg.users_mount, f"{uid}/ide/scratch", "/home/eduoss/workspace/scratch", read_only=False),
        _make_mount_entry(cfg.users_mount, f"{uid}/tabularis/exports", "/home/eduoss/workspace/exports", read_only=False),
        _make_mount_entry(cfg.users_mount, f"{uid}/ide/.vscodium-server", "/home/eduoss/.vscodium-server", read_only=False),
        _make_mount_entry(cfg.bi_data_mount, None, "/app/data/bi", read_only=True),
    ]
    if cfg.statutory_reporting_mount is not None:
        mounts.append(
            _make_mount_entry(
                cfg.statutory_reporting_mount,
                None,
                "/home/eduoss/workspace/statutory_reporting",
                read_only=True,
            )
        )
    for spec in authorized_offices:
        mounts.append(
            _make_mount_entry(
                cfg.offices_mount,
                spec.office_id,
                f"/home/eduoss/workspace/offices/{spec.office_id}",
                read_only=False,
            )
        )

    ak, sk = _resolve_office_minio_creds(authorized_offices, cfg)
    env_pairs = {
        "DUCKDB_PATH": "/app/data/bi/university_lakehouse_bi.duckdb",
        "JUPYTER_PATH": "/opt/eduoss-venv/share/jupyter",
        "JUPYTER_RUNTIME_DIR": "/tmp/jupyter-runtime",
        "OLLAMA_HOST": cfg.ollama_host,
        "OLLAMA_MODEL": cfg.ollama_model,
        "EDUOSS_IDE_OLLAMA_HOST": os.getenv("EDUOSS_IDE_OLLAMA_HOST", "").strip(),
        "EDUOSS_IDE_OLLAMA_MODEL": os.getenv("EDUOSS_IDE_OLLAMA_MODEL", "").strip(),
        "EDUOSS_RAG_EMBED_MODEL": os.getenv("EDUOSS_RAG_EMBED_MODEL", DEFAULT_EMBED_MODEL).strip(),
        "EDUOSS_IDE_FIM_MODEL": os.getenv("EDUOSS_IDE_FIM_MODEL", "").strip(),
        "EDUOSS_IDE_SCHEMA_DISCOVERY_MODE": resolve_schema_discovery_mode(ai_enabled=is_ai_enabled()),
        "EDUOSS_IDE_ALLOWED_SCHEMAS": (
            "gold,semantic,snapshots,silver"
            if is_admin
            else os.getenv("EDUOSS_IDE_ALLOWED_SCHEMAS", "gold,semantic,snapshots").strip()
        ),
        "EDUOSS_EDUAI_ENABLED": os.getenv("EDUOSS_EDUAI_ENABLED", "true").strip(),
        "EDUOSS_ENABLE_AI": os.getenv("EDUOSS_ENABLE_AI", "true").strip(),
        "MLFLOW_TRACKING_URI": cfg.mlflow_tracking_uri,
        "MLFLOW_S3_ENDPOINT_URL": cfg.minio_endpoint,
        "MINIO_ENDPOINT": cfg.minio_endpoint,
        "MINIO_BUCKET_STATUTORY": cfg.statutory_bucket,
        "MINIO_OFFICE_PREFIXES": minio_prefixes,
        "PGBOUNCER_HOST": cfg.pgbouncer_host,
        "PGBOUNCER_PORT": str(cfg.pgbouncer_port),
        "PGBOUNCER_ROLE": pg_role,
        "PGBOUNCER_ROLES": pg_roles,
        "EDUOSS_WORKSPACE_USER": email.strip().lower(),
        "EDUOSS_WORKSPACE_UID": uid,
        "EDUOSS_WORKSPACE_OFFICES": office_ids,
        "EDUOSS_PRIVATE_STORAGE_GB": str(cfg.quotas.private_storage_gb),
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_DEFAULT_REGION": "us-east-1",
        "EDUOSS_CAMPUS_GIT_REMOTE": os.getenv("EDUOSS_CAMPUS_GIT_REMOTE", "").strip(),
    }
    if ak and sk:
        env_pairs["AWS_ACCESS_KEY_ID"] = ak
        env_pairs["AWS_SECRET_ACCESS_KEY"] = sk

    return container_name, {
        "Image": image,
        "User": f"{_VSCODIUM_UID}:{_VSCODIUM_UID}",
        "Cmd": [
            "--host",
            "0.0.0.0",
            "--port",
            "8080",
            "--without-connection-token",
            "--accept-server-license-terms",
            "--telemetry-level",
            "off",
            "--disable-workspace-trust",
            "--server-base-path",
            "/ide",
            "--extensions-dir",
            "/opt/eduoss-vscodium/extensions",
            "--server-data-dir",
            "/home/eduoss/.vscodium-server",
            "--user-data-dir",
            "/home/eduoss/.vscodium-server/data",
        ],
        "Env": [f"{k}={v}" for k, v in env_pairs.items()],
        "Labels": {
            "eduoss.managed": "true",
            "eduoss.component": "user-workspace",
            "eduoss.kind": "ide",
            "eduoss.uid": uid,
            "eduoss.email": email.strip().lower(),
            "eduoss.offices": office_ids,
        },
        "HostConfig": {
            "Mounts": mounts,
            "GroupAdd": [str(_OFFICE_SHARED_GID)],
            "Privileged": False,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "CapAdd": [],
            "SecurityOpt": ["no-new-privileges:true"],
            "NanoCpus": nano_cpus,
            "Memory": mem_bytes,
            "MemorySwap": mem_bytes,
            "PidsLimit": cfg.quotas.pids_limit,
            "Tmpfs": {
                "/tmp": "rw,noexec,nosuid,mode=1777",
                "/home/eduoss/.local": "rw,nosuid,mode=1777",
                "/home/eduoss/.cache": "rw,nosuid,mode=1777",
                "/home/eduoss/.config": "rw,nosuid,mode=1777",
                "/home/eduoss/.twinny": "rw,nosuid,mode=1777",
            },
            "RestartPolicy": {"Name": "no"},
        },
        "NetworkingConfig": {
            "EndpointsConfig": {
                cfg.internal_network: {
                    "Aliases": [container_name],
                }
            }
        },
    }


class DockerSocketProxyClient:
    """Least-privilege Docker Engine HTTP client targeting `eduoss_socket_proxy` (`tcp://docker-socket-proxy:2375`)."""

    def __init__(self, docker_host: str, timeout: float = 15.0) -> None:
        raw = docker_host.strip()
        if raw.startswith("unix://") or raw.startswith("/var/run/docker.sock"):
            raise ValueError("Direct /var/run/docker.sock access is forbidden; route via tcp://docker-socket-proxy:2375.")
        if raw.startswith("tcp://"):
            raw = "http://" + raw[len("tcp://") :]
        if not raw.startswith(("http://", "https://")):
            raise ValueError(f"Unsupported DOCKER_HOST URI for socket proxy: {docker_host!r}")
        self.base_url = raw.rstrip("/")
        self.timeout = timeout
        self._session = requests.Session()

    def inspect_container(self, name: str) -> dict[str, Any] | None:
        """Inspect a container by name; return `None` when not found (404)."""
        resp = self._session.get(f"{self.base_url}/containers/{quote(name, safe='')}/json", timeout=self.timeout)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else None

    def create_container(self, name: str, spec: dict[str, Any]) -> str:
        """Create a hardened workspace container via the socket proxy and return its container ID."""
        resp = self._session.post(
            f"{self.base_url}/containers/create",
            params={"name": name},
            json=spec,
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(f"Docker create_container({name}) failed ({resp.status_code}): {resp.text.strip()}")
        return str(resp.json()["Id"])

    def start_container(self, name: str) -> None:
        """Start an existing container (`304 Not Modified` treated as already running)."""
        resp = self._session.post(f"{self.base_url}/containers/{quote(name, safe='')}/start", timeout=self.timeout)
        if resp.status_code == 304:
            return
        if not resp.ok:
            raise RuntimeError(f"Docker start_container({name}) failed ({resp.status_code}): {resp.text.strip()}")

    def stop_container(self, name: str, timeout_s: int = 10) -> None:
        """Gracefully stop a running workspace container (`304`/`404` ignored)."""
        resp = self._session.post(
            f"{self.base_url}/containers/{quote(name, safe='')}/stop",
            params={"t": timeout_s},
            timeout=self.timeout + timeout_s,
        )
        if resp.status_code in {304, 404}:
            return
        resp.raise_for_status()

    def remove_container(self, name: str, force: bool = True) -> None:
        """Remove a stopped workspace container (`404` ignored)."""
        resp = self._session.delete(
            f"{self.base_url}/containers/{quote(name, safe='')}",
            params={"force": "true" if force else "false"},
            timeout=self.timeout,
        )
        if resp.status_code == 404:
            return
        resp.raise_for_status()

    def get_container_network_bytes(self, name: str) -> int | None:
        """Return total rx+tx network bytes for a running container, or `None` if unavailable."""
        try:
            resp = self._session.get(
                f"{self.base_url}/containers/{quote(name, safe='')}/stats",
                params={"stream": "false"},
                timeout=3.0,
            )
            if resp.status_code != 200:
                return None
            networks = resp.json().get("networks") or {}
            if not isinstance(networks, dict):
                return None
            return sum(int(v.get("rx_bytes", 0)) + int(v.get("tx_bytes", 0)) for v in networks.values() if isinstance(v, dict))
        except (requests.RequestException, ValueError, TypeError):
            return None


def resolve_runtime_topology(cfg: BrokerConfig, docker: DockerSocketProxyClient) -> BrokerConfig:
    """Introspect this broker container's live Docker Mounts and internal network from Docker Engine."""
    self_info = docker.inspect_container(socket.gethostname())
    if not self_info:
        return cfg

    mounts_by_dest = {
        str(m.get("Destination") or ""): m
        for m in (self_info.get("Mounts") or [])
        if isinstance(m, dict)
    }

    def _from_dest(dest: Path, fallback: MountSource) -> MountSource:
        rec = mounts_by_dest.get(str(dest))
        if not rec:
            return fallback
        mtype = str(rec.get("Type") or "")
        if mtype == "volume" and rec.get("Name"):
            return MountSource(mount_type="volume", source=str(rec["Name"]))
        if mtype == "bind" and rec.get("Source"):
            return MountSource(mount_type="bind", source=str(rec["Source"]))
        return fallback

    networks = ((self_info.get("NetworkSettings") or {}).get("Networks") or {})
    resolved_net = next(
        (str(n) for n in networks if "data_internal" in str(n)),
        cfg.internal_network,
    )

    self_image = str(((self_info.get("Config") or {}).get("Image") or "")).strip()
    vsc_img = cfg.vscodium_image
    tab_img = cfg.tabularis_image
    if ":" in self_image and not os.getenv("EDUOSS_IMAGE_TAG", "").strip():
        _, running_tag = self_image.rsplit(":", 1)
        legacy_tags = (":0.4.0", ":0.5.0", ":0.5.0-rc.4", ":0.6.0-rc.1", ":0.6.0-rc.2", ":0.6.0")
        if ":" in vsc_img and vsc_img.endswith(legacy_tags) and running_tag:
            vsc_img = vsc_img.rsplit(":", 1)[0] + f":{running_tag}"
        if ":" in tab_img and tab_img.endswith(legacy_tags) and running_tag:
            tab_img = tab_img.rsplit(":", 1)[0] + f":{running_tag}"

    return BrokerConfig(
        docker_host=cfg.docker_host,
        vscodium_image=vsc_img,
        tabularis_image=tab_img,
        internal_network=resolved_net,
        users_root=cfg.users_root,
        offices_root=cfg.offices_root,
        bi_data_root=cfg.bi_data_root,
        users_mount=_from_dest(cfg.users_root, cfg.users_mount),
        offices_mount=_from_dest(cfg.offices_root, cfg.offices_mount),
        bi_data_mount=_from_dest(cfg.bi_data_root, cfg.bi_data_mount),
        offices=cfg.offices,
        quotas=cfg.quotas,
        admin_groups=cfg.admin_groups,
        allowed_ide_groups=cfg.allowed_ide_groups,
        mlflow_tracking_uri=cfg.mlflow_tracking_uri,
        minio_endpoint=cfg.minio_endpoint,
        ollama_host=cfg.ollama_host,
        ollama_model=cfg.ollama_model,
        pgbouncer_host=cfg.pgbouncer_host,
        pgbouncer_port=cfg.pgbouncer_port,
        postgres_host=cfg.postgres_host,
        postgres_db=cfg.postgres_db,
        postgres_user=cfg.postgres_user,
        postgres_password=cfg.postgres_password,
        analyst_db_user=cfg.analyst_db_user,
        analyst_db_password=cfg.analyst_db_password,
        tabularis_public_url=cfg.tabularis_public_url,
        tabularis_allowed_origins=cfg.tabularis_allowed_origins,
        tabularis_trusted_proxies=cfg.tabularis_trusted_proxies,
        tabularis_proxy_secret=cfg.tabularis_proxy_secret,
        tabularis_secret_key=cfg.tabularis_secret_key,
        tabularis_provisioning_token=cfg.tabularis_provisioning_token,
        analyst_allow_high_risk=cfg.analyst_allow_high_risk,
        office_minio_creds=cfg.office_minio_creds,
        workspace_container_port=cfg.workspace_container_port,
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
        self.cfg = cfg
        self.docker = docker_client or DockerSocketProxyClient(cfg.docker_host)
        self._readiness_probe = readiness_probe or self._default_readiness_probe
        self._tabularis_provisioner = tabularis_provisioner or self._default_tabularis_provisioner
        self._sessions: dict[str, WorkspaceSession] = {}
        self._lock = threading.Lock()
        self._user_locks: dict[str, threading.Lock] = {}

    def _get_lock(self, key: str) -> threading.Lock:
        with self._lock:
            lock = self._user_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._user_locks[key] = lock
            return lock

    def _default_readiness_probe(self, host: str, port: int, timeout_s: float, kind: WorkspaceKind = "ide") -> bool:
        deadline = time.monotonic() + timeout_s
        if kind == "tabularis":
            pub_host = urlparse(self.cfg.tabularis_public_url).netloc or "localhost"
            url = f"http://{host}:{port}/healthz"
            hdrs = {"Host": pub_host}
            ok_codes = {200}
        else:
            url = f"http://{host}:{port}/ide/"
            hdrs = {}
            ok_codes = {200, 302, 404}
        while time.monotonic() < deadline:
            try:
                resp = get_http_session().get(url, headers=hdrs, timeout=1.5, allow_redirects=False)
                if resp.status_code in ok_codes:
                    return True
            except requests.RequestException:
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
        if not self.cfg.tabularis_proxy_secret:
            return
        if is_admin:
            specs = build_tabularis_connection_specs(
                "admin",
                pg_db=self.cfg.postgres_db,
                pg_user=self.cfg.postgres_user,
                pg_pw=self.cfg.postgres_password or "change_me_local_oltp",
                analyst_user=self.cfg.analyst_db_user,
                analyst_pw=self.cfg.analyst_db_password or "test_analyst_pw",
                capabilities=TabularisCapabilities(allow_oltp_write=True, allow_bi_parquet_export=True),
            )
            sync_tabularis_instance(
                f"http://{container_name}:8080",
                email,
                specs,
                base_url=self.cfg.tabularis_public_url,
                proxy_secret=self.cfg.tabularis_proxy_secret,
            )
            return

        if self.cfg.analyst_allow_high_risk:
            specs = build_tabularis_connection_specs(
                "analyst",
                pg_db=self.cfg.postgres_db,
                analyst_user=self.cfg.analyst_db_user,
                analyst_pw=self.cfg.analyst_db_password or "test_analyst_pw",
                capabilities=TabularisCapabilities(allow_oltp_write=False, allow_bi_parquet_export=True),
            )
            office_roles = [o.pgbouncer_role for o in authorized_offices if o.pgbouncer_role]
            if office_roles:
                specs[0]["name"] = f"EduOSS OLTP — {', '.join(dict.fromkeys(office_roles))} (PgBouncer)"
            sync_tabularis_instance(
                f"http://{container_name}:8080",
                email,
                specs,
                base_url=self.cfg.tabularis_public_url,
                proxy_secret=self.cfg.tabularis_proxy_secret,
            )
            return

        # Strict standup managed-only mode: omit file-based DuckDB (requires local-admin) and provision PgBouncer only
        specs = build_tabularis_connection_specs(
            "analyst",
            pg_db=self.cfg.postgres_db,
            analyst_user=self.cfg.analyst_db_user,
            analyst_pw=self.cfg.analyst_db_password or "test_analyst_pw",
            capabilities=TabularisCapabilities(allow_oltp_write=False, allow_bi_parquet_export=False),
        )
        office_roles = [o.pgbouncer_role for o in authorized_offices if o.pgbouncer_role]
        if office_roles:
            specs[0]["name"] = f"EduOSS OLTP — {', '.join(dict.fromkeys(office_roles))} (PgBouncer)"

        pub_host = urlparse(self.cfg.tabularis_public_url).netloc or "localhost"
        prov_headers = {
            "Host": pub_host,
            "Authorization": f"Bearer {self.cfg.tabularis_provisioning_token}",
        }
        for spec in specs:
            params = dict(spec.get("params") or {})
            driver = str(params.get("driver") or "")
            ext_ref = re.sub(r"[^A-Za-z0-9_-]+", "-", str(spec["name"]).lower()).strip("-")[:96] or driver
            prov_params: dict[str, Any] = {"driver": driver}
            for k in ("host", "port", "database", "username", "password", "read_only"):
                if k in params and params[k] is not None:
                    prov_params[k] = params[k]
            resp = get_http_session().put(
                f"http://{container_name}:8080/api/v1/provisioning/connections/{ext_ref}",
                headers=prov_headers,
                json={"name": spec["name"], "params": prov_params},
                timeout=10,
            )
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
        """Authorize caller, check quotas, provision dirs, lazily spawn container, and return session."""
        allowed, offices = is_user_authorized_for_ide(email, groups, self.cfg)
        if not allowed:
            raise PermissionError("Forbidden: Admin, IR Analyst, or authorized Office group required.")

        uid = derive_user_slug(email)
        sess_key = f"{kind}:{uid}"
        now = time.monotonic() if now_mono is None else now_mono
        office_ids = tuple(o.office_id for o in offices)
        is_admin = bool({g.lower() for g in groups} & self.cfg.admin_groups)

        with self._get_lock(sess_key):
            user_dir, _ = ensure_user_and_office_dirs(uid, offices, self.cfg.users_root, self.cfg.offices_root)
            used_bytes = compute_dir_usage_bytes(user_dir)
            quota_bytes = int(self.cfg.quotas.private_storage_gb * 1024 * 1024 * 1024)
            if used_bytes > quota_bytes:
                raise OverflowError(
                    f"Private workspace storage quota exceeded ({used_bytes} > {quota_bytes} bytes)."
                )

            container_name, spec = build_user_container_spec(
                email=email,
                uid=uid,
                authorized_offices=offices,
                cfg=self.cfg,
                kind=kind,
                is_admin=is_admin,
            )

            existing = self.docker.inspect_container(container_name)
            existing_offices = ""
            running = False
            if existing is not None:
                state = existing.get("State") or {}
                running = bool(state.get("Running", False))
                labels = (existing.get("Config") or {}).get("Labels") or {}
                existing_offices = str(labels.get("eduoss.offices", ""))

            # Recreate container if caller's authorized office group set changed since last spawn.
            if existing is not None and existing_offices != ",".join(office_ids):
                self.docker.stop_container(container_name)
                self.docker.remove_container(container_name, force=True)
                existing = None
                running = False

            spawned_or_resumed = False
            if existing is None:
                self.docker.create_container(container_name, spec)
                self.docker.start_container(container_name)
                spawned_or_resumed = True
                log_event(
                    LOGGER,
                    logging.INFO,
                    "Spawned per-user workspace container",
                    kind=kind,
                    uid=uid,
                    container=container_name,
                    offices=list(office_ids),
                )
            elif not running:
                self.docker.start_container(container_name)
                spawned_or_resumed = True
                log_event(LOGGER, logging.INFO, "Resumed stopped workspace container", kind=kind, uid=uid, container=container_name)

            try:
                ready = bool(self._readiness_probe(container_name, self.cfg.workspace_container_port, self.cfg.container_ready_timeout_s, kind))
            except TypeError:
                ready = bool(self._readiness_probe(container_name, self.cfg.workspace_container_port, self.cfg.container_ready_timeout_s))
            if not ready:
                raise RuntimeError(f"Workspace container {container_name} failed readiness check within timeout.")

            if kind == "tabularis" and (spawned_or_resumed or sess_key not in self._sessions):
                self._tabularis_provisioner(container_name, email.strip().lower(), is_admin, offices)

            session = WorkspaceSession(
                key=sess_key,
                kind=kind,
                uid=uid,
                email=email.strip().lower(),
                container_name=container_name,
                office_ids=office_ids,
                last_active_mono=now,
                upstream_host=container_name,
                upstream_port=self.cfg.workspace_container_port,
            )
            with self._lock:
                self._sessions[sess_key] = session
            return session

    def touch_workspace(self, sess_key: str, now_mono: float | None = None) -> None:
        """Update last-activity timestamp for an active workspace (`<kind>:<uid>`)."""
        now = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            sess = self._sessions.get(sess_key)
            if sess is not None:
                sess.last_active_mono = now

    def active_count(self) -> int:
        """Return count of currently tracked active user workspaces."""
        with self._lock:
            return len(self._sessions)

    def reap_idle_workspaces(self, now_mono: float | None = None) -> list[str]:
        """Stop and remove workspaces idle past `quotas.idle_timeout_minutes` while preserving disk state."""
        now = time.monotonic() if now_mono is None else now_mono
        idle_limit_s = float(self.cfg.quotas.idle_timeout_minutes) * 60.0
        with self._lock:
            sessions_snapshot = list(self._sessions.values())

        # Refresh activity when Caddy-proxied long-lived WebSocket containers show live network I/O
        net_fetcher = getattr(self.docker, "get_container_network_bytes", None)
        if callable(net_fetcher):
            for sess in sessions_snapshot:
                cur_bytes = net_fetcher(sess.container_name)
                if isinstance(cur_bytes, int):
                    with self._lock:
                        live = self._sessions.get(sess.key)
                        if live is not None:
                            if live.last_net_bytes is not None and cur_bytes > live.last_net_bytes:
                                live.last_active_mono = now
                            live.last_net_bytes = cur_bytes

        candidates: list[WorkspaceSession] = []
        with self._lock:
            for sess in self._sessions.values():
                if (now - sess.last_active_mono) >= idle_limit_s:
                    candidates.append(sess)

        reaped: list[str] = []
        for sess in candidates:
            with self._get_lock(sess.key):
                with self._lock:
                    cur = self._sessions.get(sess.key)
                    if cur is None or (now - cur.last_active_mono) < idle_limit_s:
                        continue
                self.docker.stop_container(sess.container_name)
                self.docker.remove_container(sess.container_name, force=True)
                with self._lock:
                    self._sessions.pop(sess.key, None)
                reaped.append(sess.container_name)
                log_event(
                    LOGGER,
                    logging.INFO,
                    "Reaped idle workspace container",
                    kind=sess.kind,
                    uid=sess.uid,
                    container=sess.container_name,
                )
        return reaped


def _tunnel_bidirectional_sockets(client_sock: socket.socket, upstream_sock: socket.socket) -> None:
    """Bidirectionally proxy raw TCP bytes for upgraded WebSocket connections until either peer closes."""
    sel = selectors.DefaultSelector()
    sel.register(client_sock, selectors.EVENT_READ, upstream_sock)
    sel.register(upstream_sock, selectors.EVENT_READ, client_sock)
    try:
        while True:
            events = sel.select(timeout=30.0)
            if not events:
                continue
            for key, _ in events:
                src = key.fileobj
                dst = key.data
                assert isinstance(src, socket.socket) and isinstance(dst, socket.socket)
                chunk = src.recv(65536)
                if not chunk:
                    return
                dst.sendall(chunk)
    except OSError:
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
        LOGGER.debug(format, *args)

    def _send_json(self, payload: dict[str, object], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authenticate(self) -> tuple[str, tuple[str, ...]] | None:
        email = self.headers.get("X-Auth-Request-Email", "").strip().lower()
        if not email or "@" not in email:
            self._send_json({"error": "Missing verified X-Auth-Request-Email identity header."}, HTTPStatus.UNAUTHORIZED)
            return None
        groups = parse_groups_header(self.headers.get("X-Auth-Request-Groups", ""))
        return email, groups

    def _is_websocket_upgrade(self) -> bool:
        return self.headers.get("Upgrade", "").strip().lower() == "websocket"

    def _proxy_websocket(self, session: WorkspaceSession) -> None:
        method, path = sanitize_request_target(self.command, self.path)
        upstream = socket.create_connection((session.upstream_host, session.upstream_port), timeout=10.0)
        try:
            req_lines = [f"{method} {path} HTTP/1.1"]
            for k, v in self.headers.items():
                pair = sanitize_header_pair(k, v)
                if pair is None:
                    continue
                hk, hv = pair
                if hk.lower() == "host" and self.workspace_kind != "tabularis":
                    req_lines.append(f"Host: {session.upstream_host}:{session.upstream_port}")
                else:
                    req_lines.append(f"{hk}: {hv}")
            raw_req = ("\r\n".join(req_lines) + "\r\n\r\n").encode("latin-1")
            upstream.sendall(raw_req)
            upstream.settimeout(None)
            self.connection.settimeout(None)
            _tunnel_bidirectional_sockets(self.connection, upstream)
        finally:
            upstream.close()
            self.manager.touch_workspace(session.key)

    def _proxy_http(self, session: WorkspaceSession) -> None:
        try:
            method, path = sanitize_request_target(self.command, self.path)
        except ValueError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        raw_cl = self.headers.get("Content-Length", "0") or "0"
        try:
            content_len = int(raw_cl)
        except ValueError:
            self._send_json({"error": "Invalid Content-Length header."}, HTTPStatus.BAD_REQUEST)
            return
        if content_len < 0 or content_len > _MAX_PROXY_BODY_BYTES:
            self._send_json({"error": "Request entity too large."}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        body = self.rfile.read(content_len) if content_len > 0 else None

        req_hop_headers = parse_connection_hop_headers(list(self.headers.items()))
        fwd_headers: dict[str, str] = {}
        for k, v in self.headers.items():
            pair = sanitize_header_pair(k, v)
            if pair is None:
                continue
            hk, hv = pair
            kl = hk.lower()
            if kl in req_hop_headers:
                continue
            # Tabularis checks Host/Origin strictly against TABULARIS_PUBLIC_URL; preserve them as forwarded by Caddy.
            if kl == "host" and self.workspace_kind != "tabularis":
                continue
            fwd_headers[hk] = hv

        conn = http.client.HTTPConnection(session.upstream_host, session.upstream_port, timeout=30.0)
        try:
            conn.request(method, path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
            resp_body = resp.read()
            resp_headers = resp.getheaders()
            resp_hop_headers = parse_connection_hop_headers(resp_headers)
            safe_reason = sanitize_header_value(str(resp.reason or ""))
            self.send_response(resp.status, safe_reason)
            for k, v in resp_headers:
                kl = k.strip().lower()
                if kl in resp_hop_headers or kl == "content-length":
                    continue
                canonical_name = ALLOWED_PROXY_RESPONSE_HEADERS.get(kl)
                if canonical_name is None:
                    continue
                if "\r" in v or "\n" in v or "\x00" in v:
                    continue
                safe_val = v.replace("\r", "").replace("\n", "").replace("\x00", "")
                self.send_header(canonical_name, safe_val)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(resp_body)
        finally:
            conn.close()
            self.manager.touch_workspace(session.key)

    def _dispatch(self) -> None:
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/healthz":
            self._send_json(
                {
                    "status": "ok",
                    "kind": self.workspace_kind,
                    "active_workspaces": self.manager.active_count(),
                }
            )
            return

        auth = self._authenticate()
        if auth is None:
            return
        email, groups = auth

        if clean_path == "/api/workspaces/resolve":
            qs = parse_qs(urlparse(self.path).query)
            req_kind = (qs.get("kind") or [self.workspace_kind])[0].strip().lower()
            try:
                resolved_req = WorkspaceResolveQuery.model_validate(
                    {"kind": req_kind, "email": email, "groups": groups}
                )
            except ValidationError as exc:
                self._send_json({"error": format_validation_error(exc)}, HTTPStatus.BAD_REQUEST)
                return
            try:
                session = self.manager.ensure_workspace(
                    email=resolved_req.email,
                    groups=resolved_req.groups,
                    kind=resolved_req.kind,
                )
            except PermissionError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
                return
            except OverflowError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.INSUFFICIENT_STORAGE)
                return
            except (RuntimeError, ValueError, requests.RequestException) as exc:
                log_event(LOGGER, logging.ERROR, "Workspace resolve failed", kind=resolved_req.kind, email=email, error=str(exc))
                self._send_json({"error": f"Workspace unavailable: {exc}"}, HTTPStatus.BAD_GATEWAY)
                return

            upstream_addr = sanitize_header_value(f"{session.upstream_host}:{session.upstream_port}")
            body = json.dumps({"upstream": upstream_addr, "kind": resolved_req.kind, "uid": session.uid}).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Eduoss-Workspace-Upstream", upstream_addr)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return

        if clean_path == "/api/workspaces/me":
            allowed, offices = is_user_authorized_for_ide(email, groups, self.manager.cfg)
            if not allowed:
                self._send_json({"error": "Forbidden: Admin, IR Analyst, or authorized Office group required."}, HTTPStatus.FORBIDDEN)
                return
            uid = derive_user_slug(email)
            user_dir = self.manager.cfg.users_root / uid
            used_bytes = compute_dir_usage_bytes(user_dir)
            office_usage = {
                o.office_id: compute_dir_usage_bytes(self.manager.cfg.offices_root / o.office_id)
                for o in offices
            }
            self._send_json(
                {
                    "uid": uid,
                    "email": email,
                    "ide_container": f"eduoss-vscodium-{uid}",
                    "tabularis_container": f"eduoss-tabularis-{uid}",
                    "authorized_offices": [o.model_dump() for o in offices],
                    "quotas": self.manager.cfg.quotas.model_dump(),
                    "private_used_bytes": used_bytes,
                    "office_used_bytes": office_usage,
                }
            )
            return

        try:
            session = self.manager.ensure_workspace(email=email, groups=groups, kind=self.workspace_kind)
        except PermissionError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
            return
        except OverflowError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.INSUFFICIENT_STORAGE)
            return
        except (RuntimeError, ValueError, requests.RequestException) as exc:
            log_event(LOGGER, logging.ERROR, "Workspace spawn failed", kind=self.workspace_kind, email=email, error=str(exc))
            self._send_json({"error": f"Workspace unavailable: {exc}"}, HTTPStatus.BAD_GATEWAY)
            return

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
    """Create a configured threaded HTTP/WebSocket broker server bound to `(host, port)`."""

    class _BoundHandler(WorkspaceBrokerHandler):
        pass

    _BoundHandler.manager = manager
    _BoundHandler.workspace_kind = workspace_kind
    return ThreadingHTTPServer((host, port), _BoundHandler)


def main() -> int:
    """Run dual IDE (:8090) + Tabularis (:8091) Workspace Broker listeners and idle reaper."""
    raw_cfg = BrokerConfig.from_env()
    docker = DockerSocketProxyClient(raw_cfg.docker_host)
    cfg = resolve_runtime_topology(raw_cfg, docker)
    manager = WorkspaceManager(cfg, docker_client=docker)

    host = os.getenv("WORKSPACE_BROKER_HOST", "127.0.0.1")
    ide_port = int(os.getenv("WORKSPACE_BROKER_PORT", "8090"))
    tab_port = int(os.getenv("WORKSPACE_BROKER_TABULARIS_PORT", "8091"))
    ide_server = create_broker_server(host, ide_port, manager, workspace_kind="ide")
    tab_server = create_broker_server(host, tab_port, manager, workspace_kind="tabularis")

    stop_event = threading.Event()

    def _reaper_loop() -> None:
        while not stop_event.wait(timeout=cfg.reap_interval_s):
            try:
                manager.reap_idle_workspaces()
            except Exception as exc:  # noqa: BLE001 — background reaper must stay alive across transient proxy errors
                log_event(LOGGER, logging.WARNING, "Idle workspace reaper error", error=str(exc))

    threading.Thread(target=_reaper_loop, name="workspace-reaper", daemon=True).start()

    def _handle_signal(_sig: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    threading.Thread(target=ide_server.serve_forever, name="broker-ide-http", daemon=True).start()
    threading.Thread(target=tab_server.serve_forever, name="broker-tabularis-http", daemon=True).start()
    log_event(
        LOGGER,
        logging.INFO,
        "Workspace Broker started",
        host=host,
        ide_port=ide_port,
        tabularis_port=tab_port,
        network=cfg.internal_network,
        users_mount=f"{cfg.users_mount.mount_type}:{cfg.users_mount.source}",
        bi_mount=f"{cfg.bi_data_mount.mount_type}:{cfg.bi_data_mount.source}",
    )
    stop_event.wait()
    log_event(LOGGER, logging.INFO, "Workspace Broker shutting down")
    ide_server.shutdown()
    ide_server.server_close()
    tab_server.shutdown()
    tab_server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
