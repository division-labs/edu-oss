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
    """Clear macOS UF_HIDDEN on .venv site-packages *.pth files so Python 3.12 site.py loads editable paths."""
    if sys.platform != "darwin":
        return
    import stat

    uf_hidden = int(getattr(stat, "UF_HIDDEN", 0x8000))
    chflags_fn = getattr(os, "chflags", None)
    if chflags_fn is None:
        return
    venv_dir = repo_root / ".venv"
    if not venv_dir.is_dir():
        return
    for pth in venv_dir.glob("lib/python*/site-packages/*.pth"):
        try:
            st_flags = int(getattr(pth.stat(), "st_flags", 0))
            if st_flags & uf_hidden:
                chflags_fn(pth, st_flags & ~uf_hidden)
        except OSError:
            continue


def cmd_bootstrap(repo_root: Path = REPO_ROOT, *, remote_qa: bool = False) -> int:
    extras = ("remote-qa",) if remote_qa else ("phase1", "phase2", "phase5", "phase6", "ml", "dev")
    with StepProgress(
        "edu-oss Remote QA Client Bootstrap" if remote_qa else "edu-oss Environment Bootstrap",
        total_steps=2,
        log_path=repo_root / "logs" / "eduoss-bootstrap.log",
    ) as ui:
        with ui.step("Checking .env & Python toolchain", done_label=".env & toolchain ready"):
            env_file = repo_root / ".env"
            example_file = repo_root / ".env.example"
            if not remote_qa and not env_file.is_file() and example_file.is_file():
                shutil.copy2(example_file, env_file)
            uv_bin = shutil.which("uv")
            py_venv = venv_executable("python", repo_root)

        step_label = (
            "Provisioning lightweight remote-qa .venv (remote certification client deps)"
            if remote_qa
            else "Provisioning Python 3.12 .venv & dependencies"
        )
        with ui.step(step_label, done_label=f"Environment ready at {repo_root / '.venv'}"):
            if uv_bin:
                if (repo_root / "uv.lock").is_file():
                    extra_flags: list[str] = []
                    for ex in extras:
                        extra_flags.extend(["--extra", ex])
                    ui.run([uv_bin, "sync", "--frozen", *extra_flags], cwd=repo_root)
                else:
                    if not py_venv.is_file():
                        ui.run([uv_bin, "venv", ".venv", "--python", "3.12"], cwd=repo_root)
                    ui.run(
                        [uv_bin, "pip", "install", "--python", str(py_venv), "-e", f".[{','.join(extras)}]"],
                        cwd=repo_root,
                    )
            else:
                if not py_venv.is_file():
                    ui.run([sys.executable, "-m", "venv", ".venv"], cwd=repo_root)
                pip_bin = venv_executable("pip", repo_root)
                ui.run([str(pip_bin), "install", "-e", f".[{','.join(extras)}]"], cwd=repo_root)
            _unhide_macos_venv_pth_files(repo_root)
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
    """If Compose Dagster is running, launch ``job_name`` via GraphQL so QueuedRunCoordinator serializes writes."""
    from eduoss.core.env import detect_active_compose_project, run_in_app_network

    _ = repo_root
    project = detect_active_compose_project()
    if not project:
        return None
    dagster_prefix = os.getenv("DAGSTER_PATH_PREFIX", "/dagster").strip()
    if dagster_prefix and not dagster_prefix.startswith("/"):
        dagster_prefix = "/" + dagster_prefix
    from eduoss.core.urls import resolve_internal_service_url

    gql_url = f"{resolve_internal_service_url('dagster')}{dagster_prefix}/graphql"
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
    res = run_in_app_network(project, ["python", "-c", probe], timeout=max(45, timeout_s + 30))
    if res.returncode != 0:
        raise RuntimeError(f"Dagster GraphQL launchRun failed: {res.stderr.strip() or res.stdout.strip()}")
    last_line = (res.stdout.strip().splitlines() or ["launched:UNKNOWN"])[-1]
    run_id, _, run_status = last_line.partition(":")
    return run_id, run_status or "UNKNOWN"


def cmd_dbt_build(repo_root: Path = REPO_ROOT, *, direct: bool = False, wait: bool = True) -> int:
    """Run unified dbt build using identical connector args as Dagster, or dispatch to Compose Dagster."""
    if not direct:
        dispatched = _trigger_dagster_job_if_running(repo_root, wait=wait)
        if dispatched is not None:
            run_id, run_status = dispatched
            print(f"Compose Dagster run {run_id} finished with status={run_status}.")
            if wait and run_status != "SUCCESS":
                return 1
            return 0

    elt_dir = str(repo_root / "02-elt-and-orchestration")
    if elt_dir not in sys.path:
        sys.path.insert(0, elt_dir)
    from ingestion.connectors.router import build_dbt_cli_args, load_connector_config

    cfg = load_connector_config()
    dbt_args = build_dbt_cli_args(cfg)
    dbt_dir = repo_root / "02-elt-and-orchestration" / "university_analytics"
    dbt_bin = venv_executable("dbt", repo_root)
    env = {**os.environ, "DUCKDB_PATH": str(cfg.duckdb_path)}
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
    """Run the contract-driven reconciliation engine against DuckDB and optional legacy baselines."""
    from eduoss.governance.reconcile import run_reconciliation

    try:
        report = run_reconciliation(
            legacy_schema=legacy_schema or os.getenv("LEGACY_SCHEMA", ""),
            legacy_db=Path(legacy_db).expanduser() if legacy_db.strip() else (
                Path(os.getenv("LEGACY_DB", "")).expanduser() if os.getenv("LEGACY_DB", "").strip() else None
            ),
            legacy_sql_uri=legacy_sql_uri or os.getenv("LEGACY_SQL_URI", ""),
            offramp_dir=Path(offramp).expanduser() if offramp.strip() else (
                Path(os.getenv("OFFRAMP", "")).expanduser() if os.getenv("OFFRAMP", "").strip() else None
            ),
            marts=tuple(m.strip() for m in (marts or os.getenv("MARTS", "")).split(",") if m.strip()),
            strict=bool(strict or os.getenv("STRICT", "").strip().lower() in {"1", "true", "yes"}),
        )
    except FileNotFoundError as exc:
        print(f"Reconciliation skipped/failed: {exc} (run `make seed && make dbt-build` first).")
        return 1
    print(report.format_summary())
    if report.strict and report.overall_status == "FAIL":
        return 1
    return 0


def _resolve_local_ca_verify(repo_root: Path = REPO_ROOT) -> bool | str:
    return resolve_local_ca_verify(repo_root)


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
    from eduoss.ops.stop_stack import stop_compose_stacks

    stop_compose_stacks(action="down", remove_volumes=True)
    clean_runtime_data(repo_root)
    if rotate_ca:
        from eduoss.ops.stack import DEFAULT_DEMO_TLS_DIR, _cleanup_stale_macos_demo_ca_certs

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
        print("\nRe-run with `make distclean CONFIRM=1` (or `python -m eduoss distclean --confirm`) to proceed.")
        return 0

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
    """Run Bronze contract validation, read-only upstream probing (``PROBE=1``), or adapter scaffolding."""
    elt_dir = str(repo_root / "02-elt-and-orchestration")
    if elt_dir not in sys.path:
        sys.path.insert(0, elt_dir)
    from ingestion.bronze_contract_gate import (
        probe_upstream_sources,
        scaffold_adapter_files,
        validate_bronze_schema_contract,
    )
    from ingestion.connectors.router import load_connector_config

    if scaffold.strip():
        target = Path(out_dir).expanduser() if out_dir.strip() else None
        out_root, written = scaffold_adapter_files(scaffold.strip(), out_dir=target)
        print(f"Scaffolded {len(written)} adapter/seed file(s) under {out_root}")
        return 0

    if probe:
        env_override = dict(os.environ)
        if erp.strip():
            env_override["SOURCE_MODE"] = "campus"
            env_override["SOURCE_ERP"] = erp.strip().lower()
        cfg = load_connector_config(env_override)
        report = probe_upstream_sources(cfg)
        print(report.format_summary())
        return 0 if report.passed else 1

    res = validate_bronze_schema_contract()
    for w in res.warnings:
        print(f"WARN: {w}")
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
            ui.run([str(py_venv), "-m", "eduoss.ops.validate_env"], cwd=repo_root)
            compose_cmd = ["docker", "compose", "-f", "deploy/docker-compose.prod.yml"]
            if os.getenv("EDUOSS_INTERNAL_TLS", "false").strip().lower() == "true":
                ensure_internal_tls_certs(repo_root / "deploy" / "tls" / "certs")
                compose_cmd.extend(["-f", "deploy/docker-compose.internal-tls.yml"])
            profiles_cfg = {p.strip() for p in os.getenv("COMPOSE_PROFILES", "").split(",") if p.strip()}
            if uses_local_postgres_ods(os.environ) and "ods" not in profiles_cfg:
                compose_cmd.extend(["--profile", "ods"])
            if "gpu" in profiles_cfg:
                _, has_nvidia_rt = detect_nvidia_gpu_and_runtime()
                if has_nvidia_rt and (repo_root / "deploy" / "docker-compose.gpu-nvidia.yml").is_file():
                    compose_cmd.extend(["-f", "deploy/docker-compose.gpu-nvidia.yml"])
            compose_cmd.extend(["up", "-d", "--build"])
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
    """Launch the turnkey Portal stack via the unified CLI using the project .venv Python."""
    py_venv = venv_executable("python", repo_root)
    cmd = [str(py_venv), "-m", "eduoss.ops.stack", "up", "--scale", scale]
    if pull:
        cmd.extend(["--pull-policy", "always"])
    if build:
        cmd.append("--build")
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
    """Run strict-TLS remote certification gates against an already-running EduOSS host."""
    py_venv = venv_executable("python", repo_root)
    cmd = [str(py_venv), "-m", "eduoss.verify.remote", "--base-url", base_url, "--mode", mode]
    if browser:
        cmd.extend(["--browser", browser])
    if ca_cert:
        cmd.extend(["--ca-cert", ca_cert])
    if skip_browser:
        cmd.append("--skip-browser")
    return subprocess.run(cmd, cwd=repo_root, check=False).returncode


def cmd_demo_pull(repo_root: Path = REPO_ROOT) -> int:
    """Force-pull latest prebuilt multi-arch GHCR and upstream images via the unified CLI."""
    py_venv = venv_executable("python", repo_root)
    return subprocess.run([str(py_venv), "-m", "eduoss.ops.stack", "pull"], cwd=repo_root, check=False).returncode


def cmd_stop(repo_root: Path = REPO_ROOT, *, remove_containers: bool = False) -> int:
    """Pause or tear down unified Compose stacks (preserving volumes)."""
    from eduoss.ops.stop_stack import stop_compose_stacks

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
            "dbt-build",
            "reconcile",
            "clean",
            "reset",
            "distclean",
            "bronze-contract-check",
            "prod-up",
            "verify-remote",
        ),
    )
    parser.add_argument("--scale", choices=("ci", "full"), default="full", help="Synthetic SIS seed scale for demo-up")
    parser.add_argument("--pull", action="store_true", help="Force-pull latest GHCR images during demo-up")
    parser.add_argument("--build", action="store_true", help="Rebuild local Docker images during demo-up")
    parser.add_argument("--host", default="", help="Remote hostname for demo-up (e.g., demo.university.edu)")
    parser.add_argument("--remote-qa", action="store_true", help="Install lightweight remote-qa client deps only during bootstrap")
    parser.add_argument("--base-url", default="", help="Target HTTPS Portal URL for verify-remote")
    parser.add_argument("--mode", choices=("auto", "demo", "standup"), default="auto", help="Certification posture for verify-remote")
    parser.add_argument("--browser", default="", help="Browser channel for verify-remote")
    parser.add_argument("--ca-cert", default="", help="Optional exported Root CA path for verify-remote")
    parser.add_argument("--skip-browser", action="store_true", help="Skip Playwright browser checks in verify-remote")
    parser.add_argument("--confirm", action="store_true", help="Confirm destructive distclean execution")
    parser.add_argument("--rotate-ca", action="store_true", help="Also rotate local demo Root CA during reset")
    parser.add_argument("--probe", action="store_true", help="Run read-only upstream connector contract probe")
    parser.add_argument("--scaffold", default="", help="Generate starter adapter SQL & crosswalk skeletons for ERP slug")
    parser.add_argument("--out", default="", help="Output directory for scaffolded adapter files")
    parser.add_argument("--erp", default="", help="Optional ERP override for bronze-contract-check --probe")
    parser.add_argument("--direct", action="store_true", help="Run dbt-build directly on host even if Compose Dagster is up")
    parser.add_argument("--no-wait", action="store_true", help="Return immediately after dispatching dbt-build to Compose Dagster")
    parser.add_argument("--legacy-schema", default="", help="Legacy baseline schema for reconcile")
    parser.add_argument("--legacy-db", default="", help="External legacy DuckDB file for reconcile")
    parser.add_argument("--legacy-sql-uri", default="", help="Read-only SQLAlchemy URI for non-Postgres reporting DB baseline")
    parser.add_argument("--offramp", default="", help="Directory of baseline Parquet/CSV files for reconcile")
    parser.add_argument("--marts", default="", help="Comma-separated mart filter for reconcile")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if reconcile variances or errors occur")
    args = parser.parse_args(argv)
    dispatch = {
        "bootstrap": lambda: cmd_bootstrap(REPO_ROOT, remote_qa=bool(args.remote_qa)),
        "demo-up": lambda: cmd_demo_up(
            REPO_ROOT,
            scale=args.scale,
            pull=bool(args.pull),
            build=bool(args.build),
            host=args.host.strip() or None,
        ),
        "demo-pull": lambda: cmd_demo_pull(REPO_ROOT),
        "stop": lambda: cmd_stop(REPO_ROOT, remove_containers=False),
        "down": lambda: cmd_stop(REPO_ROOT, remove_containers=True),
        "dbt-build": lambda: cmd_dbt_build(REPO_ROOT, direct=bool(args.direct), wait=not bool(args.no_wait)),
        "reconcile": lambda: cmd_reconcile(
            REPO_ROOT,
            legacy_schema=args.legacy_schema,
            legacy_db=args.legacy_db,
            legacy_sql_uri=args.legacy_sql_uri,
            offramp=args.offramp,
            marts=args.marts,
            strict=bool(args.strict),
        ),
        "clean": lambda: cmd_clean(REPO_ROOT),
        "reset": lambda: cmd_reset(REPO_ROOT, rotate_ca=bool(args.rotate_ca)),
        "distclean": lambda: cmd_distclean(REPO_ROOT, confirm=bool(args.confirm)),
        "bronze-contract-check": lambda: cmd_bronze_contract_check(
            REPO_ROOT,
            probe=bool(args.probe),
            scaffold=args.scaffold,
            out_dir=args.out,
            erp=args.erp,
        ),
        "prod-up": lambda: cmd_prod_up(REPO_ROOT),
        "verify-remote": lambda: cmd_verify_remote(
            REPO_ROOT,
            base_url=args.base_url,
            mode=args.mode,
            browser=args.browser,
            ca_cert=args.ca_cert,
            skip_browser=bool(args.skip_browser),
        ),
    }
    return dispatch[args.command]()


if __name__ == "__main__":
    sys.exit(main())
