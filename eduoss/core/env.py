"""Pure-stdlib shared environment loading, venv resolution, and Docker container helpers."""

from __future__ import annotations

import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import urlopen

if TYPE_CHECKING:
    from eduoss.core.console_ui import StepProgress

ALL_PROD_PROFILES: tuple[str, ...] = (
    "ods",
    "demo-auth",
    "idp-mfa",
    "mail-demo",
    "admin",
    "ide",
    "multiuser",
    "ml",
    "gpu",
    "decider",
)

_LOCAL_ODS_HOSTS = frozenset({"", "sis-postgres", "sis-pgbouncer", "localhost", "127.0.0.1", "::1"})


def resolve_ods_topology(env_map: Mapping[str, str] | None = None) -> dict[str, object]:
    """Resolve relational ODS topology (`local_postgres_ods`, `external_postgres_ods`, or `lakehouse_only`).

    Supports every campus starting point cleanly:
      - Managed local PostgreSQL ODS (default `INGESTION_TARGET=postgres_ods` or `SOURCE_MODE=synthetic`).
      - External Central-IT-hosted PostgreSQL ODS (`ODS_POSTGRES_HOST` set to an external host).
      - Lean lakehouse-only or existing SQL Server / Oracle reporting ODS (`INGESTION_TARGET=lakehouse`
        with zero per-source `postgres_ods` targets).

    Args:
        env_map: Optional environment variable mapping overriding `os.environ`.

    Returns:
        Dictionary containing `mode`, `uses_local_postgres`, `is_external_postgres`, `ods_host`,
        `default_target`, and `source_targets`.
    """
    # Normalize base source mode, default ingestion target, and optional external ODS hostname.
    src = os.environ if env_map is None else env_map
    source_mode = (src.get("SOURCE_MODE") or "synthetic").strip().lower() or "synthetic"
    default_target = (src.get("INGESTION_TARGET") or "postgres_ods").strip().lower() or "postgres_ods"
    ods_host = (src.get("ODS_POSTGRES_HOST") or "").strip()
    # Treat any non-loopback, non-Compose hostname as a Central-IT-hosted external PostgreSQL ODS.
    is_external_ods = bool(ods_host and ods_host.lower() not in _LOCAL_ODS_HOSTS)

    # Parse optional JSON map of per-source ingestion target overrides (`EDUOSS_SOURCE_TARGETS_JSON`).
    source_targets: dict[str, str] = {}
    raw_targets = (src.get("EDUOSS_SOURCE_TARGETS_JSON") or "").strip()
    if raw_targets:
        try:
            # Parse JSON object mapping source prefixes to ingestion target strings.
            parsed = json.loads(raw_targets)
            if isinstance(parsed, dict):
                # Lowercase non-empty source keys and target destinations.
                source_targets = {
                    str(k).strip().lower(): str(v).strip().lower()
                    for k, v in parsed.items()
                    # Retain only non-empty source prefixes and target names.
                    if str(k).strip() and str(v).strip()
                }
        except ValueError:
            # Fall back to an empty per-source override map if JSON decoding fails.
            source_targets = {}
    # Apply explicit `<SOURCE>_INGESTION_TARGET` env vars on top of JSON defaults.
    for key, val in src.items():
        if key.endswith("_INGESTION_TARGET") and key != "INGESTION_TARGET" and str(val).strip():
            # Strip suffix to obtain normalized source vendor prefix.
            prefix = key.removesuffix("_INGESTION_TARGET").strip().lower()
            if prefix:
                source_targets[prefix] = str(val).strip().lower()

    # Determine whether either the global target or any per-source override requires PostgreSQL ODS.
    any_postgres_target = default_target == "postgres_ods" or any(
        t == "postgres_ods" for t in source_targets.values()
    )

    # Classify topology mode and whether Compose should boot local `sis-postgres`/`sis-pgbouncer`.
    if source_mode == "synthetic":
        mode = "local_postgres_ods"
        uses_local = True
    elif not any_postgres_target:
        # Lean lakehouse-only or external non-Postgres reporting ODS needs no local Postgres container.
        mode = "lakehouse_only"
        uses_local = False
    elif is_external_ods:
        # Campus-managed external PostgreSQL ODS replaces local Compose Postgres services.
        mode = "external_postgres_ods"
        uses_local = False
    else:
        # Default campus deployment uses the managed local PostgreSQL ODS profile.
        mode = "local_postgres_ods"
        uses_local = True

    # Assemble structured topology metadata consumed by provisioning, validation, and Compose runners.
    return {
        "mode": mode,
        "uses_local_postgres": uses_local,
        "is_external_postgres": is_external_ods and any_postgres_target and source_mode == "campus",
        # Default local hostname to `sis-postgres` when Compose manages the ODS container.
        "ods_host": ods_host or ("sis-postgres" if uses_local else ""),
        "default_target": default_target,
        "source_targets": source_targets,
    }


def uses_local_postgres_ods(env_map: Mapping[str, str] | None = None) -> bool:
    """Return True when the local Compose `sis-postgres` and `sis-pgbouncer` services are required."""
    return bool(resolve_ods_topology(env_map)["uses_local_postgres"])

DEFAULT_GEMMA_GPU_MODEL = "gemma4:26b"
DEFAULT_GEMMA_MLX_MODEL = "gemma4:26b-mlx"
DEFAULT_GEMMA_CPU_2BIT_MODEL = "hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q2_K_XL"
DEFAULT_EMBED_MODEL = "embeddinggemma-2:740m-mxfp8"


def detect_host_ollama_reachable(url: str = "http://127.0.0.1:11434/api/tags", timeout_s: float = 1.0) -> bool:
    """Return True when a native Ollama server is listening on the host.

    Args:
        url: Local Ollama `/api/tags` health URL to probe.
        timeout_s: Socket probe timeout in seconds.

    Returns:
        True when HTTP GET returns status 200, False otherwise.
    """
    try:
        with urlopen(url, timeout=timeout_s) as resp:
            return int(getattr(resp, "status", 200)) == 200
    except (OSError, URLError, ValueError):
        return False


def detect_nvidia_gpu_and_runtime(
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> tuple[bool, bool]:
    """Return `(has_nvidia_gpu, has_nvidia_docker_runtime)` without raising on CPU/macOS hosts.

    Args:
        cmd_runner: Optional subprocess runner override for unit tests.

    Returns:
        Tuple `(has_nvidia_gpu, has_nvidia_docker_runtime)`.
    """
    runner = cmd_runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, check=False))
    has_gpu = False
    # Check `nvidia-smi` existence (or injected mock runner) before invoking GPU probe.
    if shutil.which("nvidia-smi") or cmd_runner is not None:
        smi = runner(["nvidia-smi", "-L"])
        has_gpu = smi.returncode == 0 and "GPU" in (smi.stdout or "")
    # Only query `docker info` when an NVIDIA GPU is actually attached to the host.
    has_runtime = False
    if has_gpu:
        # Check Docker daemon runtime registry for `nvidia` container toolkit support.
        info = runner(["docker", "info", "--format", "{{json .Runtimes}}"])
        has_runtime = info.returncode == 0 and '"nvidia"' in (info.stdout or "").lower()
    return has_gpu, has_runtime


def resolve_ollama_topology(
    *,
    eduoss_env: str = "demo",
    security_profile: str = "demo",
    configured_upstream: str = "",
    configured_model: str = "",
    gpu_profile_requested: bool = False,
    allow_cpu_fallback: bool = True,
    system_name: str | None = None,
    machine_arch: str | None = None,
    host_ollama_probe: Callable[[], bool] | None = None,
    nvidia_probe: Callable[[], tuple[bool, bool]] | None = None,
) -> dict[str, object]:
    """Resolve host-GPU-first -> 2-bit Gemma 4 26B MoE CPU-fallback Ollama routing.

    Args:
        eduoss_env: Active environment mode (`demo`, `sandbox`, or `production`).
        security_profile: Active security posture (`demo` or `standup`).
        configured_upstream: Explicit `OLLAMA_UPSTREAM` override if configured.
        configured_model: Explicit Ollama model tag override if configured.
        gpu_profile_requested: Whether the Compose `gpu` profile was enabled.
        allow_cpu_fallback: Whether non-standup hosts may fall back to CPU 2-bit GGUF.
        system_name: Optional OS name override (`Darwin`, `Linux`, etc.) for tests.
        machine_arch: Optional CPU architecture override (`arm64`, `x86_64`, etc.).
        host_ollama_probe: Optional host Ollama reachability probe callback.
        nvidia_probe: Optional NVIDIA GPU/runtime detection callback.

    Returns:
        Dictionary describing resolved `upstream`, `model`, `accel_mode`, and hardware flags.
    """
    sys_name = system_name if system_name is not None else platform.system()
    arch = machine_arch if machine_arch is not None else platform.machine()
    is_apple_silicon = sys_name == "Darwin" and arch.lower() in {"arm64", "aarch64"}

    # Probe native host Ollama and NVIDIA GPU / container toolkit availability.
    host_reachable = host_ollama_probe() if host_ollama_probe is not None else detect_host_ollama_reachable()
    has_nvidia_gpu, has_nvidia_runtime = (
        nvidia_probe() if nvidia_probe is not None else detect_nvidia_gpu_and_runtime()
    )

    # Prefer explicit upstream override; otherwise select container vs host-gateway Ollama.
    upstream = configured_upstream.strip()
    use_gpu_container = gpu_profile_requested and not (host_reachable and not gpu_profile_requested)
    use_nvidia_overlay = bool(use_gpu_container and has_nvidia_runtime)

    if not upstream:
        # Route inside Docker network (`ollama:11434`) only when GPU container is active.
        if use_gpu_container:
            upstream = "ollama:11434"
        else:
            upstream = "host.docker.internal:11434"

    # Determine whether strict standup posture constrains CPU fallback selection.
    env_low = eduoss_env.strip().lower()
    sec_low = security_profile.strip().lower()
    is_standup = env_low == "production" or sec_low == "standup"

    # Choose optimal default Gemma 4 model tag based on hardware acceleration capabilities.
    model = configured_model.strip()
    if not model:
        # Select MLX on Apple Silicon, GPU model on NVIDIA/host, or 2-bit CPU GGUF fallback.
        if is_apple_silicon and not use_gpu_container:
            model = DEFAULT_GEMMA_MLX_MODEL
        elif has_nvidia_gpu or (is_apple_silicon and host_reachable):
            # Prefer full GPU model when NVIDIA hardware or host Apple Ollama is reachable.
            model = DEFAULT_GEMMA_GPU_MODEL
        elif allow_cpu_fallback or not is_standup:
            model = DEFAULT_GEMMA_CPU_2BIT_MODEL
        else:
            model = DEFAULT_GEMMA_GPU_MODEL

    # Label the effective acceleration mode for diagnostics and doctor reporting.
    accel_mode = (
        "apple_mlx"
        if (is_apple_silicon and upstream.startswith("host.docker.internal"))
        else ("nvidia_container" if use_nvidia_overlay else ("nvidia_host" if has_nvidia_gpu and upstream.startswith("host.docker.internal") else "cpu_2bit"))
    )
    # Return complete Ollama routing topology and hardware detection flags.
    return {
        "upstream": upstream,
        "model": model,
        "use_gpu_container": use_gpu_container,
        # Surface NVIDIA runtime overlay decision and host Ollama probe result.
        "use_nvidia_overlay": use_nvidia_overlay,
        "host_ollama_reachable": host_reachable,
        "has_nvidia_gpu": has_nvidia_gpu,
        # Surface NVIDIA runtime availability, Apple Silicon status, and selected accel mode.
        "has_nvidia_runtime": has_nvidia_runtime,
        "is_apple_silicon": is_apple_silicon,
        "accel_mode": accel_mode,
    }


def is_production_env() -> bool:
    """Return True when EDUOSS_ENV=production or EDUOSS_SECURITY_PROFILE=standup."""
    env_mode = os.getenv("EDUOSS_ENV", "demo").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    return env_mode == "production" or sec_profile == "standup"


def origin_for_prefixed_url(url: str, path_prefix: str) -> str:
    """Strip a single-host path prefix (e.g. /helpdesk, /superset) to obtain the root origin.

    Args:
        url: Full service URL potentially ending in `path_prefix`.
        path_prefix: Expected reverse-proxy path prefix to strip.

    Returns:
        Root `scheme://netloc` origin if `path_prefix` matched, else stripped `url`.
    """
    parsed = urlparse(url)
    if parsed.path.rstrip("/") == path_prefix and parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return url.rstrip("/")


def resolve_mlflow_tracking_uri(explicit: str | None = None) -> str:
    """Resolve active MLflow tracking URI from an explicit argument or `MLFLOW_TRACKING_URI`."""
    return (explicit if explicit is not None else os.getenv("MLFLOW_TRACKING_URI", "")).strip()


def resolve_duckdb_path(
    repo_root: Path,
    default_rel: str = "data/university_lakehouse.duckdb",
    env_var: str = "DUCKDB_PATH",
) -> Path:
    """Resolve DUCKDB_PATH relative to `repo_root` when not already absolute.

    Args:
        repo_root: Repository root directory for relative path resolution.
        default_rel: Default relative DuckDB path when `env_var` is unset.
        env_var: Environment variable name inspected for path override.

    Returns:
        Absolute resolved `Path` to the DuckDB database file.
    """
    raw = os.getenv(env_var, "").strip() or default_rel
    p = Path(raw)
    return p if p.is_absolute() else (repo_root / p).resolve()


def parse_env_file(env_path: Path) -> dict[str, str]:
    """Parse a `.env` file using pure stdlib without requiring `python-dotenv`.

    Args:
        env_path: Path to the `.env` file to parse.

    Returns:
        Dictionary of key-value pairs parsed from non-comment lines.
    """
    if not env_path.is_file():
        return {}
    parsed: dict[str, str] = {}
    # Skip blank/comment lines and strip matching single/double quotes from values.
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        # Split strictly on first `=` so secrets containing `=` remain intact.
        key, val = stripped.split("=", 1)
        cleaned_key = key.strip()
        # Strip optional outer quotes from `.env` value before storing.
        if cleaned_key:
            parsed[cleaned_key] = val.strip().strip('"').strip("'")
    return parsed


def load_env_defaults(env_path: Path) -> None:
    r"""Load `.env` via python-dotenv when installed, falling back to pure-stdlib parsing.

    Args:
        env_path: Path to the `.env` file whose unset keys are populated into `os.environ`.
    """
    if not env_path.is_file():
        return
    # Fall back to `parse_env_file` + `os.environ.setdefault` when `python-dotenv` is missing.
    try:
        from dotenv import load_dotenv
    except ImportError:
        # Populate missing environment keys without overwriting explicit shell exports.
        for key, val in parse_env_file(env_path).items():
            os.environ.setdefault(key, val)
        return
    load_dotenv(env_path)


def venv_bin_dir(repo_root: Path) -> Path:
    r"""Return `.venv/Scripts` on Windows or `.venv/bin` on POSIX."""
    return repo_root / ".venv" / ("Scripts" if os.name == "nt" else "bin")


def venv_executable(name: str, repo_root: Path) -> Path:
    r"""Resolve an executable inside `.venv`, appending `.exe` on Windows when needed.

    Args:
        name: Executable filename (for example `python` or `dbt`).
        repo_root: Repository root containing `.venv`.

    Returns:
        Resolved `Path` inside `.venv/bin` or `.venv/Scripts`.
    """
    bin_dir = venv_bin_dir(repo_root)
    if os.name == "nt" and not name.lower().endswith(".exe"):
        exe = bin_dir / f"{name}.exe"
        # Return `.exe` path when present in `.venv/Scripts`.
        if exe.is_file():
            return exe
    return bin_dir / name


def container_logs_tail(container: str, lines: int = 25) -> str:
    r"""Return the trailing log lines from a Docker container for error diagnostics.

    Args:
        container: Docker container name or ID.
        lines: Number of trailing log lines to retrieve.

    Returns:
        Formatted trailing log block, or empty string if no logs were emitted.
    """
    res = subprocess.run(
        ["docker", "logs", "--tail", str(lines), container],
        capture_output=True,
        # Decode text streams and tolerate missing/removed containers.
        text=True,
        check=False,
    )
    out = (res.stdout + "\n" + res.stderr).strip()
    return f"\n--- {container} last {lines} log lines ---\n{out}" if out else ""


def wait_for_container_healthy(container: str, timeout_s: int = 180) -> None:
    """Poll `docker inspect` until a container reports `healthy` or `running`.

    Args:
        container: Docker container name or ID to monitor.
        timeout_s: Maximum wait duration in seconds before raising `RuntimeError`.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        # Query Docker health status if configured, else fall back to container running status.
        res = subprocess.run(
            [
                "docker",
                "inspect",
                "--format",
                # Use Go template to prefer `.State.Health.Status` over `.State.Status`.
                "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
                container,
            ],
            # Capture container state string without raising on transient inspect failures.
            capture_output=True,
            text=True,
            check=False,
        )
        # Return on healthy/running or abort immediately with trailing logs on exited/dead.
        state = res.stdout.strip().lower()
        if state in {"healthy", "running"}:
            return
        # Raise immediately with container logs if container exited or died.
        if state in {"exited", "dead"}:
            raise RuntimeError(f"Container {container} stopped unexpectedly (state={state}).{container_logs_tail(container)}")
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for container {container} to become healthy.{container_logs_tail(container)}")


def wait_for_exited_zero(container: str, timeout_s: int = 420) -> None:
    """Poll an init container until it exits with status code 0.

    Args:
        container: Docker init container name or ID to monitor.
        timeout_s: Maximum wait duration in seconds before raising `RuntimeError`.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = subprocess.run(
            # Format `<status>:<exit_code>` from `docker inspect`.
            ["docker", "inspect", "--format", "{{.State.Status}}:{{.State.ExitCode}}", container],
            capture_output=True,
            text=True,
            check=False,
        )
        # Return on `exited:0` or fail fast with logs on any non-zero exit code.
        raw = res.stdout.strip().lower()
        if raw == "exited:0":
            return
        # Abort immediately when init container exits with a non-zero status code.
        if raw.startswith("exited:"):
            raise RuntimeError(f"Init container {container} failed ({raw}).{container_logs_tail(container)}")
        time.sleep(3)
    raise RuntimeError(f"Timed out waiting for init container {container}.{container_logs_tail(container)}")


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def resolve_blueprint_path(relative_path: str, repo_root: Path) -> Path:
    """Resolve a Layer 1/2 blueprint asset, preferring an optional EDUOSS_BLUEPRINT_DIR override.

    Args:
        relative_path: Repository-relative path to the blueprint YAML/JSON asset.
        repo_root: Repository root directory fallback.

    Returns:
        Resolved override file `Path` if valid and present, else `repo_root / relative_path`.
    """
    override_root = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
    if override_root:
        # Resolve the candidate and reject path traversal escaping the override root.
        candidate = (Path(override_root) / relative_path).resolve()
        try:
            candidate.relative_to(Path(override_root).resolve())
        except ValueError:
            candidate = Path()
        # Use the override file only when it exists on disk inside the approved root.
        if candidate.is_file():
            return candidate
    return repo_root / relative_path


def resolve_local_ca_verify(
    repo_root: Path,
    env_map: dict[str, str] | None = None,
) -> bool | str:
    """Return configured local CA bundle path for HTTPS probes, or True for system trust.

    Args:
        repo_root: Repository root directory containing `deploy/tls` and `data/exports`.
        env_map: Optional environment mapping overriding `os.environ`.

    Returns:
        Path string to an existing local CA certificate bundle, or `True` for system trust.
    """
    src = env_map if env_map is not None else os.environ
    explicit = str(src.get("EDUOSS_CA_CERT", "")).strip()
    if explicit:
        # Expand user-home shortcuts (`~`) so CLI flags like `CA_CERT=~/Downloads/...` resolve cleanly.
        explicit_path = Path(explicit).expanduser()
        if explicit_path.is_file():
            return str(explicit_path)

    # Determine whether the configured origin is loopback before considering local demo-tls CAs.
    raw_domain = str(src.get("EDUOSS_DOMAIN", "")).strip().lower()
    if not raw_domain:
        # Fall back to extracting the hostname from EDUOSS_BASE_URL when EDUOSS_DOMAIN is unset.
        base_url = str(src.get("EDUOSS_BASE_URL", "")).strip()
        raw_domain = (urlparse(base_url).hostname or "").strip().lower() if base_url else "localhost"
    is_loopback = raw_domain in _LOOPBACK_HOSTS

    # Probe demo TLS directory (loopback only), BYO campus CA, and exported Caddy internal Root CA.
    demo_dir = str(src.get("EDUOSS_DEMO_TLS_DIR", "")).strip()
    exported_ca = repo_root / "data" / "exports" / "eduoss-caddy-root-ca.crt"
    byo_ca = repo_root / "deploy" / "tls" / "certs" / "ca.crt"
    if is_loopback:
        # Order candidate root CA locations from most specific (demo override) to user-home fallback.
        candidates = [
            *([Path(demo_dir).expanduser() / "root.crt"] if demo_dir else []),
            byo_ca,
            # Prefer user-home demo-tls root CA before any exported Caddy internal CA on loopback.
            Path.home() / ".eduoss" / "demo-tls" / "root.crt",
            exported_ca,
        ]
    else:
        # Non-loopback hosts never mount `~/.eduoss/demo-tls/root.crt`; probe BYO and exported remote CAs only.
        candidates = [byo_ca, exported_ca]
    # Return first existing CA certificate path, else fall back to system trust (`True`).
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return True


def compose_cmd(
    repo_root: Path,
    compose_file: str = "deploy/docker-compose.prod.yml",
    *,
    profiles: tuple[str, ...] = (),
    project: str | None = None,
    extra_compose_files: tuple[str, ...] = (),
) -> list[str]:
    """Build a canonical `docker compose` CLI invocation across lifecycle scripts.

    Args:
        repo_root: Repository root directory resolving relative Compose paths.
        compose_file: Primary Compose YAML path relative to `repo_root`.
        profiles: Optional Compose profiles to enable via `--profile`.
        project: Optional Compose project name passed via `-p`.
        extra_compose_files: Additional Compose overlay paths layered via `-f`.

    Returns:
        Argument list suitable for `subprocess.run`.
    """
    cmd = ["docker", "compose", "-f", str(repo_root / compose_file)]
    for extra_file in extra_compose_files:
        cmd.extend(["-f", str(repo_root / extra_file)])
    # Append optional project namespace and profile selectors.
    if project:
        cmd.extend(["-p", project])
    # Append each requested Compose `--profile` flag.
    for profile in profiles:
        cmd.extend(["--profile", profile])
    return cmd


def docker_exec(
    container: str,
    cmd: list[str],
    *,
    stdin_path: Path | None = None,
    stdin_text: str | None = None,
    check: bool = True,
    env_vars: dict[str, str] | None = None,
    ui: StepProgress | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a command inside a running Docker container with optional stdin and StepProgress routing.

    Args:
        container: Target running Docker container name or ID.
        cmd: Command argv list executed inside the container.
        stdin_path: Optional file path whose contents are piped into container stdin.
        stdin_text: Optional inline string piped into container stdin.
        check: Whether non-zero exit codes raise `CalledProcessError`.
        env_vars: Optional environment variables injected via `-e KEY=VAL`.
        ui: Optional `StepProgress` controller used to stream step output.

    Returns:
        Completed `subprocess.CompletedProcess[str]` result.
    """
    full = ["docker", "exec"]
    for key, val in (env_vars or {}).items():
        full.extend(["-e", f"{key}={val}"])
    # Resolve stdin text either directly or from `stdin_path` file contents.
    payload: str | None = stdin_text
    if stdin_path is not None:
        payload = stdin_path.read_text(encoding="utf-8")
    # Enable interactive `-i` flag whenever stdin payload is supplied.
    if payload is not None:
        full.append("-i")
    full.extend([container, *cmd])
    # Route through `StepProgress.run` when UI controller is active, else `subprocess.run`.
    if ui is not None:
        return ui.run(full, input_text=payload, check=check)
    return subprocess.run(full, input=payload, text=True, check=check)


def is_remote_target(base_url: str) -> bool:
    """Return True when `base_url` points to a non-loopback remote Center Node.

    Args:
        base_url: Portal HTTP/HTTPS base URL to inspect.

    Returns:
        True if the parsed hostname is non-empty and not in `_LOOPBACK_HOSTS`.
    """
    # Treat empty URLs as local; otherwise compare lowercase hostname against loopback set.
    cleaned = base_url.strip()
    if not cleaned:
        return False
    # Extract lowercase hostname and check membership in `_LOOPBACK_HOSTS`.
    host = (urlparse(cleaned).hostname or "localhost").strip().lower()
    return host not in _LOOPBACK_HOSTS


def detect_active_compose_project(
    preferred: tuple[str, ...] = ("eduoss_demo", "eduoss_prod", "eduoss"),
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
    *,
    target_base_url: str | None = None,
) -> str | None:
    """Detect a running zero-trust Compose project on the local host (always None for remote targets).

    Args:
        preferred: Ordered priority list of Compose project names to match first.
        cmd_runner: Optional subprocess runner override for unit tests.
        target_base_url: Optional target URL; remote hosts short-circuit to `None`.

    Returns:
        Active Compose project prefix string, or `None` if no local stack is running.
    """
    # Never inspect local Docker daemon when targeting a remote Center Node URL.
    if target_base_url and is_remote_target(target_base_url):
        return None
    # Construct default Docker runner and bail cleanly if Docker CLI is absent.
    runner = cmd_runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, check=False))
    if cmd_runner is None and shutil.which("docker") is None:
        return None
    res = runner(["docker", "ps", "--format", "{{.Names}}"])
    # Abort when Docker daemon inspection fails.
    if res.returncode != 0:
        return None
    running = {ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()}
    # Match preferred project names first so demo/prod stacks take deterministic priority.
    for proj in preferred:
        if f"{proj}-dagster-webserver-1" in running:
            return proj
    # Fall back to any running container matching the `<project>-dagster-webserver-1` convention.
    for name in sorted(running):
        if name.endswith("-dagster-webserver-1"):
            return name.removesuffix("-dagster-webserver-1")
    return None


def run_in_app_network(
    project: str,
    cmd: list[str],
    *,
    stdin_text: str | None = None,
    env_vars: dict[str, str] | None = None,
    timeout: int = 45,
) -> subprocess.CompletedProcess[str]:
    """Run a command inside the active `eduoss_data_internal` network via dagster-webserver.

    Args:
        project: Active Compose project name prefix.
        cmd: Command argv list executed inside `<project>-dagster-webserver-1`.
        stdin_text: Optional string piped into container stdin.
        env_vars: Optional environment variables injected via `-e KEY=VAL`.
        timeout: Subprocess execution timeout in seconds.

    Returns:
        Captured `subprocess.CompletedProcess[str]` result.
    """
    full = ["docker", "exec"]
    for key, val in (env_vars or {}).items():
        full.extend(["-e", f"{key}={val}"])
    # Keep container stdin open only when piping payload text into the target command.
    if stdin_text is not None:
        full.append("-i")
    # Target the project's dagster-webserver container attached to eduoss_data_internal.
    full.extend([f"{project}-dagster-webserver-1", *cmd])
    return subprocess.run(full, input=stdin_text, capture_output=True, text=True, check=False, timeout=timeout)


def cleanup_managed_user_workspaces(remove: bool = True) -> list[str]:
    """Stop (and optionally remove) dynamically brokered `eduoss.component=user-workspace` containers.

    Args:
        remove: If True, force-remove containers; if False, stop them gracefully.

    Returns:
        List of affected Docker container IDs.
    """
    if not shutil.which("docker"):
        return []
    # Enumerate all brokered user-workspace container IDs by their managed Docker label.
    listed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=eduoss.component=user-workspace"],
        # Capture container IDs non-fatally so teardown continues even if Docker is stopped.
        capture_output=True,
        text=True,
        check=False,
    )
    # Short-circuit when no managed workspace containers exist on the Docker daemon.
    cids = [ln.strip() for ln in (listed.stdout or "").splitlines() if ln.strip()]
    if not cids:
        return []
    # Either force-remove containers during teardown or stop them gracefully during pause.
    if remove:
        subprocess.run(["docker", "rm", "-f", *cids], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        subprocess.run(["docker", "stop", *cids], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return cids


def resolve_portal_base_url(env_map: dict[str, str] | None = None) -> str:
    """Resolve canonical HTTPS portal base URL (matching Caddy default_sni / SAN).

    Args:
        env_map: Optional environment mapping overriding `os.environ`.

    Returns:
        Normalized HTTPS base URL without trailing slash.
    """
    src = env_map if env_map is not None else os.environ
    explicit = str(src.get("EDUOSS_BASE_URL", "")).strip().rstrip("/")
    if explicit:
        return explicit
    # Fall back to HTTPS over EDUOSS_DOMAIN (defaulting to localhost).
    domain = str(src.get("EDUOSS_DOMAIN", "")).strip() or "localhost"
    return f"https://{domain}"


def load_merged_env(
    repo_root: Path,
    filenames: tuple[str, ...] = (".env",),
    *,
    include_os_environ: bool = True,
    env_override: dict[str, str] | None = None,
) -> dict[str, str]:
    """Merge repository env files, process environment, and explicit overrides deterministically.

    Args:
        repo_root: Repository root directory containing `.env` files.
        filenames: Ordered tuple of relative env filenames to merge.
        include_os_environ: Whether to layer live `os.environ` above file defaults.
        env_override: Optional caller dictionary layered last with highest precedence.

    Returns:
        Merged string-keyed environment dictionary.
    """
    merged: dict[str, str] = {}
    for fname in filenames:
        merged.update(parse_env_file(repo_root / fname))
    # Overlay live process environment variables above parsed repository env files.
    if include_os_environ:
        merged.update({k: v for k, v in os.environ.items() if v is not None})
    # Apply explicit caller overrides last so programmatic test/runtime inputs win.
    if env_override is not None:
        merged.update(env_override)
    return merged


def load_python_module(module_name: str, path: Path) -> Any:
    """Load an arbitrary repository Python file cleanly via importlib without mutating sys.path.

    Args:
        module_name: Module name assigned to the dynamically loaded spec.
        path: Filesystem path to the target `.py` module.

    Returns:
        Executed Python module object.
    """
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load Python module spec from {path}")
    # Instantiate and execute the module in isolation without touching sys.path.
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def resolve_git_sha(
    repo_root: Path,
    *,
    short: int = 12,
    fallback_to_image_tag: bool = False,
    default: str = "unknown",
) -> str:
    """Resolve current commit provenance from ``EDUOSS_GIT_SHA``, host ``git``, or ``EDUOSS_IMAGE_TAG``.

    Args:
        repo_root: Repository root directory for optional ``git rev-parse`` execution.
        short: Minimum short-SHA character length when invoking ``git``.
        fallback_to_image_tag: Whether to fall back to ``EDUOSS_IMAGE_TAG`` if git is absent.
        default: Fallback provenance string when no source resolves.

    Returns:
        Resolved commit SHA, image tag fallback, or ``default``.
    """
    # Prefer explicit build-time EDUOSS_GIT_SHA stamped into hardened containers.
    env_sha = os.getenv("EDUOSS_GIT_SHA", "").strip()
    if env_sha:
        return env_sha[:40]
    # Query host git CLI when running in a checked-out repository worktree.
    try:
        # Invoke git rev-parse with bounded timeout and non-interactive pager flags.
        res = subprocess.run(
            ["git", "--no-pager", "rev-parse", f"--short={max(4, short)}", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            # Read stdout as text with a 3-second timeout and non-throwing exit check.
            text=True,
            timeout=3,
            check=False,
        )
        # Return truncated commit hash on clean git exit.
        out = res.stdout.strip()
        if res.returncode == 0 and out:
            return out
    # Ignore missing git binary or subprocess errors in stripped runtime images.
    except (OSError, subprocess.SubprocessError):
        pass
    # Optionally use EDUOSS_IMAGE_TAG when running inside a gitless container image.
    if fallback_to_image_tag:
        # Strip whitespace and return image tag when non-empty.
        img_tag = os.getenv("EDUOSS_IMAGE_TAG", "").strip()
        if img_tag:
            return img_tag
    return default


def is_ai_enabled(env_map: Mapping[str, str] | None = None) -> bool:
    """Return False when either ``EDUOSS_ENABLE_AI`` or ``EDUOSS_EDUAI_ENABLED`` disables local AI.

    Args:
        env_map: Optional environment mapping overriding ``os.environ``.

    Returns:
        ``True`` unless either kill-switch variable is set to a falsy token.
    """
    # Check both global and EduAI-specific kill-switch env vars consistently.
    src = os.environ if env_map is None else env_map
    disabled_tokens = {"0", "false", "no", "off"}
    for key in ("EDUOSS_ENABLE_AI", "EDUOSS_EDUAI_ENABLED"):
        # Fail closed whenever any kill-switch flag is explicitly disabled.
        raw = str(src.get(key) or "").strip().lower()
        if raw in disabled_tokens:
            return False
    return True


SchemaDiscoveryMode = Literal["off", "static_catalog", "mcp_single", "mcp_split"]
DEFAULT_SCHEMA_DISCOVERY_MODE: SchemaDiscoveryMode = "mcp_single"
_SCHEMA_DISCOVERY_MODE_MAP: dict[str, SchemaDiscoveryMode] = {
    "off": "off",
    "static_catalog": "static_catalog",
    "mcp_single": "mcp_single",
    "mcp_split": "mcp_split",
}
VALID_SCHEMA_DISCOVERY_MODES: tuple[SchemaDiscoveryMode, ...] = tuple(_SCHEMA_DISCOVERY_MODE_MAP.values())


def resolve_schema_discovery_mode(
    env_map: Mapping[str, str] | None = None,
    *,
    ai_enabled: bool | None = None,
) -> SchemaDiscoveryMode:
    """Resolve validated IDE schema-discovery mode (`mcp_single` default when AI is enabled, `off` when disabled).

    Args:
        env_map: Optional environment mapping overriding ``os.environ``.
        ai_enabled: Optional pre-evaluated AI kill-switch boolean.

    Returns:
        Validated ``SchemaDiscoveryMode`` literal.
    """
    # Force schema discovery off whenever global AI enablement is disabled.
    effective_ai = is_ai_enabled(env_map) if ai_enabled is None else ai_enabled
    if not effective_ai:
        return "off"
    # Fall back cleanly to mcp_single for unset or unrecognized mode tokens.
    src = os.environ if env_map is None else env_map
    raw = str(src.get("EDUOSS_IDE_SCHEMA_DISCOVERY_MODE") or DEFAULT_SCHEMA_DISCOVERY_MODE).strip().lower()
    return _SCHEMA_DISCOVERY_MODE_MAP.get(raw, DEFAULT_SCHEMA_DISCOVERY_MODE)
