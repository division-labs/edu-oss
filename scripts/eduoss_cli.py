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
    """Bootstrap ``.env`` and provision the local Python 3.12 ``.venv`` via ``uv`` or ``pip``.

    Args:
        repo_root: Repository root directory.

    Returns:
        Exit status code ``0``.
    """
    # Run bootstrap steps under animated progress UI and capture output to `logs/`.
    with StepProgress(
        "edu-oss Environment Bootstrap",
        # Render two sequential steps and write full raw stdout/stderr to bootstrap log.
        total_steps=2,
        log_path=repo_root / "logs" / "eduoss-bootstrap.log",
    ) as ui:
        # Step 1: Seed `.env` from `.env.example` if missing and probe `uv` + `.venv`.
        with ui.step("Checking .env & Python toolchain", done_label=".env & toolchain ready"):
            env_file = repo_root / ".env"
            example_file = repo_root / ".env.example"
            # Copy `.env.example` to `.env` on first run so defaults are populated.
            if not env_file.is_file() and example_file.is_file():
                shutil.copy2(example_file, env_file)
            # Locate `uv` binary and target `.venv/bin/python` (or Windows `.exe`).
            uv_bin = shutil.which("uv")
            py_venv = venv_executable("python", repo_root)

        # Step 2: Provision `.venv` and install all pinned/editable project extras.
        with ui.step("Provisioning Python 3.12 .venv & dependencies", done_label=f"Environment ready at {repo_root / '.venv'}"):
            if uv_bin:
                # Prefer frozen `uv.lock` sync when lockfile exists; fall back to editable install.
                if (repo_root / "uv.lock").is_file():
                    # Sync pinned dependency graph with all phase, ML, and dev extras.
                    ui.run(
                        [uv_bin, "sync", "--frozen", "--extra", "phase1", "--extra", "phase2", "--extra", "phase5", "--extra", "phase6", "--extra", "ml", "--extra", "dev"],
                        cwd=repo_root,
                    )
                else:
                    # Create Python 3.12 venv if missing and install editable extras via `uv pip`.
                    if not py_venv.is_file():
                        ui.run([uv_bin, "venv", ".venv", "--python", "3.12"], cwd=repo_root)
                    # Install editable package with all phase, ML, and dev extras into `.venv`.
                    ui.run(
                        [uv_bin, "pip", "install", "--python", str(py_venv), "-e", ".[phase1,phase2,phase5,phase6,ml,dev]"],
                        cwd=repo_root,
                    )
            else:
                # Fall back to stdlib `venv` + `pip` when `uv` is not installed on host.
                if not py_venv.is_file():
                    ui.run([sys.executable, "-m", "venv", ".venv"], cwd=repo_root)
                # Install editable package using `.venv` pip when `uv` is unavailable.
                pip_bin = venv_executable("pip", repo_root)
                ui.run([str(pip_bin), "install", "-e", ".[phase1,phase2,phase5,phase6,ml,dev]"], cwd=repo_root)
    # Emit explicit venv path only when verbose streaming is active.
    if ui.verbose:
        print(f"Bootstrapped environment in {repo_root / '.venv'}")
    return 0


def cmd_minio_init(repo_root: Path = REPO_ROOT) -> int:
    """Create all EduOSS lakehouse/backup/ML MinIO buckets and enable Gold/Backup versioning.

    Args:
        repo_root: Repository root directory.

    Returns:
        Exit status code ``0``.
    """
    # Import MinIO SDK lazily so non-MinIO subcommands stay lightweight.
    from minio import Minio
    from minio.commonconfig import ENABLED
    from minio.versioningconfig import VersioningConfig

    # Load `.env` and construct MinIO root client from endpoint + secret helpers.
    from scripts.runtime_secrets import get_secret
    _load_env_file(repo_root / ".env")
    endpoint = os.getenv("MINIO_ENDPOINT", "http://localhost:9000")
    secure = endpoint.startswith("https://")
    # Strip scheme and trailing slash before constructing `Minio(host, ...)`.
    host = endpoint.replace("https://", "").replace("http://", "").rstrip("/")
    client = Minio(
        host,
        # Resolve root access and secret keys via `<KEY>_FILE` or env vars.
        access_key=get_secret("MINIO_ROOT_USER", "minioadmin"),
        secret_key=get_secret("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        secure=secure,
    )
    # Enumerate Bronze, Silver, Gold, Backup, ML feature, and ML model buckets.
    buckets = [
        os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze"),
        os.getenv("MINIO_BUCKET_SILVER", "lakehouse-silver"),
        # Gold and immutable backup buckets (versioning enabled below).
        os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold"),
        os.getenv("MINIO_BUCKET_BACKUP", "lakehouse-backups"),
        # ML feature store and MLflow model artifact buckets.
        os.getenv("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features"),
        os.getenv("MINIO_BUCKET_ML_MODELS", "lakehouse-ml-models"),
    ]
    # Idempotently create missing buckets and enable versioning on Gold/Backup/ML buckets.
    for bucket in buckets:
        if not client.bucket_exists(bucket):
            client.make_bucket(bucket)
    # Enable S3 object versioning for Gold, Backup, and ML buckets (skipping Bronze/Silver).
    for bucket in buckets[2:]:
        client.set_bucket_versioning(bucket, VersioningConfig(ENABLED))
    print(f"Initialized MinIO buckets: {', '.join(buckets)}")
    return 0


def cmd_dbt_build(repo_root: Path = REPO_ROOT) -> int:
    """Run ``dbt deps``, ``dbt build``, and ``dbt docs generate`` against the DuckDB lakehouse.

    Args:
        repo_root: Repository root directory.

    Returns:
        Exit status code ``0``.
    """
    # Resolve dbt project path, `.venv` binary, and absolute DuckDB warehouse location.
    dbt_dir = repo_root / "02-elt-and-orchestration" / "university_analytics"
    dbt_bin = venv_executable("dbt", repo_root)
    raw_duck = os.getenv("DUCKDB_PATH", "data/university_lakehouse.duckdb").strip() or "data/university_lakehouse.duckdb"
    # Anchor relative DUCKDB_PATH against repo root and export to dbt subprocess.
    duck_path = Path(raw_duck) if Path(raw_duck).is_absolute() else (repo_root / raw_duck).resolve()
    env = {**os.environ, "DUCKDB_PATH": str(duck_path)}
    # Install dbt packages, build/test all models, and compile docs catalog metadata.
    subprocess.run([str(dbt_bin), "deps"], cwd=dbt_dir, env=env, check=True)
    subprocess.run([str(dbt_bin), "build"], cwd=dbt_dir, env=env, check=True)
    subprocess.run([str(dbt_bin), "docs", "generate", "--no-compile"], cwd=dbt_dir, env=env, check=True)
    return 0


def cmd_reconcile(repo_root: Path = REPO_ROOT) -> int:
    """Run dbt shadow-mart parallel reconciliation macro ``compare_all_shadow_marts``.

    Args:
        repo_root: Repository root directory.

    Returns:
        Exit status code ``0``.
    """
    # Resolve dbt workspace and DuckDB path, then execute reconciliation macro.
    dbt_dir = repo_root / "02-elt-and-orchestration" / "university_analytics"
    dbt_bin = venv_executable("dbt", repo_root)
    raw_duck = os.getenv("DUCKDB_PATH", "data/university_lakehouse.duckdb").strip() or "data/university_lakehouse.duckdb"
    # Convert relative DUCKDB_PATH into absolute path before invoking dbt.
    duck_path = Path(raw_duck) if Path(raw_duck).is_absolute() else (repo_root / raw_duck).resolve()
    env = {**os.environ, "DUCKDB_PATH": str(duck_path)}
    # Ensure `dbt_packages` exist before invoking `compare_all_shadow_marts`.
    subprocess.run([str(dbt_bin), "deps"], cwd=dbt_dir, env=env, check=True)
    subprocess.run([str(dbt_bin), "run-operation", "compare_all_shadow_marts"], cwd=dbt_dir, env=env, check=True)
    return 0


def _resolve_local_ca_verify(repo_root: Path = REPO_ROOT) -> bool | str:
    """Resolve the local demo Root CA bundle path or system trust boolean.

    Args:
        repo_root: Repository root containing optional local CA artifacts.

    Returns:
        CA bundle path string when present, else ``True`` for system trust.
    """
    return resolve_local_ca_verify(repo_root)


def cmd_smoke_test() -> int:
    """Probe local service health endpoints and verify role-scoped EduAI ``/api/history``.

    Returns:
        ``0`` when all endpoints respond HTTP 200/302 and EduAI returns starter queries, else ``1``.

    Raises:
        TypeError: If EduAI ``/api/history`` returns an unexpected payload shape.
    """
    # Disable insecure-cert warnings when probing local Tabularis HTTPS endpoint.
    import requests

    verify_tls = _resolve_local_ca_verify()
    ai_port = os.getenv("IR_AI_PORT", "8502")
    # List all local console health/landing URLs expected in `make start` dev topology.
    endpoints = (
        "http://127.0.0.1:9000/minio/health/live",
        "https://127.0.0.1:8978/healthz",
        # Dagster, OpenMetadata, Superset, Frappe, Zensical Cookbook, and EduAI endpoints.
        "http://127.0.0.1:3000/",
        "http://127.0.0.1:8585/",
        "http://127.0.0.1:8088/health",
        "http://127.0.0.1:8089/api/method/ping",
        # Static Cookbook server and EduAI history probe.
        "http://127.0.0.1:3080/",
        f"http://127.0.0.1:{ai_port}/api/history",
    )
    # Probe each endpoint sequentially and abort with exit code 1 on any non-200/302 status.
    for url in endpoints:
        # Catch socket/connection errors as HTTP 000 so smoke test reports clean failures.
        try:
            # Verify HTTPS endpoints against the local CA bundle without following login redirects.
            resp = requests.get(
                url,
                verify=verify_tls if url.startswith("https://") else True,
                # Disable redirects so OIDC login redirects surface as HTTP 302 within a bounded timeout.
                allow_redirects=False,
                timeout=5,
            )
            # Capture the raw HTTP status code from the non-redirected probe response.
            code = resp.status_code
        except requests.RequestException:
            code = 0
        # Print aligned status line and fail fast if any endpoint is down.
        print(f"  {url:<48} -> HTTP {code:03d}")
        if code not in (200, 302):
            return 1

    # Verify EduAI role header propagation returns valid role-scoped starter prompts.
    rls = requests.get(
        f"http://127.0.0.1:{ai_port}/api/history",
        headers={"X-Eduoss-Role": "dean_eng_user"},
        timeout=5,
    )
    # Validate JSON structure returned for `dean_eng_user` starter queries.
    rls.raise_for_status()
    payload = rls.json()
    # Confirm `starters` list is present in JSON payload before returning success.
    if not isinstance(payload.get("starters"), list):
        raise TypeError("Unexpected EduAI /api/history response payload.")
    print("  EduAI role-scoped /api/history check            -> OK")
    return 0


def clean_runtime_data(repo_root: Path = REPO_ROOT) -> None:
    """Remove all local runtime DuckDB snapshots, exports, staging folders, and logs.

    Args:
        repo_root: Repository root directory containing ``data/`` and runtime logs.
    """
    # Clear runtime DuckDB files, WAL journals, markers, and regenerable subdirectories under `data/`.
    data_dir = repo_root / "data"
    if data_dir.is_dir():
        # Delete main/BI DuckDB files and WAL journals without removing directory itself.
        for pattern in ("*.duckdb", "*.duckdb.wal"):
            for fp in data_dir.glob(pattern):
                fp.unlink(missing_ok=True)
        # Remove synthetic marker, exported artifacts, cookbook build output, and `dlt` staging dirs.
        for rel in (".synthetic_initialized",):
            (data_dir / rel).unlink(missing_ok=True)
        for rel_dir in ("bi", "analyst", "cookbook", "audit", "exports", ".dlt-staging", ".tmp"):
            shutil.rmtree(data_dir / rel_dir, ignore_errors=True)
    # Remove local runtime log and root/nested Dagster state directories.
    for rel in (
        "logs",
        ".dagster",
        # Also remove nested ELT Dagster and scratch data directories.
        "02-elt-and-orchestration/.dagster",
        "02-elt-and-orchestration/data",
    ):
        shutil.rmtree(repo_root / rel, ignore_errors=True)


def cmd_clean(repo_root: Path = REPO_ROOT) -> int:
    """Remove local Python, linter, test, and dbt caches without touching data or .env.

    Args:
        repo_root: Repository root directory.

    Returns:
        Exit status code ``0``.
    """
    # Enumerate cache, Cookbook build output, and dbt target/log directories safe to remove.
    targets = (
        repo_root / ".pytest_cache",
        repo_root / ".ruff_cache",
        repo_root / ".mypy_cache",
        # Include regenerable host-mode Cookbook output and dbt compiled artifacts.
        repo_root / "data" / "cookbook",
        repo_root / "02-elt-and-orchestration" / "university_analytics" / "target",
        repo_root / "02-elt-and-orchestration" / "university_analytics" / "logs",
    )
    # Delete each cache directory if present on disk.
    for target in targets:
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
    # Remove dbt user telemetry cookie and recursive `__pycache__` trees outside `.venv`/`.git`.
    user_yml = repo_root / "02-elt-and-orchestration" / "university_analytics" / ".user.yml"
    user_yml.unlink(missing_ok=True)
    for pycache in repo_root.rglob("__pycache__"):
        # Skip virtual environment and Git internals while pruning repository bytecode caches.
        if ".venv" in pycache.parts or ".git" in pycache.parts:
            continue
        shutil.rmtree(pycache, ignore_errors=True)
    # Report completion so callers see what cache categories were wiped.
    print("Local caches cleared (.pytest_cache, .ruff_cache, dbt target/logs, __pycache__).")
    return 0


def cmd_reset(repo_root: Path = REPO_ROOT, *, rotate_ca: bool = False) -> int:
    """Factory reset: stop stacks, remove Compose volumes, clear local data/ and logs/ (keeps .venv & .env).

    Args:
        repo_root: Repository root directory.
        rotate_ca: When ``True``, also remove local demo Root CA files and stale macOS trust entries.

    Returns:
        Exit status code ``0``.
    """
    # Stop host processes, remove all Compose volumes, and clear local runtime data/logs.
    from scripts.stop_stack import stop_compose_stacks, stop_host_processes

    stop_host_processes()
    stop_compose_stacks(action="down", remove_volumes=True)
    clean_runtime_data(repo_root)
    # Optionally rotate the local demo Root CA keypair and macOS keychain entries.
    if rotate_ca:
        from scripts.demo_stack import DEFAULT_DEMO_TLS_DIR, _cleanup_stale_macos_demo_ca_certs

        _cleanup_stale_macos_demo_ca_certs(keep_cert=None)
        tls_dir = Path(os.getenv("EDUOSS_DEMO_TLS_DIR") or DEFAULT_DEMO_TLS_DIR).expanduser()
        # Unlink local demo Root CA certificate, private key, and Caddy PKI snippet.
        for fname in ("root.crt", "root.key", "demo-pki.caddy"):
            (tls_dir / fname).unlink(missing_ok=True)
    print("Factory reset complete (containers, volumes, DuckDB snapshots, exports, and logs cleared).")
    return 0


def cmd_distclean(repo_root: Path = REPO_ROOT, *, confirm: bool = False) -> int:
    """Restore repository to an exact fresh git-clone state (reset + git clean -fdx; guarded by --confirm).

    Args:
        repo_root: Repository root directory.
        confirm: When ``False``, runs a non-destructive ``git clean -fdxn`` preview only.

    Returns:
        Exit status code ``0``.
    """
    # Default to a non-destructive preview so operators never accidentally wipe `.env` or data.
    if not confirm:
        preview = subprocess.run(
            ["git", "clean", "-fdxn"],
            # Run git clean dry-run from repository root and capture stdout safely.
            cwd=repo_root,
            capture_output=True,
            # Capture UTF-8 preview output without failing if no untracked paths exist.
            text=True,
            check=False,
        )
        print("DRY RUN — `make distclean CONFIRM=1` will stop containers, wipe Docker volumes, and delete:")
        out = preview.stdout.strip()
        # Print each candidate path or note when the repository is already clean.
        print(out if out else "  (no untracked or ignored files found)")
        print("\nRe-run with `make distclean CONFIRM=1` (or `python scripts/eduoss_cli.py distclean --confirm`) to proceed.")
        return 0

    # Stop containers/volumes first, then remove all untracked and ignored files via `git clean -fdx`.
    cmd_reset(repo_root, rotate_ca=True)
    subprocess.run(["git", "clean", "-fdx"], cwd=repo_root, check=True)
    print("Distclean complete: repository restored to exact fresh git-clone state.")
    return 0


def cmd_bronze_contract_check(repo_root: Path = REPO_ROOT) -> int:
    """Run the pre-dbt Bronze schema contract gate validation.

    Args:
        repo_root: Repository root directory.

    Returns:
        Exit status code ``0``.
    """
    # Ensure `02-elt-and-orchestration` is importable before loading contract gate.
    elt_dir = str(repo_root / "02-elt-and-orchestration")
    if elt_dir not in sys.path:
        sys.path.insert(0, elt_dir)
    from ingestion.bronze_contract_gate import validate_bronze_schema_contract

    # Execute Bronze contract validation and print checked table/column counts.
    res = validate_bronze_schema_contract()
    print(f"Bronze contract gate PASSED ({res.checked_tables} tables, {res.checked_columns} columns).")
    return 0


def ensure_internal_tls_certs(out_dir: Path) -> None:
    """Generate internal CA & SAN certs cross-platform (bash/openssl or pure-Python cryptography).

    Args:
        out_dir: Target directory for ``ca.crt``, ``ca.key``, ``server.crt``, and ``server.key``.
    """
    # Return immediately when server certificate, private key, and CA cert already exist.
    if (out_dir / "server.crt").is_file() and (out_dir / "server.key").is_file() and (out_dir / "ca.crt").is_file():
        return
    out_dir.mkdir(parents=True, exist_ok=True)
    # Prefer shell/OpenSSL generator on POSIX hosts when available.
    bash_bin = shutil.which("bash")
    openssl_bin = shutil.which("openssl")
    sh_script = REPO_ROOT / "deploy" / "tls" / "generate_internal_tls.sh"
    # Invoke shell script when running POSIX with `bash` + `openssl`; otherwise use Python fallback.
    if bash_bin and openssl_bin and sh_script.is_file() and os.name != "nt":
        subprocess.run([bash_bin, str(sh_script), str(out_dir)], cwd=REPO_ROOT, check=True)
        return

    # Pure-Python fallback using ECDSA P-384 (`SECP384R1`) + SHA-384 for Windows or minimal hosts.
    import datetime as _dt
    import ipaddress

    # Import cryptography primitives lazily so routine CLI runs stay fast.
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    # Generate internal ECDSA P-384 Certificate Authority keypair and self-signed root cert.
    now = _dt.datetime.now(_dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP384R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "eduoss-internal-ca")])
    # Build self-signed root CA certificate valid for 825 days.
    ca_cert = (
        x509.CertificateBuilder()
        # Set identical subject/issuer for self-signed internal CA root.
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        # Backdate `not_valid_before` by 5 minutes to tolerate container clock skew.
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(minutes=5))
        .not_valid_after(now + _dt.timedelta(days=825))
        # Mark CA basic constraints critical and sign with SHA-384.
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA384())
    )

    # Generate internal service leaf keypair and SAN list covering all container hostnames.
    srv_key = ec.generate_private_key(ec.SECP384R1())
    srv_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "eduoss-internal")])
    # Populate SubjectAlternativeName DNS entries and loopback IP for mTLS verification.
    san = x509.SubjectAlternativeName(
        [
            *[
                x509.DNSName(h)
                # Enumerate all internal Compose service DNS names plus localhost/127.0.0.1.
                for h in (
                    "sis-postgres",
                    "sis-pgbouncer",
                    "minio",
                    # BI, governance, ML, Dagster, and Frappe internal container hostnames.
                    "eduai",
                    "superset",
                    "openmetadata-server",
                    "mlflow",
                    # Workflow engine, helpdesk frontend, and loopback alias.
                    "dagster-webserver",
                    "frappe-frontend",
                    "localhost",
                )
            ],
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]
    )
    # Sign internal leaf certificate with both ServerAuth and ClientAuth (mTLS) EKUs.
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_name)
        .issuer_name(ca_name)
        # Bind leaf public key, random serial number, and 1-year validity window.
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(minutes=5))
        .not_valid_after(now + _dt.timedelta(days=365))
        # Attach SubjectAlternativeName and serverAuth+clientAuth ExtendedKeyUsage.
        .add_extension(san, critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False,
        )
        # Sign leaf certificate using internal ECDSA P-384 CA key and SHA-384.
        .sign(ca_key, hashes.SHA384())
    )

    # Write CA and server PEM files and restrict private key permissions to 0600 on POSIX.
    (out_dir / "ca.key").write_bytes(
        # Encode CA private key in unencrypted PKCS#8 PEM format for internal services.
        ca_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    (out_dir / "ca.crt").write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    # Persist server private key and signed leaf certificate PEM artifacts.
    (out_dir / "server.key").write_bytes(
        # Encode server leaf private key in unencrypted PKCS#8 PEM format.
        srv_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    (out_dir / "server.crt").write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    # Enforce 0600 permissions on private keys on POSIX systems.
    if os.name != "nt":
        os.chmod(out_dir / "ca.key", 0o600)
        os.chmod(out_dir / "server.key", 0o600)


def cmd_prod_up(repo_root: Path = REPO_ROOT) -> int:
    """Validate production environment, ensure internal TLS certs if enabled, and start Compose.

    Args:
        repo_root: Repository root directory.

    Returns:
        Exit status code ``0``.
    """
    # Load `.env` and resolve `.venv` Python interpreter before running preflight validation.
    _load_env_file(repo_root / ".env")
    py_venv = venv_executable("python", repo_root)
    # Execute validation and Compose startup inside a 2-step progress UI.
    with StepProgress(
        "edu-oss Production Stack",
        # Render two sequential steps and capture verbose Compose build logs to disk.
        total_steps=2,
        log_path=repo_root / "logs" / "eduoss-prod.log",
    ) as ui:
        # Step 1: Validate `.env` secrets/OIDC and assemble Compose overlay flags.
        with ui.step("Validating environment & internal TLS", done_label="Environment & TLS validated"):
            ui.run([str(py_venv), "scripts/validate_env.py"], cwd=repo_root)
            # Base production Compose manifest before optional TLS and GPU overlays.
            compose_cmd = ["docker", "compose", "-f", "deploy/docker-compose.prod.yml"]
            # Enable internal TLS Compose overlay and generate certs when requested.
            if os.getenv("EDUOSS_INTERNAL_TLS", "false").strip().lower() == "true":
                ensure_internal_tls_certs(repo_root / "deploy" / "tls" / "certs")
                compose_cmd.extend(["-f", "deploy/docker-compose.internal-tls.yml"])
            # Attach NVIDIA GPU Compose overlay only when `gpu` profile and runtime are present.
            profiles_cfg = {p.strip() for p in os.getenv("COMPOSE_PROFILES", "").split(",") if p.strip()}
            if "gpu" in profiles_cfg:
                _, has_nvidia_rt = detect_nvidia_gpu_and_runtime()
                # Append NVIDIA GPU Compose overlay only when container runtime is installed.
                if has_nvidia_rt and (repo_root / "deploy" / "docker-compose.gpu-nvidia.yml").is_file():
                    compose_cmd.extend(["-f", "deploy/docker-compose.gpu-nvidia.yml"])
            compose_cmd.extend(["up", "-d", "--build"])
        # Step 2: Build and start detached production Compose stack.
        with ui.step("Building & starting production Compose services", done_label="Production stack started"):
            ui.run(compose_cmd, cwd=repo_root)
    return 0


def cmd_demo_up(repo_root: Path = REPO_ROOT, *, scale: str = "full", pull: bool = False, build: bool = False) -> int:
    """Launch the turnkey Portal stack via the unified CLI using the project .venv Python.

    Args:
        repo_root: Repository root directory.
        scale: Synthetic seed scale (``"ci"`` or ``"full"``).
        pull: When ``True``, pass ``--pull-policy always`` to refresh GHCR images.
        build: When ``True``, pass ``--build`` to rebuild custom images locally.

    Returns:
        Subprocess exit code from ``scripts/demo_stack.py``.
    """
    # Build demo_stack.py command inside the bootstrapped virtual environment.
    py_venv = venv_executable("python", repo_root)
    cmd = [str(py_venv), "scripts/demo_stack.py", "up", "--scale", scale]
    if pull:
        cmd.extend(["--pull-policy", "always"])
    # Forward optional local image rebuild flag and return the launcher exit code.
    if build:
        cmd.append("--build")
    return subprocess.run(cmd, cwd=repo_root, check=False).returncode


def cmd_demo_pull(repo_root: Path = REPO_ROOT) -> int:
    """Force-pull latest prebuilt multi-arch GHCR and upstream images via the unified CLI.

    Args:
        repo_root: Repository root directory.

    Returns:
        Subprocess exit code from ``scripts/demo_stack.py pull``.
    """
    # Invoke demo_stack.py pull via the project venv Python executable.
    py_venv = venv_executable("python", repo_root)
    return subprocess.run([str(py_venv), "scripts/demo_stack.py", "pull"], cwd=repo_root, check=False).returncode


def cmd_stop(repo_root: Path = REPO_ROOT, *, remove_containers: bool = False) -> int:
    """Pause or tear down all Compose stacks and local host processes (preserving volumes).

    Args:
        repo_root: Repository root directory.
        remove_containers: When ``True``, run ``down`` instead of ``stop`` (still preserving volumes).

    Returns:
        Exit status code ``0``.
    """
    # Stop local Dagster/EduAI processes and stop or remove Compose containers across all profiles.
    from scripts.stop_stack import stop_compose_stacks, stop_host_processes

    stop_host_processes()
    stop_compose_stacks(action="down" if remove_containers else "stop", remove_volumes=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point dispatching cross-platform Makefile subcommands.

    Args:
        argv: Optional CLI argument list for test invocation.

    Returns:
        Exit status code from the selected subcommand.
    """
    # Parse subcommand choice and dispatch to the matching handler.
    parser = argparse.ArgumentParser(description="Cross-platform edu-oss task runner.")
    # Restrict positional `command` to supported Makefile-backed lifecycle targets.
    parser.add_argument(
        "command",
        choices=(
            # Turnkey Portal and environment bootstrap/teardown verbs.
            "bootstrap",
            "demo-up",
            "demo-pull",
            # Pause or remove containers across all profiles without deleting volumes.
            "stop",
            "down",
            # Data lakehouse setup, dbt build, reconciliation, and health smoke tests.
            "minio-init",
            "dbt-build",
            "reconcile",
            "smoke-test",
            # Cleanup, factory reset, and full fresh-clone distclean verbs.
            "clean",
            "reset",
            "distclean",
            # Pre-dbt Bronze contract gate and production/standup launcher.
            "bronze-contract-check",
            "prod-up",
        ),
    )
    # Register optional CLI flags shared by `demo-up`, `reset`, and `distclean`.
    parser.add_argument("--scale", choices=("ci", "full"), default="full", help="Synthetic SIS seed scale for demo-up")
    parser.add_argument("--pull", action="store_true", help="Force-pull latest GHCR images during demo-up")
    parser.add_argument("--build", action="store_true", help="Rebuild local Docker images during demo-up")
    # Guard destructive `distclean` and CA-rotation reset options behind explicit flags.
    parser.add_argument("--confirm", action="store_true", help="Confirm destructive distclean execution")
    parser.add_argument("--rotate-ca", action="store_true", help="Also rotate local demo Root CA during reset")
    args = parser.parse_args(argv)
    # Map CLI subcommand names to repository-scoped handler callables.
    dispatch = {
        "bootstrap": lambda: cmd_bootstrap(REPO_ROOT),
        # Turnkey Portal launch, GHCR pull, and graceful container pause/teardown verbs.
        "demo-up": lambda: cmd_demo_up(REPO_ROOT, scale=args.scale, pull=bool(args.pull), build=bool(args.build)),
        "demo-pull": lambda: cmd_demo_pull(REPO_ROOT),
        "stop": lambda: cmd_stop(REPO_ROOT, remove_containers=False),
        "down": lambda: cmd_stop(REPO_ROOT, remove_containers=True),
        # MinIO bucket provisioning, dbt build, shadow reconciliation, and smoke checks.
        "minio-init": lambda: cmd_minio_init(REPO_ROOT),
        "dbt-build": lambda: cmd_dbt_build(REPO_ROOT),
        "reconcile": lambda: cmd_reconcile(REPO_ROOT),
        "smoke-test": cmd_smoke_test,
        # Cleanup, factory reset, full fresh-clone distclean, Bronze contract gate, and prod launch.
        "clean": lambda: cmd_clean(REPO_ROOT),
        "reset": lambda: cmd_reset(REPO_ROOT, rotate_ca=bool(args.rotate_ca)),
        "distclean": lambda: cmd_distclean(REPO_ROOT, confirm=bool(args.confirm)),
        # Pre-dbt Bronze schema contract validation and standup/production launch.
        "bronze-contract-check": lambda: cmd_bronze_contract_check(REPO_ROOT),
        "prod-up": lambda: cmd_prod_up(REPO_ROOT),
    }
    return dispatch[args.command]()


if __name__ == "__main__":
    sys.exit(main())
