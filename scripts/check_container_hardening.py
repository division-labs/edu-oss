#!/usr/bin/env python3
"""CIS Docker / NIST SP 800-190 hardening, network split, and credential isolation audit (#140)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

INGRESS_ALLOWED_SERVICES = frozenset({"caddy", "oauth2-proxy", "dex", "keycloak"})
SOCKET_HOLDER_SERVICES = frozenset({"docker-socket-proxy"})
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
        "volume-backup",
        "superset",
        "tabularis",
        "tabularis-analyst",
    }
)


def audit_compose_hardening(repo_root: Path = REPO_ROOT) -> list[str]:
    """Validate network segmentation, container runtime hardening, and secret scope in prod Compose.

    Args:
        repo_root: Repository root containing ``deploy/docker-compose.prod.yml`` and Dockerfiles.

    Returns:
        List of CIS/NIST security violation strings (empty when fully compliant).
    """
    # Load production Compose topology and verify internal network isolation flags.
    violations: list[str] = []
    compose_path = repo_root / "deploy" / "docker-compose.prod.yml"
    doc = yaml.safe_load(compose_path.read_text(encoding="utf-8")) or {}

    # Require `internal: true` on data and socket-proxy bridges; verify ingress bridge exists.
    networks = doc.get("networks") or {}
    data_net = networks.get("eduoss_data_internal") or {}
    if not isinstance(data_net, dict) or data_net.get("internal") is not True:
        violations.append("network 'eduoss_data_internal' must declare internal: true")
    # Verify Docker socket proxy bridge is strictly internal as well.
    sock_net = networks.get("eduoss_socket_proxy") or {}
    if not isinstance(sock_net, dict) or sock_net.get("internal") is not True:
        violations.append("network 'eduoss_socket_proxy' must declare internal: true")
    # Require `eduoss_ingress` bridge for reverse-proxy/IdP ingress routing.
    if "eduoss_ingress" not in networks:
        violations.append("network 'eduoss_ingress' missing")

    # Reject legacy `x-common-env` anchor so root secrets are never broadcast to all containers.
    if "x-common-env" in doc:
        violations.append("legacy 'x-common-env' must remain removed to prevent root credential broadcast")

    # Ensure shared `x-service-urls` anchor never carries database/MinIO passwords.
    svc_urls = doc.get("x-service-urls") or {}
    for bad_key in (*FORBIDDEN_SHARED_CREDENTIALS, "SUPERSET_PASSWORD", "FRAPPE_PASSWORD", "SIS_POSTGRES_PASSWORD"):
        if bad_key in svc_urls:
            violations.append(f"x-service-urls must not broadcast credential {bad_key}")

    # Enforce CIS Docker runtime controls (`no-new-privileges`, `cap_drop: ALL`, `read_only`, limits).
    services = doc.get("services") or {}
    for svc_name, svc in services.items():
        if not isinstance(svc, dict):
            continue
        # Require `no-new-privileges:true` and full Linux capability drop.
        sec_opt = [str(x) for x in (svc.get("security_opt") or [])]
        if "no-new-privileges:true" not in sec_opt:
            violations.append(f"{svc_name}: missing security_opt no-new-privileges:true")
        # Require `cap_drop: [ALL]` so containers carry zero Linux capabilities.
        cap_drop = [str(x) for x in (svc.get("cap_drop") or [])]
        if "ALL" not in cap_drop:
            violations.append(f"{svc_name}: missing cap_drop: [ALL]")
        # Enforce read-only rootfs plus PID and memory cgroup caps.
        if svc.get("read_only") is not True:
            violations.append(f"{svc_name}: missing read_only: true")
        if not svc.get("pids_limit"):
            violations.append(f"{svc_name}: missing pids_limit")
        # Require explicit memory limit per container to bound resource exhaustion.
        if not svc.get("mem_limit"):
            violations.append(f"{svc_name}: missing mem_limit")

        # Keep non-ingress workloads isolated on `eduoss_data_internal` (or `eduoss_socket_proxy`).
        svc_nets = list(svc.get("networks") or [])
        if svc_name not in INGRESS_ALLOWED_SERVICES:
            # Disallow direct ingress or egress bridges on backend data services.
            if "eduoss_ingress" in svc_nets or "eduoss_egress" in svc_nets:
                violations.append(f"{svc_name}: must remain isolated on eduoss_data_internal (found {svc_nets})")
            # Socket proxy must sit on `eduoss_socket_proxy`; all others on `eduoss_data_internal`.
            if svc_name in SOCKET_HOLDER_SERVICES:
                # Require `eduoss_socket_proxy` internal network on the socket proxy service.
                if "eduoss_socket_proxy" not in svc_nets:
                    violations.append(f"{svc_name}: missing eduoss_socket_proxy network")
            elif "eduoss_data_internal" not in svc_nets:
                # Require `eduoss_data_internal` on every non-ingress backend container.
                violations.append(f"{svc_name}: missing eduoss_data_internal network")

        # Prevent raw Docker socket mounts outside `docker-socket-proxy`; check backup volume mounts.
        vols = [str(v) for v in (svc.get("volumes") or [])]
        if svc_name not in SOCKET_HOLDER_SERVICES and any("/var/run/docker.sock" in v for v in vols):
            violations.append(f"{svc_name}: must not mount raw /var/run/docker.sock directly")
        if svc_name == "volume-backup":
            # Verify every stateful volume is mounted under `/backup/` for PITR snapshots.
            vol_joined = "\n".join(vols)
            for req_vol in sorted(REQUIRED_BACKUP_VOLUME_MOUNTS):
                # Flag any stateful volume missing from the backup container mounts.
                if f"{req_vol}:/backup/" not in vol_joined:
                    violations.append(f"volume-backup: missing stateful volume mount {req_vol}")

        # Verify least-privilege services never receive `MINIO_ROOT_USER`/`MINIO_ROOT_PASSWORD`.
        env = svc.get("environment") or {}
        if isinstance(env, dict) and svc_name in SERVICES_FORBIDDEN_MINIO_ROOT:
            # Inspect serialized environment map for forbidden `MINIO_ROOT_*` references.
            env_dump = json.dumps(env)
            if "MINIO_ROOT_USER" in env_dump or "MINIO_ROOT_PASSWORD" in env_dump:
                violations.append(f"{svc_name}: must not receive or reference MINIO_ROOT_* credentials")

    # Verify every custom Dockerfile in `deploy/` drops privileges to a non-root `USER`.
    for df_path in sorted((repo_root / "deploy").glob("*.Dockerfile")):
        txt = df_path.read_text(encoding="utf-8")
        # Inspect final `USER` instruction in each Dockerfile (must not be `root`).
        user_lines = [ln.strip() for ln in txt.splitlines() if ln.strip().upper().startswith("USER ")]
        if not user_lines or user_lines[-1].split()[-1].lower() == "root":
            violations.append(f"{df_path.name}: final USER directive must be non-root")

    return violations


def main() -> int:
    """Run CIS/NIST container hardening audit and emit text or JSON report.

    Returns:
        Exit code ``0`` when compliant, or ``1`` if any violations are detected.
    """
    # Parse `--json` output flag and run Compose/Dockerfile hardening checks.
    parser = argparse.ArgumentParser(description="Audit CIS/NIST container hardening and network split.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    args = parser.parse_args()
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
