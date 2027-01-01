#!/usr/bin/env python3
"""CIS Docker / NIST SP 800-190 hardening, network split, and credential isolation audit."""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]

INGRESS_ALLOWED_SERVICES = frozenset({"caddy", "oauth2-proxy", "dex", "keycloak"})
EGRESS_ALLOWED_SERVICES = frozenset({"dagster-webserver", "dagster-daemon"})
PUBLIC_COLLECTOR_SERVICES = frozenset({"public-collector"})
SOCKET_HOLDER_SERVICES = frozenset({"docker-socket-proxy"})
OVERLAY_FILES = (
    "deploy/docker-compose.secrets.yml",
    "deploy/docker-compose.internal-tls.yml",
    "deploy/docker-compose.egress.yml",
    "deploy/docker-compose.gpu-nvidia.yml",
    "deploy/docker-compose.dev.yml",
)
HARDCODED_CREDENTIAL_PATTERNS = (
    re.compile(r":-change_me_"),
    re.compile(r"(?:PASSWORD|SECRET|PASSPHRASE)[^:\n]*:[^\n]*:-admin\b"),
    re.compile(r":-openmetadata_local_pw\b"),
    re.compile(r"Y2hhbmdlX21l"),
)
REQUIRED_BACKUP_VOLUME_MOUNTS = frozenset(
    {
        "sis_postgres_data",
        "superset_db_data",
        "frappe_mariadb_data",
        "frappe_sites",
        "om_db_data",
        "mlflow_db_data",
        "cookbook_work",
        "tabularis_data",
        "tabularis_analyst_data",
        "vscodium_scratch",
        "vscodium_git_origin",
        "workspace_users",
        "workspace_offices",
        "dagster_home",
    }
)
FORBIDDEN_SHARED_CREDENTIALS = frozenset(
    {
        "MINIO_ROOT_USER",
        "MINIO_ROOT_PASSWORD",
        "MINIO_BACKUP_WRITER_ACCESS_KEY",
        "MINIO_BACKUP_WRITER_SECRET_KEY",
    }
)
SERVICES_FORBIDDEN_MINIO_ROOT = frozenset(
    {
        "dagster-webserver",
        "dagster-daemon",
        "eduai",
        "mlflow",
        "vscodium",
        "workspace-broker",
        "volume-backup",
        "superset",
        "tabularis",
        "tabularis-analyst",
    }
)


def _merge_compose_docs(base: dict[str, object], overlay: dict[str, object]) -> dict[str, object]:
    """Merge a Compose overlay YAML mapping into a base Compose mapping.

    Args:
        base: Parsed base Docker Compose YAML dictionary.
        overlay: Parsed Compose overlay YAML dictionary to layer on top.

    Returns:
        Deep-copied merged Compose configuration dictionary.
    """
    merged = copy.deepcopy(base)
    base_svcs = merged.setdefault("services", {})
    if not isinstance(base_svcs, dict):
        return merged
    # Merge each overlay service entry into the base services dictionary.
    ov_svcs = overlay.get("services") or {}
    if isinstance(ov_svcs, dict):
        for svc_name, ov_cfg in ov_svcs.items():
            # Skip non-dict service entries when merging overlay YAML blocks.
            if not isinstance(ov_cfg, dict):
                continue
            # Ensure target service entry in merged Compose document is a mutable dict.
            target = base_svcs.setdefault(svc_name, {})
            if not isinstance(target, dict):
                continue
            # Merge dicts (`environment`, `deploy`) and deduplicate lists (`volumes`, `networks`, `secrets`).
            for key, val in ov_cfg.items():
                if key == "environment" and isinstance(val, dict) and isinstance(target.get(key), dict):
                    target[key] = {**target[key], **val}
                # Preserve base entries while deduplicating overlay list overrides.
                elif key in {"volumes", "networks", "secrets"} and isinstance(val, list) and isinstance(target.get(key), list):
                    target[key] = list(dict.fromkeys([*target[key], *val]))
                # Merge `deploy` sub-dictionaries or replace scalar/list attributes directly.
                elif key == "deploy" and isinstance(val, dict) and isinstance(target.get(key), dict):
                    target[key] = {**target[key], **val}
                else:
                    target[key] = copy.deepcopy(val)
    return merged


def _audit_compose_doc(
    doc: dict[str, object],
    *,
    label: str,
    allow_dagster_egress: bool = False,
) -> list[str]:
    """Audit a single or overlay-merged Compose document against CIS/NIST & network rules.

    Args:
        doc: Parsed Docker Compose configuration mapping to inspect.
        label: Human-readable source label prefixed onto each violation message.
        allow_dagster_egress: Whether Dagster services may attach to `eduoss_egress`.

    Returns:
        List of CIS, network-isolation, and credential-hygiene violation messages.
    """
    violations: list[str] = []
    networks = doc.get("networks") or {}
    if not isinstance(networks, dict):
        networks = {}
    # Confirm `eduoss_data_internal` marks `internal: true` so DBs have zero WAN egress.
    data_net = networks.get("eduoss_data_internal") or {}
    if not isinstance(data_net, dict) or data_net.get("internal") is not True:
        violations.append(f"[{label}] network 'eduoss_data_internal' must declare internal: true")
    # Confirm `eduoss_socket_proxy` is internal and `eduoss_ingress` exists.
    sock_net = networks.get("eduoss_socket_proxy") or {}
    if not isinstance(sock_net, dict) or sock_net.get("internal") is not True:
        violations.append(f"[{label}] network 'eduoss_socket_proxy' must declare internal: true")
    # Ensure ingress network is declared alongside internal networks.
    if "eduoss_ingress" not in networks:
        violations.append(f"[{label}] network 'eduoss_ingress' missing")

    # Reject legacy `x-common-env` broadcast anchors and shared credentials in `x-service-urls`.
    if "x-common-env" in doc:
        violations.append(f"[{label}] legacy 'x-common-env' must remain removed to prevent root credential broadcast")

    svc_urls = doc.get("x-service-urls") or {}
    if isinstance(svc_urls, dict):
        # Scan `x-service-urls` keys for forbidden shared root/admin passwords.
        for bad_key in (*FORBIDDEN_SHARED_CREDENTIALS, "SUPERSET_PASSWORD", "FRAPPE_PASSWORD", "SIS_POSTGRES_PASSWORD"):
            if bad_key in svc_urls:
                violations.append(f"[{label}] x-service-urls must not broadcast credential {bad_key}")

    # Inspect every container service definition for CIS/NIST hardening & network isolation.
    services = doc.get("services") or {}
    if not isinstance(services, dict):
        services = {}
    # Audit each service mapping for privilege drop, read-only rootfs, and network tiering.
    for svc_name, svc in services.items():
        if not isinstance(svc, dict):
            continue
        # Require `no-new-privileges:true` and `cap_drop: [ALL]`.
        sec_opt = [str(x) for x in (svc.get("security_opt") or [])]
        if "no-new-privileges:true" not in sec_opt:
            violations.append(f"[{label}] {svc_name}: missing security_opt no-new-privileges:true")
        # Require dropping all Linux kernel capabilities (`cap_drop: [ALL]`).
        cap_drop = [str(x) for x in (svc.get("cap_drop") or [])]
        if "ALL" not in cap_drop:
            violations.append(f"[{label}] {svc_name}: missing cap_drop: [ALL]")
        # Enforce read-only rootfs, pids_limit, and mem_limit bounds.
        if svc.get("read_only") is not True:
            violations.append(f"[{label}] {svc_name}: missing read_only: true")
        # Require explicit `pids_limit` and `mem_limit` resource bounds.
        if not svc.get("pids_limit"):
            violations.append(f"[{label}] {svc_name}: missing pids_limit")
        if not svc.get("mem_limit"):
            violations.append(f"[{label}] {svc_name}: missing mem_limit")

        # Enforce strict network segmentation across ingress, egress, socket proxy, and data internal.
        svc_nets = list(svc.get("networks") or [])
        if svc_name not in INGRESS_ALLOWED_SERVICES:
            # Block backend containers from joining `eduoss_ingress` or unauthorized `eduoss_egress`.
            if "eduoss_ingress" in svc_nets:
                violations.append(f"[{label}] {svc_name}: must remain isolated from eduoss_ingress (found {svc_nets})")
            if "eduoss_egress" in svc_nets and not (allow_dagster_egress and svc_name in EGRESS_ALLOWED_SERVICES):
                violations.append(f"[{label}] {svc_name}: must remain isolated from eduoss_egress (found {svc_nets})")
            # Enforce exclusive egress network isolation for public-collector services.
            if svc_name in PUBLIC_COLLECTOR_SERVICES:
                if set(svc_nets) != {"eduoss_public_collector_egress"}:
                    violations.append(
                        f"[{label}] {svc_name}: must attach ONLY to eduoss_public_collector_egress (never eduoss_data_internal), found {svc_nets}"
                    )
            # Reject unauthorized attachment to the isolated public-collector network.
            elif "eduoss_public_collector_egress" in svc_nets:
                violations.append(
                    f"[{label}] {svc_name}: must remain isolated from eduoss_public_collector_egress (found {svc_nets})"
                )
            # Require docker-socket-proxy to join the dedicated socket-proxy internal network.
            elif svc_name in SOCKET_HOLDER_SERVICES:
                if "eduoss_socket_proxy" not in svc_nets:
                    violations.append(f"[{label}] {svc_name}: missing eduoss_socket_proxy network")
            # Enforce `eduoss_data_internal` attachment on all non-socket backend services.
            elif "eduoss_data_internal" not in svc_nets:
                violations.append(f"[{label}] {svc_name}: missing eduoss_data_internal network")

        # Reject direct Docker socket mounts outside socket-proxy and verify backup volume coverage.
        vols = [str(v) for v in (svc.get("volumes") or [])]
        if svc_name not in SOCKET_HOLDER_SERVICES and any("/var/run/docker.sock" in v for v in vols):
            violations.append(f"[{label}] {svc_name}: must not mount raw /var/run/docker.sock directly")
        # Verify `volume-backup` mounts every stateful database and warehouse volume.
        if svc_name == "volume-backup":
            vol_joined = "\n".join(vols)
            # Flag any required stateful DB/warehouse volume omitted from `volume-backup`.
            for req_vol in sorted(REQUIRED_BACKUP_VOLUME_MOUNTS):
                if f"{req_vol}:/backup/" not in vol_joined:
                    violations.append(f"[{label}] volume-backup: missing stateful volume mount {req_vol}")
            # Require a writable /var/lock tmpfs because volume-backup runs with a read-only rootfs.
            tmpfs_joined = "\n".join(str(t) for t in (svc.get("tmpfs") or []))
            if "/var/lock" not in tmpfs_joined:
                violations.append(f"[{label}] volume-backup: missing writable /var/lock tmpfs required under read_only: true")
            # Enforce disk-backed scratch storage for /tmp to avoid RAM exhaustion on large archives.
            if "/tmp" in tmpfs_joined or "backup_scratch:/tmp" not in vol_joined:
                violations.append(
                    f"[{label}] volume-backup: /tmp must use disk-backed volume backup_scratch:/tmp (not RAM tmpfs) to prevent OOM on large backups"
                )
            # Require DAC_READ_SEARCH so the unprivileged backup worker can read 0700 DB dirs mounted :ro.
            cap_add = {str(x) for x in (svc.get("cap_add") or [])}
            if "DAC_READ_SEARCH" not in cap_add:
                violations.append(
                    f"[{label}] volume-backup: missing least-privilege DAC_READ_SEARCH capability needed to archive 0700 DB volumes mounted :ro"
                )

        # Enforce ephemeral bootstrap posture (restart: no, bootstrap profile, :ro dev mounts).
        if svc_name == "bootstrap":
            if str(svc.get("restart") or "").lower() not in {"no", "false"}:
                violations.append(f"[{label}] bootstrap: must be ephemeral (restart: 'no')")
            # Require explicit bootstrap profile so `docker compose up -d` never leaves it running.
            profs = [str(p) for p in (svc.get("profiles") or [])]
            if "bootstrap" not in profs:
                violations.append(f"[{label}] bootstrap: must declare profiles: ['bootstrap']")
            # Allow ../data:rw for snapshot generation while requiring script bind mounts to be :ro.
            for vol in vols:
                if vol.startswith("../") and not vol.startswith("../data:") and not vol.endswith(":ro"):
                    violations.append(f"[{label}] bootstrap: host bind mount {vol!r} must be read-only (:ro)")

        # Ensure docker-socket-proxy exposes read-only INFO so backup swarm detection succeeds.
        if svc_name == "docker-socket-proxy":
            proxy_env = svc.get("environment") or {}
            info_val = str(proxy_env.get("INFO", "")) if isinstance(proxy_env, dict) else ""
            # Flag missing INFO=1 because backup clients probe /info before creating snapshots.
            if info_val != "1":
                violations.append(
                    f"[{label}] docker-socket-proxy: INFO must be '1' (read-only) so offen/docker-volume-backup isSwarm() check does not 403"
                )

        # Verify workspace-broker talks only through docker-socket-proxy with expected mounts.
        if svc_name == "workspace-broker":
            broker_env = svc.get("environment") or {}
            docker_host = str(broker_env.get("DOCKER_HOST", "")) if isinstance(broker_env, dict) else ""
            # Enforce TCP proxy routing so workspace-broker never holds a raw host docker.sock mount.
            if docker_host != "tcp://docker-socket-proxy:2375":
                violations.append(
                    f"[{label}] workspace-broker: DOCKER_HOST must target tcp://docker-socket-proxy:2375 (never raw docker.sock)"
                )
            # Confirm broker joins the socket-proxy network and mounts the read-only BI snapshot.
            if "eduoss_socket_proxy" not in svc_nets:
                violations.append(f"[{label}] workspace-broker: missing eduoss_socket_proxy network")
            if "../data/bi:/app/data/bi:ro" not in vols:
                violations.append(f"[{label}] workspace-broker: missing :ro BI snapshot mount ../data/bi:/app/data/bi:ro")
            # Confirm persistent user and office workspace volumes are mounted read-write.
            if "workspace_users:/var/lib/eduoss/users:rw" not in vols or "workspace_offices:/var/lib/eduoss/offices:rw" not in vols:
                violations.append(f"[{label}] workspace-broker: missing workspace_users/workspace_offices volume mounts")

        # Guard Elasticsearch JVM heap against exceeding 55% of container mem_limit (cgroup OOM risk).
        if svc_name == "openmetadata-elasticsearch":
            mem_raw = str(svc.get("mem_limit") or "").strip().lower()
            env_list = svc.get("environment") or []
            # Normalize dict or list environment declarations to scan JVM heap flags uniformly.
            env_joined = "\n".join(
                f"{k}={v}" for k, v in env_list.items()
            ) if isinstance(env_list, dict) else "\n".join(str(x) for x in env_list)
            # Parse numeric MiB/GiB container memory cap and JVM -Xmx ceiling.
            m_mem = re.match(r"^(\d+)([mg])$", mem_raw)
            m_xmx = re.search(r"-Xmx(\d+)([mg])", env_joined, re.IGNORECASE)
            # Convert both limits to MiB and flag heaps that leave insufficient off-heap headroom.
            if m_mem and m_xmx:
                mem_mb = int(m_mem.group(1)) * (1024 if m_mem.group(2) == "g" else 1)
                xmx_mb = int(m_xmx.group(1)) * (1024 if m_xmx.group(2).lower() == "g" else 1)
                # Leave at least 45% of container RAM for Lucene page cache and off-heap buffers.
                if xmx_mb > int(mem_mb * 0.55):
                    violations.append(
                        f"[{label}] openmetadata-elasticsearch: JVM -Xmx{xmx_mb}m exceeds 55% of mem_limit {mem_mb}m (OOM risk)"
                    )

        # Enforce DuckDB memory ceiling and disk-backed spill directory on Dagster containers.
        if svc_name in ("dagster-daemon", "dagster-webserver"):
            mem_raw = str(svc.get("mem_limit") or "").strip().lower()
            env_map = svc.get("environment") or {}
            # Match numeric container memory limit and explicit DuckDB memory setting.
            m_mem = re.match(r"^(\d+)([mg])$", mem_raw)
            duck_raw = str(env_map.get("EDUOSS_DUCKDB_MEM_LIMIT", "")) if isinstance(env_map, dict) else ""
            # Parse explicit DuckDB limit and ensure it stays within 55% of container RAM.
            m_duck = re.search(r"(\d+)\s*(mb|gb|m|g)\b", duck_raw, re.IGNORECASE)
            if m_mem and m_duck:
                mem_mb = int(m_mem.group(1)) * (1024 if m_mem.group(2) == "g" else 1)
                duck_unit = m_duck.group(2).lower()
                # Convert GB suffixes to MB before comparing against the 55% safety threshold.
                duck_mb = int(m_duck.group(1)) * (1024 if duck_unit.startswith("g") else 1)
                if duck_mb > int(mem_mb * 0.55):
                    violations.append(
                        f"[{label}] {svc_name}: EDUOSS_DUCKDB_MEM_LIMIT ({duck_mb}MB) exceeds 55% of mem_limit {mem_mb}m (OOM risk)"
                    )
            else:
                # Reject Dagster containers that omit an explicit DuckDB memory ceiling.
                violations.append(
                    f"[{label}] {svc_name}: must set EDUOSS_DUCKDB_MEM_LIMIT explicitly below container mem_limit"
                )
            # Require disk-backed spillover volume rather than RAM-backed `/tmp` tmpfs.
            temp_dir = str(env_map.get("EDUOSS_DUCKDB_TEMP_DIR", "")).strip() if isinstance(env_map, dict) else ""
            if not temp_dir or temp_dir.startswith("/tmp"):
                violations.append(
                    f"[{label}] {svc_name}: EDUOSS_DUCKDB_TEMP_DIR must spill to a disk volume, not /tmp tmpfs ({temp_dir!r})"
                )

        # Ensure non-MinIO services never receive or reference `MINIO_ROOT_*` credentials.
        env = svc.get("environment") or {}
        if isinstance(env, dict) and svc_name in SERVICES_FORBIDDEN_MINIO_ROOT:
            # Serialize env dict to catch both direct keys and `*_FILE` references.
            env_dump = json.dumps(env)
            if "MINIO_ROOT_USER" in env_dump or "MINIO_ROOT_PASSWORD" in env_dump:
                violations.append(f"[{label}] {svc_name}: must not receive or reference MINIO_ROOT_* credentials")

    return violations


def audit_compose_hardening(repo_root: Path = REPO_ROOT) -> list[str]:
    """Validate network segmentation, container runtime hardening, and secret scope.

    Args:
        repo_root: Repository root directory containing `deploy/` Compose files and Dockerfiles.

    Returns:
        List of all hardening violations discovered across prod Compose, overlays, and Dockerfiles.
    """
    violations: list[str] = []
    compose_path = repo_root / "deploy" / "docker-compose.prod.yml"
    raw_prod = compose_path.read_text(encoding="utf-8")
    # Reject hardcoded fallback credentials in the production Compose manifest.
    for pat in HARDCODED_CREDENTIAL_PATTERNS:
        if pat.search(raw_prod):
            violations.append(f"deploy/docker-compose.prod.yml must not hardcode fallback credential matching {pat.pattern}")

    # Parse base Compose document and run CIS/NIST + network segmentation audit.
    base_doc = yaml.safe_load(raw_prod) or {}
    violations.extend(_audit_compose_doc(base_doc, label="docker-compose.prod.yml"))

    # Merge each Compose overlay onto base prod config and audit the effective runtime doc.
    for ov_rel in OVERLAY_FILES:
        ov_path = repo_root / ov_rel
        if not ov_path.is_file():
            continue
        # Merge overlay into deep copy of `base_doc` and audit merged topology.
        ov_doc = yaml.safe_load(ov_path.read_text(encoding="utf-8")) or {}
        merged = _merge_compose_docs(base_doc, ov_doc)
        # Only the dedicated egress overlay is permitted to attach Dagster to an external network.
        violations.extend(
            _audit_compose_doc(
                merged,
                label=f"prod+{ov_path.name}",
                # Relax Dagster egress check exclusively when auditing docker-compose.egress.yml.
                allow_dagster_egress=(ov_path.name == "docker-compose.egress.yml"),
            )
        )

    # Verify every custom Dockerfile in `deploy/` drops privileges to a non-root `USER`.
    for df_path in sorted((repo_root / "deploy").glob("*.Dockerfile")):
        txt = df_path.read_text(encoding="utf-8")
        # Inspect final `USER` instruction in each Dockerfile (must not be `root`).
        user_lines = [ln.strip() for ln in txt.splitlines() if ln.strip().upper().startswith("USER ")]
        if not user_lines or user_lines[-1].split()[-1].lower() == "root":
            violations.append(f"{df_path.name}: final USER directive must be non-root")

    return violations


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for auditing container hardening and network isolation.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.

    Returns:
        Exit code `0` when no violations are found, or `1` when violations exist.
    """
    parser = argparse.ArgumentParser(description="Audit CIS/NIST container hardening and network split.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    args = parser.parse_args(argv)
    violations = audit_compose_hardening()
    # Format results as JSON or line-oriented stderr diagnostics.
    if args.json:
        print(json.dumps({"passed": not violations, "violations": violations}, indent=2))
    elif violations:
        # Print one `[hardening-FAIL]` diagnostic per violation to stderr.
        for v in violations:
            print(f"[hardening-FAIL] {v}", file=sys.stderr)
    else:
        print("[hardening-OK] Verified eduoss_data_internal (internal: true), CIS/NIST controls, and zero root-credential broadcast.")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
