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
        "whodb_data",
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
        "whodb",
        "tabularis",
        "tabularis-analyst",
    }
)


def audit_compose_hardening(repo_root: Path = REPO_ROOT) -> list[str]:
    """Validate network segmentation, container runtime hardening, and secret scope in prod Compose."""
    violations: list[str] = []
    compose_path = repo_root / "deploy" / "docker-compose.prod.yml"
    doc = yaml.safe_load(compose_path.read_text(encoding="utf-8")) or {}

    networks = doc.get("networks") or {}
    data_net = networks.get("eduoss_data_internal") or {}
    if not isinstance(data_net, dict) or data_net.get("internal") is not True:
        violations.append("network 'eduoss_data_internal' must declare internal: true")
    sock_net = networks.get("eduoss_socket_proxy") or {}
    if not isinstance(sock_net, dict) or sock_net.get("internal") is not True:
        violations.append("network 'eduoss_socket_proxy' must declare internal: true")
    if "eduoss_ingress" not in networks:
        violations.append("network 'eduoss_ingress' missing")

    if "x-common-env" in doc:
        violations.append("legacy 'x-common-env' must remain removed to prevent root credential broadcast")

    svc_urls = doc.get("x-service-urls") or {}
    for bad_key in (*FORBIDDEN_SHARED_CREDENTIALS, "SUPERSET_PASSWORD", "FRAPPE_PASSWORD", "SIS_POSTGRES_PASSWORD"):
        if bad_key in svc_urls:
            violations.append(f"x-service-urls must not broadcast credential {bad_key}")

    services = doc.get("services") or {}
    for svc_name, svc in services.items():
        if not isinstance(svc, dict):
            continue
        sec_opt = [str(x) for x in (svc.get("security_opt") or [])]
        if "no-new-privileges:true" not in sec_opt:
            violations.append(f"{svc_name}: missing security_opt no-new-privileges:true")
        cap_drop = [str(x) for x in (svc.get("cap_drop") or [])]
        if "ALL" not in cap_drop:
            violations.append(f"{svc_name}: missing cap_drop: [ALL]")
        if svc.get("read_only") is not True:
            violations.append(f"{svc_name}: missing read_only: true")
        if not svc.get("pids_limit"):
            violations.append(f"{svc_name}: missing pids_limit")
        if not svc.get("mem_limit"):
            violations.append(f"{svc_name}: missing mem_limit")

        svc_nets = list(svc.get("networks") or [])
        if svc_name not in INGRESS_ALLOWED_SERVICES:
            if "eduoss_ingress" in svc_nets or "eduoss_egress" in svc_nets:
                violations.append(f"{svc_name}: must remain isolated on eduoss_data_internal (found {svc_nets})")
            if svc_name in SOCKET_HOLDER_SERVICES:
                if "eduoss_socket_proxy" not in svc_nets:
                    violations.append(f"{svc_name}: missing eduoss_socket_proxy network")
            elif "eduoss_data_internal" not in svc_nets:
                violations.append(f"{svc_name}: missing eduoss_data_internal network")

        vols = [str(v) for v in (svc.get("volumes") or [])]
        if svc_name not in SOCKET_HOLDER_SERVICES and any("/var/run/docker.sock" in v for v in vols):
            violations.append(f"{svc_name}: must not mount raw /var/run/docker.sock directly")
        if svc_name == "volume-backup":
            vol_joined = "\n".join(vols)
            for req_vol in sorted(REQUIRED_BACKUP_VOLUME_MOUNTS):
                if f"{req_vol}:/backup/" not in vol_joined:
                    violations.append(f"volume-backup: missing stateful volume mount {req_vol}")

        env = svc.get("environment") or {}
        if isinstance(env, dict) and svc_name in SERVICES_FORBIDDEN_MINIO_ROOT:
            env_dump = json.dumps(env)
            if "MINIO_ROOT_USER" in env_dump or "MINIO_ROOT_PASSWORD" in env_dump:
                violations.append(f"{svc_name}: must not receive or reference MINIO_ROOT_* credentials")

    for df_path in sorted((repo_root / "deploy").glob("*.Dockerfile")):
        txt = df_path.read_text(encoding="utf-8")
        user_lines = [ln.strip() for ln in txt.splitlines() if ln.strip().upper().startswith("USER ")]
        if not user_lines or user_lines[-1].split()[-1].lower() == "root":
            violations.append(f"{df_path.name}: final USER directive must be non-root")

    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit CIS/NIST container hardening and network split.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    args = parser.parse_args()
    violations = audit_compose_hardening()
    if args.json:
        print(json.dumps({"passed": not violations, "violations": violations}, indent=2))
    elif violations:
        for v in violations:
            print(f"[hardening-FAIL] {v}", file=sys.stderr)
    else:
        print("[hardening-OK] Verified eduoss_data_internal (internal: true), CIS/NIST controls, and zero root-credential broadcast.")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
