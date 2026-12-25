#!/usr/bin/env python3
"""Cross-platform Python CLI backing Makefile targets on Windows, macOS, and Linux."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.console_ui import StepProgress
from scripts.runtime_env import detect_nvidia_gpu_and_runtime, resolve_local_ca_verify, venv_bin_dir, venv_executable
from scripts.runtime_env import load_env_defaults as _load_env_file

__all__ = ["cmd_bootstrap", "cmd_prod_up", "ensure_internal_tls_certs", "main", "venv_bin_dir", "venv_executable"]


def cmd_bootstrap(repo_root: Path = REPO_ROOT) -> int:
    with StepProgress(
        "edu-oss Environment Bootstrap",
        total_steps=2,
        log_path=repo_root / "logs" / "eduoss-bootstrap.log",
    ) as ui:
        with ui.step("Checking .env & Python toolchain", done_label=".env & toolchain ready"):
            env_file = repo_root / ".env"
            example_file = repo_root / ".env.example"
            if not env_file.is_file() and example_file.is_file():
                shutil.copy2(example_file, env_file)
            uv_bin = shutil.which("uv")
            py_venv = venv_executable("python", repo_root)

        with ui.step("Provisioning Python 3.12 .venv & dependencies", done_label=f"Environment ready at {repo_root / '.venv'}"):
            if uv_bin:
                if (repo_root / "uv.lock").is_file():
                    ui.run(
                        [uv_bin, "sync", "--frozen", "--extra", "phase1", "--extra", "phase2", "--extra", "phase5", "--extra", "phase6", "--extra", "ml", "--extra", "dev"],
                        cwd=repo_root,
                    )
                else:
                    if not py_venv.is_file():
                        ui.run([uv_bin, "venv", ".venv", "--python", "3.12"], cwd=repo_root)
                    ui.run(
                        [uv_bin, "pip", "install", "--python", str(py_venv), "-e", ".[phase1,phase2,phase5,phase6,ml,dev]"],
                        cwd=repo_root,
                    )
            else:
                if not py_venv.is_file():
                    ui.run([sys.executable, "-m", "venv", ".venv"], cwd=repo_root)
                pip_bin = venv_executable("pip", repo_root)
                ui.run([str(pip_bin), "install", "-e", ".[phase1,phase2,phase5,phase6,ml,dev]"], cwd=repo_root)
    if ui.verbose:
        print(f"Bootstrapped environment in {repo_root / '.venv'}")
    return 0


def cmd_minio_init(repo_root: Path = REPO_ROOT) -> int:
    from minio import Minio
    from minio.commonconfig import ENABLED
    from minio.versioningconfig import VersioningConfig

    from scripts.runtime_secrets import get_secret

    _load_env_file(repo_root / ".env")
    endpoint = os.getenv("MINIO_ENDPOINT", "http://localhost:9000")
    secure = endpoint.startswith("https://")
    host = endpoint.replace("https://", "").replace("http://", "").rstrip("/")
    client = Minio(
        host,
        access_key=get_secret("MINIO_ROOT_USER", "minioadmin"),
        secret_key=get_secret("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        secure=secure,
    )
    buckets = [
        os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze"),
        os.getenv("MINIO_BUCKET_SILVER", "lakehouse-silver"),
        os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold"),
        os.getenv("MINIO_BUCKET_BACKUP", "lakehouse-backups"),
        os.getenv("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features"),
        os.getenv("MINIO_BUCKET_ML_MODELS", "lakehouse-ml-models"),
    ]
    for bucket in buckets:
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)
    for bucket in buckets[2:]:
        client.set_bucket_versioning(bucket, VersioningConfig(ENABLED))
    print(f"Initialized MinIO buckets: {', '.join(buckets)}")
    return 0


def cmd_dbt_build(repo_root: Path = REPO_ROOT) -> int:
    dbt_dir = repo_root / "02-elt-and-orchestration" / "university_analytics"
    dbt_bin = venv_executable("dbt", repo_root)
    raw_duck = os.getenv("DUCKDB_PATH", "data/university_lakehouse.duckdb").strip() or "data/university_lakehouse.duckdb"
    duck_path = Path(raw_duck) if Path(raw_duck).is_absolute() else (repo_root / raw_duck).resolve()
    env = {**os.environ, "DUCKDB_PATH": str(duck_path)}
    subprocess.run([str(dbt_bin), "deps"], cwd=dbt_dir, env=env, check=True)
    subprocess.run([str(dbt_bin), "build"], cwd=dbt_dir, env=env, check=True)
    subprocess.run([str(dbt_bin), "docs", "generate", "--no-compile"], cwd=dbt_dir, env=env, check=True)
    return 0


def cmd_reconcile(repo_root: Path = REPO_ROOT) -> int:
    dbt_dir = repo_root / "02-elt-and-orchestration" / "university_analytics"
    dbt_bin = venv_executable("dbt", repo_root)
    raw_duck = os.getenv("DUCKDB_PATH", "data/university_lakehouse.duckdb").strip() or "data/university_lakehouse.duckdb"
    duck_path = Path(raw_duck) if Path(raw_duck).is_absolute() else (repo_root / raw_duck).resolve()
    env = {**os.environ, "DUCKDB_PATH": str(duck_path)}
    subprocess.run([str(dbt_bin), "deps"], cwd=dbt_dir, env=env, check=True)
    subprocess.run([str(dbt_bin), "run-operation", "compare_all_shadow_marts"], cwd=dbt_dir, env=env, check=True)
    return 0


def _resolve_local_ca_verify(repo_root: Path = REPO_ROOT) -> bool | str:
    return resolve_local_ca_verify(repo_root)


def cmd_smoke_test() -> int:
    import requests

    verify_tls = _resolve_local_ca_verify()
    ai_port = os.getenv("IR_AI_PORT", "8502")
    endpoints = (
        "http://127.0.0.1:9000/minio/health/live",
        "https://127.0.0.1:8978/healthz",
        "http://127.0.0.1:3000/",
        "http://127.0.0.1:8585/",
        "http://127.0.0.1:8088/health",
        "http://127.0.0.1:8089/api/method/ping",
        "http://127.0.0.1:3080/",
        f"http://127.0.0.1:{ai_port}/api/history",
    )
    for url in endpoints:
        try:
            resp = requests.get(
                url,
                verify=verify_tls if url.startswith("https://") else True,
                allow_redirects=False,
                timeout=5,
            )
            code = resp.status_code
        except requests.RequestException:
            code = 0
        print(f"  {url:<48} -> HTTP {code:03d}")
        if code not in (200, 302):
            return 1

    rls = requests.get(
        f"http://127.0.0.1:{ai_port}/api/history",
        headers={"X-Eduoss-Role": "dean_eng_user"},
        timeout=5,
    )
    rls.raise_for_status()
    payload = rls.json()
    if not isinstance(payload.get("starters"), list):
        raise TypeError("Unexpected EduAI /api/history response payload.")
    print("  EduAI role-scoped /api/history check            -> OK")
    return 0


def clean_runtime_data(repo_root: Path = REPO_ROOT) -> None:
    """Remove all local runtime DuckDB snapshots, exports, staging folders, and logs."""
    data_dir = repo_root / "data"
    if data_dir.is_dir():
        for pattern in ("*.duckdb", "*.duckdb.wal"):
            for fp in data_dir.glob(pattern):
                fp.unlink(missing_ok=True)
        for rel in (".synthetic_initialized",):
            (data_dir / rel).unlink(missing_ok=True)
        for rel_dir in ("bi", "analyst", "cookbook", "audit", "exports", ".dlt-staging", ".tmp"):
            shutil.rmtree(data_dir / rel_dir, ignore_errors=True)
    for rel in (
        "logs",
        ".dagster",
        "02-elt-and-orchestration/.dagster",
        "02-elt-and-orchestration/data",
    ):
        shutil.rmtree(repo_root / rel, ignore_errors=True)


def cmd_clean(repo_root: Path = REPO_ROOT) -> int:
    """Remove local Python, linter, test, and dbt caches without touching data or .env."""
    targets = (
        repo_root / ".pytest_cache",
        repo_root / ".ruff_cache",
        repo_root / ".mypy_cache",
        repo_root / "data" / "cookbook",
        repo_root / "02-elt-and-orchestration" / "university_analytics" / "target",
        repo_root / "02-elt-and-orchestration" / "university_analytics" / "logs",
    )
    for target in targets:
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
    user_yml = repo_root / "02-elt-and-orchestration" / "university_analytics" / ".user.yml"
    user_yml.unlink(missing_ok=True)
    for pycache in repo_root.rglob("__pycache__"):
        if ".venv" in pycache.parts or ".git" in pycache.parts:
            continue
        shutil.rmtree(pycache, ignore_errors=True)
    print("Local caches cleared (.pytest_cache, .ruff_cache, dbt target/logs, __pycache__).")
    return 0


def cmd_reset(repo_root: Path = REPO_ROOT, *, rotate_ca: bool = False) -> int:
    """Factory reset: stop stacks, remove Compose volumes, clear local data/ and logs/ (keeps .venv & .env)."""
    from scripts.stop_stack import stop_compose_stacks, stop_host_processes

    stop_host_processes()
    stop_compose_stacks(action="down", remove_volumes=True)
    clean_runtime_data(repo_root)
    if rotate_ca:
        from scripts.demo_stack import DEFAULT_DEMO_TLS_DIR, _cleanup_stale_macos_demo_ca_certs

        _cleanup_stale_macos_demo_ca_certs(keep_cert=None)
        tls_dir = Path(os.getenv("EDUOSS_DEMO_TLS_DIR") or DEFAULT_DEMO_TLS_DIR).expanduser()
        for fname in ("root.crt", "root.key", "demo-pki.caddy"):
            (tls_dir / fname).unlink(missing_ok=True)
    print("Factory reset complete (containers, volumes, DuckDB snapshots, exports, and logs cleared).")
    return 0


def cmd_distclean(repo_root: Path = REPO_ROOT, *, confirm: bool = False) -> int:
    """Restore repository to an exact fresh git-clone state (reset + git clean -fdx; guarded by --confirm)."""
    if not confirm:
        preview = subprocess.run(
            ["git", "clean", "-fdxn"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        print("DRY RUN — `make distclean CONFIRM=1` will stop containers, wipe Docker volumes, and delete:")
        out = preview.stdout.strip()
        print(out if out else "  (no untracked or ignored files found)")
        print("\nRe-run with `make distclean CONFIRM=1` (or `python scripts/eduoss_cli.py distclean --confirm`) to proceed.")
        return 0

    cmd_reset(repo_root, rotate_ca=True)
    subprocess.run(["git", "clean", "-fdx"], cwd=repo_root, check=True)
    print("Distclean complete: repository restored to exact fresh git-clone state.")
    return 0


def cmd_bronze_contract_check(repo_root: Path = REPO_ROOT) -> int:
    elt_dir = str(repo_root / "02-elt-and-orchestration")
    if elt_dir not in sys.path:
        sys.path.insert(0, elt_dir)
    from ingestion.bronze_contract_gate import validate_bronze_schema_contract

    res = validate_bronze_schema_contract()
    print(f"Bronze contract gate PASSED ({res.checked_tables} tables, {res.checked_columns} columns).")
    return 0


def ensure_internal_tls_certs(out_dir: Path) -> None:
    """Generate internal CA & SAN certs cross-platform (bash/openssl or pure-Python cryptography)."""
    if (out_dir / "server.crt").is_file() and (out_dir / "server.key").is_file() and (out_dir / "ca.crt").is_file():
        return
    out_dir.mkdir(parents=True, exist_ok=True)
    bash_bin = shutil.which("bash")
    openssl_bin = shutil.which("openssl")
    sh_script = REPO_ROOT / "deploy" / "tls" / "generate_internal_tls.sh"
    if bash_bin and openssl_bin and sh_script.is_file() and os.name != "nt":
        subprocess.run([bash_bin, str(sh_script), str(out_dir)], cwd=REPO_ROOT, check=True)
        return

    import datetime as _dt
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = _dt.datetime.now(_dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP384R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "eduoss-internal-ca")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(minutes=5))
        .not_valid_after(now + _dt.timedelta(days=825))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA384())
    )

    srv_key = ec.generate_private_key(ec.SECP384R1())
    srv_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "eduoss-internal")])
    san = x509.SubjectAlternativeName(
        [
            *[
                x509.DNSName(h)
                for h in (
                    "sis-postgres",
                    "sis-pgbouncer",
                    "minio",
                    "eduai",
                    "superset",
                    "openmetadata-server",
                    "mlflow",
                    "dagster-webserver",
                    "frappe-frontend",
                    "localhost",
                )
            ],
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]
    )
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_name)
        .issuer_name(ca_name)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(minutes=5))
        .not_valid_after(now + _dt.timedelta(days=365))
        .add_extension(san, critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA384())
    )

    (out_dir / "ca.key").write_bytes(
        ca_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    (out_dir / "ca.crt").write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    (out_dir / "server.key").write_bytes(
        srv_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    (out_dir / "server.crt").write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    if os.name != "nt":
        os.chmod(out_dir / "ca.key", 0o600)
        os.chmod(out_dir / "server.key", 0o600)


def cmd_prod_up(repo_root: Path = REPO_ROOT) -> int:
    _load_env_file(repo_root / ".env")
    py_venv = venv_executable("python", repo_root)
    with StepProgress(
        "edu-oss Production Stack",
        total_steps=2,
        log_path=repo_root / "logs" / "eduoss-prod.log",
    ) as ui:
        with ui.step("Validating environment & internal TLS", done_label="Environment & TLS validated"):
            ui.run([str(py_venv), "scripts/validate_env.py"], cwd=repo_root)
            compose_cmd = ["docker", "compose", "-f", "deploy/docker-compose.prod.yml"]
            if os.getenv("EDUOSS_INTERNAL_TLS", "false").strip().lower() == "true":
                ensure_internal_tls_certs(repo_root / "deploy" / "tls" / "certs")
                compose_cmd.extend(["-f", "deploy/docker-compose.internal-tls.yml"])
            profiles_cfg = {p.strip() for p in os.getenv("COMPOSE_PROFILES", "").split(",") if p.strip()}
            if "gpu" in profiles_cfg:
                _, has_nvidia_rt = detect_nvidia_gpu_and_runtime()
                if has_nvidia_rt and (repo_root / "deploy" / "docker-compose.gpu-nvidia.yml").is_file():
                    compose_cmd.extend(["-f", "deploy/docker-compose.gpu-nvidia.yml"])
            compose_cmd.extend(["up", "-d", "--build"])
        with ui.step("Building & starting production Compose services", done_label="Production stack started"):
            ui.run(compose_cmd, cwd=repo_root)
    return 0


def cmd_demo_up(repo_root: Path = REPO_ROOT, *, scale: str = "full", pull: bool = False, build: bool = False) -> int:
    """Launch the turnkey Portal stack via the unified CLI using the project .venv Python."""
    py_venv = venv_executable("python", repo_root)
    cmd = [str(py_venv), "scripts/demo_stack.py", "up", "--scale", scale]
    if pull:
        cmd.extend(["--pull-policy", "always"])
    if build:
        cmd.append("--build")
    return subprocess.run(cmd, cwd=repo_root, check=False).returncode


def cmd_demo_pull(repo_root: Path = REPO_ROOT) -> int:
    """Force-pull latest prebuilt multi-arch GHCR and upstream images via the unified CLI."""
    py_venv = venv_executable("python", repo_root)
    return subprocess.run([str(py_venv), "scripts/demo_stack.py", "pull"], cwd=repo_root, check=False).returncode


def cmd_stop(repo_root: Path = REPO_ROOT, *, remove_containers: bool = False) -> int:
    """Pause or tear down all Compose stacks and local host processes (preserving volumes)."""
    from scripts.stop_stack import stop_compose_stacks, stop_host_processes

    stop_host_processes()
    stop_compose_stacks(action="down" if remove_containers else "stop", remove_volumes=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-platform edu-oss task runner.")
    parser.add_argument(
        "command",
        choices=(
            "bootstrap",
            "demo-up",
            "demo-pull",
            "stop",
            "down",
            "minio-init",
            "dbt-build",
            "reconcile",
            "smoke-test",
            "clean",
            "reset",
            "distclean",
            "bronze-contract-check",
            "prod-up",
        ),
    )
    parser.add_argument("--scale", choices=("ci", "full"), default="full", help="Synthetic SIS seed scale for demo-up")
    parser.add_argument("--pull", action="store_true", help="Force-pull latest GHCR images during demo-up")
    parser.add_argument("--build", action="store_true", help="Rebuild local Docker images during demo-up")
    parser.add_argument("--confirm", action="store_true", help="Confirm destructive distclean execution")
    parser.add_argument("--rotate-ca", action="store_true", help="Also rotate local demo Root CA during reset")
    args = parser.parse_args(argv)
    dispatch = {
        "bootstrap": lambda: cmd_bootstrap(REPO_ROOT),
        "demo-up": lambda: cmd_demo_up(REPO_ROOT, scale=args.scale, pull=bool(args.pull), build=bool(args.build)),
        "demo-pull": lambda: cmd_demo_pull(REPO_ROOT),
        "stop": lambda: cmd_stop(REPO_ROOT, remove_containers=False),
        "down": lambda: cmd_stop(REPO_ROOT, remove_containers=True),
        "minio-init": lambda: cmd_minio_init(REPO_ROOT),
        "dbt-build": lambda: cmd_dbt_build(REPO_ROOT),
        "reconcile": lambda: cmd_reconcile(REPO_ROOT),
        "smoke-test": cmd_smoke_test,
        "clean": lambda: cmd_clean(REPO_ROOT),
        "reset": lambda: cmd_reset(REPO_ROOT, rotate_ca=bool(args.rotate_ca)),
        "distclean": lambda: cmd_distclean(REPO_ROOT, confirm=bool(args.confirm)),
        "bronze-contract-check": lambda: cmd_bronze_contract_check(REPO_ROOT),
        "prod-up": lambda: cmd_prod_up(REPO_ROOT),
    }
    return dispatch[args.command]()


if __name__ == "__main__":
    sys.exit(main())
