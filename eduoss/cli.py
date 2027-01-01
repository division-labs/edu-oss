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

from eduoss.core.console_ui import StepProgress
from eduoss.core.env import (
    detect_nvidia_gpu_and_runtime,
    resolve_local_ca_verify,
    uses_local_postgres_ods,
    venv_bin_dir,
    venv_executable,
)
from eduoss.core.env import load_env_defaults as _load_env_file

__all__ = ["cmd_bootstrap", "cmd_prod_up", "ensure_internal_tls_certs", "main", "venv_bin_dir", "venv_executable"]


def _unhide_macos_venv_pth_files(repo_root: Path) -> None:
    """Clear macOS UF_HIDDEN on .venv site-packages *.pth files so Python 3.12 site.py loads editable paths.

    Args:
        repo_root: Repository root directory containing `.venv`.
    """
    # Skip immediately on non-macOS hosts where BSD file flags do not exist.
    if sys.platform != "darwin":
        return
    import stat

    # Resolve the BSD UF_HIDDEN bitmask and `os.chflags` safely on Python 3.12.
    uf_hidden = int(getattr(stat, "UF_HIDDEN", 0x8000))
    chflags_fn = getattr(os, "chflags", None)
    if chflags_fn is None:
        return
    # Verify `.venv` exists before scanning site-packages `.pth` files.
    venv_dir = repo_root / ".venv"
    if not venv_dir.is_dir():
        return
    # Strip the hidden flag from every `.pth` file so CPython processes editable installs.
    for pth in venv_dir.glob("lib/python*/site-packages/*.pth"):
        try:
            # Clear `UF_HIDDEN` bit via `os.chflags` only when currently set.
            st_flags = int(getattr(pth.stat(), "st_flags", 0))
            if st_flags & uf_hidden:
                chflags_fn(pth, st_flags & ~uf_hidden)
        except OSError:
            # Ignore permission or transient filesystem errors on individual `.pth` files.
            continue


def cmd_bootstrap(repo_root: Path = REPO_ROOT, *, remote_qa: bool = False) -> int:
    """Create ``.venv`` via ``uv`` (or stdlib ``venv``) and seed ``.env`` from ``.env.example``.

    Args:
        repo_root: Repository root directory.
        remote_qa: When ``True``, install only the thin ``remote-qa`` client extra without copying ``.env``.

    Returns:
        Exit status code ``0``.
    """
    # Select lightweight remote-qa dependencies or full platform/dev extras.
    extras = ("remote-qa",) if remote_qa else ("phase1", "phase2", "phase5", "phase6", "ml", "dev")
    with StepProgress(
        # Label progress banner cleanly for remote client vs. full host bootstrap.
        "edu-oss Remote QA Client Bootstrap" if remote_qa else "edu-oss Environment Bootstrap",
        total_steps=2,
        log_path=repo_root / "logs" / "eduoss-bootstrap.log",
    ) as ui:
        # Step 1: Seed `.env` from `.env.example` on host installs and probe `uv` + `.venv`.
        with ui.step("Checking .env & Python toolchain", done_label=".env & toolchain ready"):
            env_file = repo_root / ".env"
            example_file = repo_root / ".env.example"
            # Skip creating `.env` on thin remote QA laptops that never run local containers.
            if not remote_qa and not env_file.is_file() and example_file.is_file():
                shutil.copy2(example_file, env_file)
            # Locate `uv` binary and target `.venv/bin/python` (or Windows `.exe`).
            uv_bin = shutil.which("uv")
            py_venv = venv_executable("python", repo_root)

        # Describe the selected extra set before invoking `uv` or `pip`.
        step_label = (
            "Provisioning lightweight remote-qa .venv (remote certification client deps)"
            if remote_qa
            else "Provisioning Python 3.12 .venv & dependencies"
        )
        # Step 2: Provision `.venv` dependencies from `uv.lock` or editable fallback.
        with ui.step(step_label, done_label=f"Environment ready at {repo_root / '.venv'}"):
            if uv_bin:
                # Prefer frozen `uv.lock` sync when lockfile exists; fall back to editable install.
                if (repo_root / "uv.lock").is_file():
                    extra_flags: list[str] = []
                    # Expand selected optional extras into `--extra <name>` CLI flags.
                    for ex in extras:
                        extra_flags.extend(["--extra", ex])
                    ui.run([uv_bin, "sync", "--frozen", *extra_flags], cwd=repo_root)
                else:
                    # Create Python 3.12 venv if missing and install editable extras via `uv pip`.
                    if not py_venv.is_file():
                        ui.run([uv_bin, "venv", ".venv", "--python", "3.12"], cwd=repo_root)
                    # Install editable package with selected extras into `.venv`.
                    ui.run(
                        [uv_bin, "pip", "install", "--python", str(py_venv), "-e", f".[{','.join(extras)}]"],
                        cwd=repo_root,
                    )
            else:
                # Fall back to stdlib `venv` + `pip` when `uv` is not installed on host.
                if not py_venv.is_file():
                    ui.run([sys.executable, "-m", "venv", ".venv"], cwd=repo_root)
                # Install editable package using `.venv` pip when `uv` is unavailable.
                pip_bin = venv_executable("pip", repo_root)
                ui.run([str(pip_bin), "install", "-e", f".[{','.join(extras)}]"], cwd=repo_root)
            _unhide_macos_venv_pth_files(repo_root)
    # Emit summary path in verbose mode and return exit code 0.
    if ui.verbose:
        print(f"Bootstrapped environment in {repo_root / '.venv'}")
    return 0


def _trigger_dagster_job_if_running(
    repo_root: Path,
    job_name: str = "eduoss_daily_elt_job",
    *,
    wait: bool = True,
    timeout_s: int = 900,
) -> tuple[str, str] | None:
    """If Compose Dagster is running, launch ``job_name`` via GraphQL so QueuedRunCoordinator serializes writes.

    Args:
        repo_root: Repository root directory (reserved for interface parity).
        job_name: Target Dagster job identifier to launch.
        wait: When ``True``, poll Dagster GraphQL until the run reaches a terminal status.
        timeout_s: Maximum wall-clock seconds to wait for run completion.

    Returns:
        Tuple of ``(run_id, status)`` when Compose Dagster handled the run, else ``None``.
    """
    # Import Compose network helpers lazily so pure-CLI commands avoid extra overhead.
    from eduoss.core.env import detect_active_compose_project, run_in_app_network

    # Return None immediately when no Compose Dagster stack is active on this host.
    _ = repo_root
    project = detect_active_compose_project()
    if not project:
        return None
    # Normalize the configured Dagster path prefix and assemble the container-internal GraphQL URL.
    dagster_prefix = os.getenv("DAGSTER_PATH_PREFIX", "/dagster").strip()
    if dagster_prefix and not dagster_prefix.startswith("/"):
        dagster_prefix = "/" + dagster_prefix
    # Resolve the container-internal Dagster base URL from the canonical route registry.
    from eduoss.core.urls import resolve_internal_service_url

    gql_url = f"{resolve_internal_service_url('dagster')}{dagster_prefix}/graphql"
    # Build inline Python GraphQL launcher script executed inside the Compose application network.
    probe = (
        "import json, os, sys, time, requests\n"
        f"url = {gql_url!r}\n"
        "loc_q = '{ workspaceOrError { ... on Workspace { locationEntries { name locationOrLoadError { ... on RepositoryLocation { repositories { name } } } } } } }'\n"
        "r = requests.post(url, json={'query': loc_q}, timeout=15)\n"
        "r.raise_for_status()\n"
        "entries = r.json()['data']['workspaceOrError']['locationEntries']\n"
        "loc = entries[0]['name']\n"
        "repo = entries[0]['locationOrLoadError']['repositories'][0]['name']\n"
        "mut = 'mutation($ep: ExecutionParams!) { launchRun(executionParams: $ep) { __typename ... on LaunchRunSuccess { run { runId status } } ... on PythonError { message } } }'\n"
        f"vars = {{'ep': {{'selector': {{'repositoryLocationName': loc, 'repositoryName': repo, 'jobName': {job_name!r}}}}}}}\n"
        "res = requests.post(url, json={'query': mut, 'variables': vars}, timeout=20)\n"
        "res.raise_for_status()\n"
        "lr = res.json()['data']['launchRun']\n"
        "assert lr['__typename'] == 'LaunchRunSuccess', lr\n"
        "run_id = lr['run']['runId']\n"
        "status = lr['run']['status']\n"
        f"if {wait!r}:\n"
        f"    deadline = time.monotonic() + {int(timeout_s)}\n"
        "    sq = 'query($id: ID!) { runOrError(runId: $id) { ... on Run { status } } }'\n"
        "    while status in {'QUEUED', 'NOT_STARTED', 'STARTING', 'STARTED'} and time.monotonic() < deadline:\n"
        "        time.sleep(3)\n"
        "        sr = requests.post(url, json={'query': sq, 'variables': {'id': run_id}}, timeout=15)\n"
        "        sr.raise_for_status()\n"
        "        status = sr.json()['data']['runOrError']['status']\n"
        "print(f'{run_id}:{status}')\n"
    )
    # Run the GraphQL launcher inside the active Compose network so DuckDB writes stay serialized.
    res = run_in_app_network(project, ["python", "-c", probe], timeout=max(45, timeout_s + 30))
    if res.returncode != 0:
        raise RuntimeError(f"Dagster GraphQL launchRun failed: {res.stderr.strip() or res.stdout.strip()}")
    # Parse final `<run_id>:<status>` line emitted by the GraphQL probe script.
    last_line = (res.stdout.strip().splitlines() or ["launched:UNKNOWN"])[-1]
    run_id, _, run_status = last_line.partition(":")
    return run_id, run_status or "UNKNOWN"


def cmd_dbt_build(repo_root: Path = REPO_ROOT, *, direct: bool = False, wait: bool = True) -> int:
    """Run unified dbt build using identical connector args as Dagster, or dispatch to Compose Dagster.

    Args:
        repo_root: Repository root directory.
        direct: When ``True``, bypass Compose Dagster detection and execute ``dbt`` directly on host.
        wait: When ``True``, wait for Compose Dagster run completion and check terminal status.

    Returns:
        Exit status code (``0`` on success, ``1`` on failed Dagster run).
    """
    # Prefer dispatching through Compose Dagster when running so QueuedRunCoordinator avoids DuckDB locks.
    if not direct:
        dispatched = _trigger_dagster_job_if_running(repo_root, wait=wait)
        if dispatched is not None:
            run_id, run_status = dispatched
            # Report remote Dagster run status and fail if synchronous wait observed non-SUCCESS.
            print(f"Compose Dagster run {run_id} finished with status={run_status}.")
            if wait and run_status != "SUCCESS":
                return 1
            return 0

    # Ensure ELT connector router is importable so host builds share Dagster's exact dbt CLI flags.
    elt_dir = str(repo_root / "02-elt-and-orchestration")
    if elt_dir not in sys.path:
        sys.path.insert(0, elt_dir)
    from ingestion.connectors.router import build_dbt_cli_args, load_connector_config

    # Load active connector config and build deterministic dbt build arguments and environment.
    cfg = load_connector_config()
    dbt_args = build_dbt_cli_args(cfg)
    dbt_dir = repo_root / "02-elt-and-orchestration" / "university_analytics"
    dbt_bin = venv_executable("dbt", repo_root)
    # Bind explicit DUCKDB_PATH so dbt targets the exact configured lakehouse database file.
    env = {**os.environ, "DUCKDB_PATH": str(cfg.duckdb_path)}
    # Install dbt packages, build/test all models, and compile docs catalog metadata.
    subprocess.run([str(dbt_bin), "deps"], cwd=dbt_dir, env=env, check=True)
    subprocess.run([str(dbt_bin), *dbt_args], cwd=dbt_dir, env=env, check=True)
    subprocess.run([str(dbt_bin), "docs", "generate", "--no-compile"], cwd=dbt_dir, env=env, check=True)
    return 0


def cmd_reconcile(
    repo_root: Path = REPO_ROOT,
    *,
    legacy_schema: str = "",
    legacy_db: str = "",
    legacy_sql_uri: str = "",
    offramp: str = "",
    marts: str = "",
    strict: bool = False,
) -> int:
    """Run the contract-driven reconciliation engine against DuckDB and optional legacy baselines.

    Args:
        repo_root: Repository root directory (reserved for CLI handler symmetry).
        legacy_schema: Optional legacy schema name inside the same DuckDB database.
        legacy_db: Optional path to an external baseline DuckDB database file.
        legacy_sql_uri: Optional read-only SQLAlchemy URI for external SQL reporting DB baselines.
        offramp: Optional directory containing baseline Parquet/CSV mart exports.
        marts: Optional comma-separated list of mart names to reconcile.
        strict: When ``True``, exit ``1`` if any mart variance or check failure occurs.

    Returns:
        Exit status code (``0`` on pass/advisory, ``1`` on missing DB or strict failure).
    """
    # Import reconciliation engine lazily to keep CLI startup lightweight.
    from eduoss.governance.reconcile import run_reconciliation

    try:
        # Resolve CLI flag overrides with fallback to environment variables (`LEGACY_*`, `OFFRAMP`, `MARTS`).
        report = run_reconciliation(
            legacy_schema=legacy_schema or os.getenv("LEGACY_SCHEMA", ""),
            legacy_db=Path(legacy_db).expanduser() if legacy_db.strip() else (
                Path(os.getenv("LEGACY_DB", "")).expanduser() if os.getenv("LEGACY_DB", "").strip() else None
            ),
            # Forward optional SQLAlchemy URI and offramp directory baseline overrides.
            legacy_sql_uri=legacy_sql_uri or os.getenv("LEGACY_SQL_URI", ""),
            offramp_dir=Path(offramp).expanduser() if offramp.strip() else (
                Path(os.getenv("OFFRAMP", "")).expanduser() if os.getenv("OFFRAMP", "").strip() else None
            ),
            # Split comma-delimited mart filters and resolve strict exit enforcement flag.
            marts=tuple(m.strip() for m in (marts or os.getenv("MARTS", "")).split(",") if m.strip()),
            strict=bool(strict or os.getenv("STRICT", "").strip().lower() in {"1", "true", "yes"}),
        )
    except FileNotFoundError as exc:
        # Surface actionable setup hint when the lakehouse DuckDB file has not been built yet.
        print(f"Reconciliation skipped/failed: {exc} (run `make seed && make dbt-build` first).")
        return 1
    # Print concise reconciliation summary and enforce non-zero exit under strict mode on FAIL.
    print(report.format_summary())
    if report.strict and report.overall_status == "FAIL":
        return 1
    return 0


def _resolve_local_ca_verify(repo_root: Path = REPO_ROOT) -> bool | str:
    """Resolve the local demo Root CA bundle path or system trust boolean.

    Args:
        repo_root: Repository root containing optional local CA artifacts.

    Returns:
        CA bundle path string when present, else ``True`` for system trust.
    """
    return resolve_local_ca_verify(repo_root)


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
    # Remove all Compose containers/volumes and clear local runtime data/logs.
    from eduoss.ops.stop_stack import stop_compose_stacks

    stop_compose_stacks(action="down", remove_volumes=True)
    clean_runtime_data(repo_root)
    # Optionally rotate the local demo Root CA keypair and macOS keychain entries.
    if rotate_ca:
        from eduoss.ops.stack import DEFAULT_DEMO_TLS_DIR, _cleanup_stale_macos_demo_ca_certs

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
        print("\nRe-run with `make distclean CONFIRM=1` (or `python -m eduoss distclean --confirm`) to proceed.")
        return 0

    # Stop containers/volumes first, then remove all untracked and ignored files via `git clean -fdx`.
    cmd_reset(repo_root, rotate_ca=True)
    subprocess.run(["git", "clean", "-fdx"], cwd=repo_root, check=True)
    print("Distclean complete: repository restored to exact fresh git-clone state.")
    return 0


def cmd_bronze_contract_check(
    repo_root: Path = REPO_ROOT,
    *,
    probe: bool = False,
    scaffold: str = "",
    out_dir: str = "",
    erp: str = "",
) -> int:
    """Run Bronze contract validation, read-only upstream probing, or adapter scaffolding.

    Args:
        repo_root: Repository root directory.
        probe: When ``True``, execute read-only upstream schema probing.
        scaffold: Optional ERP slug to scaffold starter adapter views and crosswalks.
        out_dir: Optional output directory override for scaffolded files.
        erp: Optional ERP override when running upstream probes.

    Returns:
        Exit status code (``0`` on success, ``1`` on probe gaps).
    """
    # Ensure `02-elt-and-orchestration` is importable before loading contract gate.
    elt_dir = str(repo_root / "02-elt-and-orchestration")
    if elt_dir not in sys.path:
        sys.path.insert(0, elt_dir)
    # Import Bronze contract gate and connector config loader lazily.
    from ingestion.bronze_contract_gate import (
        probe_upstream_sources,
        # Import scaffolding and validation helpers from the Bronze contract gate module.
        scaffold_adapter_files,
        validate_bronze_schema_contract,
    )
    from ingestion.connectors.router import load_connector_config

    # Handle adapter scaffolding mode when `--scaffold <erp>` was passed.
    if scaffold.strip():
        target = Path(out_dir).expanduser() if out_dir.strip() else None
        # Generate starter adapter SQL models and crosswalk seed skeletons.
        out_root, written = scaffold_adapter_files(scaffold.strip(), out_dir=target)
        print(f"Scaffolded {len(written)} adapter/seed file(s) under {out_root}")
        return 0

    # Handle read-only upstream probing mode (`--probe`) with optional ERP override.
    if probe:
        env_override = dict(os.environ)
        if erp.strip():
            # Force campus mode for the requested ERP slug during probe execution.
            env_override["SOURCE_MODE"] = "campus"
            env_override["SOURCE_ERP"] = erp.strip().lower()
        cfg = load_connector_config(env_override)
        # Execute upstream schema probe and print tabular readiness summary.
        report = probe_upstream_sources(cfg)
        print(report.format_summary())
        return 0 if report.passed else 1

    # Execute Bronze contract validation and print checked table/column counts.
    res = validate_bronze_schema_contract()
    for w in res.warnings:
        print(f"WARN: {w}")
    # Summarize validated Bronze table and column counts on pass.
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
            ui.run([str(py_venv), "-m", "eduoss.ops.validate_env"], cwd=repo_root)
            # Base production Compose manifest before optional TLS and GPU overlays.
            compose_cmd = ["docker", "compose", "-f", "deploy/docker-compose.prod.yml"]
            # Enable internal TLS Compose overlay and generate certs when requested.
            if os.getenv("EDUOSS_INTERNAL_TLS", "false").strip().lower() == "true":
                ensure_internal_tls_certs(repo_root / "deploy" / "tls" / "certs")
                compose_cmd.extend(["-f", "deploy/docker-compose.internal-tls.yml"])
            # Attach local `ods` profile when required, and NVIDIA GPU overlay when runtime exists.
            profiles_cfg = {p.strip() for p in os.getenv("COMPOSE_PROFILES", "").split(",") if p.strip()}
            if uses_local_postgres_ods(os.environ) and "ods" not in profiles_cfg:
                compose_cmd.extend(["--profile", "ods"])
            # Probe host NVIDIA GPU runtime before adding the GPU Compose override file.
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


def cmd_demo_up(
    repo_root: Path = REPO_ROOT,
    *,
    scale: str = "full",
    pull: bool = False,
    build: bool = False,
    host: str | None = None,
) -> int:
    """Launch the turnkey Portal stack via the unified CLI using the project .venv Python.

    Args:
        repo_root: Repository root directory.
        scale: Synthetic SIS cohort scale (``"ci"`` or ``"full"``).
        pull: Force-pull latest GHCR images when ``True``.
        build: Rebuild custom Docker images locally when ``True``.
        host: Optional remote hostname overriding ``EDUOSS_DOMAIN`` and ``EDUOSS_BASE_URL``.

    Returns:
        Subprocess exit code from ``scripts/demo_stack.py up``.
    """
    # Build demo_stack.py up command using the provisioned `.venv` Python interpreter.
    py_venv = venv_executable("python", repo_root)
    cmd = [str(py_venv), "-m", "eduoss.ops.stack", "up", "--scale", scale]
    if pull:
        cmd.extend(["--pull-policy", "always"])
    # Forward optional local image rebuild and remote host override flags.
    if build:
        cmd.append("--build")
    # Pass remote hostname override when launching on a LAN or DNS host.
    if host:
        cmd.extend(["--host", host])
    return subprocess.run(cmd, cwd=repo_root, check=False).returncode


def cmd_verify_remote(
    repo_root: Path = REPO_ROOT,
    *,
    base_url: str,
    mode: str = "demo",
    browser: str = "",
    ca_cert: str = "",
    skip_browser: bool = False,
) -> int:
    """Run strict-TLS remote certification gates against an already-running EduOSS host.

    Args:
        repo_root: Repository root directory.
        base_url: Target remote HTTPS Portal origin.
        mode: Certification posture (``"demo"`` or ``"standup"``).
        browser: Optional Playwright browser channel override.
        ca_cert: Optional path to exported Root CA PEM certificate.
        skip_browser: Skip Playwright browser E2E when ``True``.

    Returns:
        Subprocess exit code from ``scripts/verify_remote.py``.
    """
    # Invoke verify_remote.py using the `.venv` Python interpreter with strict TLS flags.
    py_venv = venv_executable("python", repo_root)
    cmd = [str(py_venv), "-m", "eduoss.verify.remote", "--base-url", base_url, "--mode", mode]
    # Append optional browser channel and explicit Root CA certificate pinning flags.
    if browser:
        cmd.extend(["--browser", browser])
    if ca_cert:
        cmd.extend(["--ca-cert", ca_cert])
    # Forward optional `--skip-browser` flag for headless HTTP/Red-Team-only runs.
    if skip_browser:
        cmd.append("--skip-browser")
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
    return subprocess.run([str(py_venv), "-m", "eduoss.ops.stack", "pull"], cwd=repo_root, check=False).returncode


def cmd_stop(repo_root: Path = REPO_ROOT, *, remove_containers: bool = False) -> int:
    """Pause or tear down unified Compose stacks (preserving volumes).

    Args:
        repo_root: Repository root directory.
        remove_containers: When ``True``, run ``down`` instead of ``stop`` (still preserving volumes).

    Returns:
        Exit status code ``0``.
    """
    # Stop or remove unified Compose containers across all profiles without wiping volumes.
    from eduoss.ops.stop_stack import stop_compose_stacks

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
            # Unified dbt Core build and shadow-reconciliation subcommands.
            "dbt-build",
            "reconcile",
            # Cleanup, factory reset, and full fresh-clone distclean verbs.
            "clean",
            "reset",
            "distclean",
            # Pre-dbt Bronze contract gate and production/standup launcher.
            "bronze-contract-check",
            "prod-up",
            "verify-remote",
        ),
    )
    # Register optional CLI flags shared by `demo-up`, `bootstrap`, and `verify-remote`.
    parser.add_argument("--scale", choices=("ci", "full"), default="full", help="Synthetic SIS seed scale for demo-up")
    parser.add_argument("--pull", action="store_true", help="Force-pull latest GHCR images during demo-up")
    parser.add_argument("--build", action="store_true", help="Rebuild local Docker images during demo-up")
    # Remote host override for `demo-up` and thin client mode for `bootstrap`.
    parser.add_argument("--host", default="", help="Remote hostname for demo-up (e.g., demo.university.edu)")
    parser.add_argument("--remote-qa", action="store_true", help="Install lightweight remote-qa client deps only during bootstrap")
    # Remote verification target origin, posture mode, and browser/CA overrides.
    parser.add_argument("--base-url", default="", help="Target HTTPS Portal URL for verify-remote")
    parser.add_argument("--mode", choices=("auto", "demo", "standup"), default="auto", help="Certification posture for verify-remote")
    parser.add_argument("--browser", default="", help="Browser channel for verify-remote")
    # Optional explicit CA bundle and browser skip flags for `verify-remote`.
    parser.add_argument("--ca-cert", default="", help="Optional exported Root CA path for verify-remote")
    parser.add_argument("--skip-browser", action="store_true", help="Skip Playwright browser checks in verify-remote")
    # Destructive confirmation and CA-rotation flags for `distclean` and `reset`.
    parser.add_argument("--confirm", action="store_true", help="Confirm destructive distclean execution")
    parser.add_argument("--rotate-ca", action="store_true", help="Also rotate local demo Root CA during reset")
    # Bronze contract probing and ERP adapter scaffolding flags.
    parser.add_argument("--probe", action="store_true", help="Run read-only upstream connector contract probe")
    parser.add_argument("--scaffold", default="", help="Generate starter adapter SQL & crosswalk skeletons for ERP slug")
    parser.add_argument("--out", default="", help="Output directory for scaffolded adapter files")
    parser.add_argument("--erp", default="", help="Optional ERP override for bronze-contract-check --probe")
    # Direct-host execution and async dispatch flags for `dbt-build`.
    parser.add_argument("--direct", action="store_true", help="Run dbt-build directly on host even if Compose Dagster is up")
    parser.add_argument("--no-wait", action="store_true", help="Return immediately after dispatching dbt-build to Compose Dagster")
    # Legacy baseline target flags for contract-driven `reconcile`.
    parser.add_argument("--legacy-schema", default="", help="Legacy baseline schema for reconcile")
    parser.add_argument("--legacy-db", default="", help="External legacy DuckDB file for reconcile")
    parser.add_argument("--legacy-sql-uri", default="", help="Read-only SQLAlchemy URI for non-Postgres reporting DB baseline")
    parser.add_argument("--offramp", default="", help="Directory of baseline Parquet/CSV files for reconcile")
    # Mart filter and strict exit-code controls for `reconcile`.
    parser.add_argument("--marts", default="", help="Comma-separated mart filter for reconcile")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if reconcile variances or errors occur")
    args = parser.parse_args(argv)
    # Map CLI subcommand names to repository-scoped handler callables.
    dispatch = {
        "bootstrap": lambda: cmd_bootstrap(REPO_ROOT, remote_qa=bool(args.remote_qa)),
        # Launch turnkey Portal with optional scale, pull, build, and remote host binding.
        "demo-up": lambda: cmd_demo_up(
            REPO_ROOT,
            scale=args.scale,
            pull=bool(args.pull),
            # Forward local rebuild and remote host override flags into demo_stack.py.
            build=bool(args.build),
            host=args.host.strip() or None,
        ),
        # Pull prebuilt GHCR images and stop/remove containers preserving volumes.
        "demo-pull": lambda: cmd_demo_pull(REPO_ROOT),
        "stop": lambda: cmd_stop(REPO_ROOT, remove_containers=False),
        "down": lambda: cmd_stop(REPO_ROOT, remove_containers=True),
        # dbt Core Medallion build and contract-driven shadow reconciliation verbs.
        "dbt-build": lambda: cmd_dbt_build(REPO_ROOT, direct=bool(args.direct), wait=not bool(args.no_wait)),
        "reconcile": lambda: cmd_reconcile(
            REPO_ROOT,
            # Forward optional legacy schema, DuckDB path, and external SQLAlchemy URI.
            legacy_schema=args.legacy_schema,
            legacy_db=args.legacy_db,
            legacy_sql_uri=args.legacy_sql_uri,
            # Forward optional offramp directory, mart filter, and strict failure flag.
            offramp=args.offramp,
            marts=args.marts,
            strict=bool(args.strict),
        ),
        # Cache cleanup, factory reset, and guarded fresh-clone distclean verbs.
        "clean": lambda: cmd_clean(REPO_ROOT),
        "reset": lambda: cmd_reset(REPO_ROOT, rotate_ca=bool(args.rotate_ca)),
        "distclean": lambda: cmd_distclean(REPO_ROOT, confirm=bool(args.confirm)),
        # Pre-dbt Bronze schema contract validation, upstream probe, and scaffolding.
        "bronze-contract-check": lambda: cmd_bronze_contract_check(
            REPO_ROOT,
            probe=bool(args.probe),
            # Forward adapter scaffolding slug, output dir, and probe ERP override.
            scaffold=args.scaffold,
            out_dir=args.out,
            erp=args.erp,
        ),
        "prod-up": lambda: cmd_prod_up(REPO_ROOT),
        # One-command strict-TLS remote certification suite.
        "verify-remote": lambda: cmd_verify_remote(
            REPO_ROOT,
            base_url=args.base_url,
            mode=args.mode,
            # Forward browser channel, optional CA cert path, and skip-browser flag.
            browser=args.browser,
            ca_cert=args.ca_cert,
            skip_browser=bool(args.skip_browser),
        ),
    }
    return dispatch[args.command]()


if __name__ == "__main__":
    sys.exit(main())
