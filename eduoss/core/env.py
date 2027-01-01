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
    """
    src = os.environ if env_map is None else env_map
    source_mode = (src.get("SOURCE_MODE") or "synthetic").strip().lower() or "synthetic"
    default_target = (src.get("INGESTION_TARGET") or "postgres_ods").strip().lower() or "postgres_ods"
    ods_host = (src.get("ODS_POSTGRES_HOST") or "").strip()
    is_external_ods = bool(ods_host and ods_host.lower() not in _LOCAL_ODS_HOSTS)

    source_targets: dict[str, str] = {}
    raw_targets = (src.get("EDUOSS_SOURCE_TARGETS_JSON") or "").strip()
    if raw_targets:
        try:
            parsed = json.loads(raw_targets)
            if isinstance(parsed, dict):
                source_targets = {
                    str(k).strip().lower(): str(v).strip().lower()
                    for k, v in parsed.items()
                    if str(k).strip() and str(v).strip()
                }
        except ValueError:
            source_targets = {}
    for key, val in src.items():
        if key.endswith("_INGESTION_TARGET") and key != "INGESTION_TARGET" and str(val).strip():
            prefix = key.removesuffix("_INGESTION_TARGET").strip().lower()
            if prefix:
                source_targets[prefix] = str(val).strip().lower()

    any_postgres_target = default_target == "postgres_ods" or any(
        t == "postgres_ods" for t in source_targets.values()
    )

    if source_mode == "synthetic":
        mode = "local_postgres_ods"
        uses_local = True
    elif not any_postgres_target:
        mode = "lakehouse_only"
        uses_local = False
    elif is_external_ods:
        mode = "external_postgres_ods"
        uses_local = False
    else:
        mode = "local_postgres_ods"
        uses_local = True

    return {
        "mode": mode,
        "uses_local_postgres": uses_local,
        "is_external_postgres": is_external_ods and any_postgres_target and source_mode == "campus",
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
    """Return True when a native Ollama server is listening on the host."""
    try:
        with urlopen(url, timeout=timeout_s) as resp:
            return int(getattr(resp, "status", 200)) == 200
    except (OSError, URLError, ValueError):
        return False


def detect_nvidia_gpu_and_runtime(
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> tuple[bool, bool]:
    """Return (has_nvidia_gpu, has_nvidia_docker_runtime) without raising on CPU/macOS hosts."""
    runner = cmd_runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, check=False))
    has_gpu = False
    if shutil.which("nvidia-smi") or cmd_runner is not None:
        smi = runner(["nvidia-smi", "-L"])
        has_gpu = smi.returncode == 0 and "GPU" in (smi.stdout or "")
    has_runtime = False
    if has_gpu:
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
    """Resolve host-GPU-first -> 2-bit Gemma 4 26B MoE CPU-fallback Ollama routing."""
    sys_name = system_name if system_name is not None else platform.system()
    arch = machine_arch if machine_arch is not None else platform.machine()
    is_apple_silicon = sys_name == "Darwin" and arch.lower() in {"arm64", "aarch64"}

    host_reachable = host_ollama_probe() if host_ollama_probe is not None else detect_host_ollama_reachable()
    has_nvidia_gpu, has_nvidia_runtime = (
        nvidia_probe() if nvidia_probe is not None else detect_nvidia_gpu_and_runtime()
    )

    upstream = configured_upstream.strip()
    use_gpu_container = gpu_profile_requested and not (host_reachable and not gpu_profile_requested)
    use_nvidia_overlay = bool(use_gpu_container and has_nvidia_runtime)

    if not upstream:
        if use_gpu_container:
            upstream = "ollama:11434"
        else:
            upstream = "host.docker.internal:11434"

    env_low = eduoss_env.strip().lower()
    sec_low = security_profile.strip().lower()
    is_standup = env_low == "production" or sec_low == "standup"

    model = configured_model.strip()
    if not model:
        if is_apple_silicon and not use_gpu_container:
            model = DEFAULT_GEMMA_MLX_MODEL
        elif has_nvidia_gpu or (is_apple_silicon and host_reachable):
            model = DEFAULT_GEMMA_GPU_MODEL
        elif allow_cpu_fallback or not is_standup:
            model = DEFAULT_GEMMA_CPU_2BIT_MODEL
        else:
            model = DEFAULT_GEMMA_GPU_MODEL

    accel_mode = (
        "apple_mlx"
        if (is_apple_silicon and upstream.startswith("host.docker.internal"))
        else ("nvidia_container" if use_nvidia_overlay else ("nvidia_host" if has_nvidia_gpu and upstream.startswith("host.docker.internal") else "cpu_2bit"))
    )
    return {
        "upstream": upstream,
        "model": model,
        "use_gpu_container": use_gpu_container,
        "use_nvidia_overlay": use_nvidia_overlay,
        "host_ollama_reachable": host_reachable,
        "has_nvidia_gpu": has_nvidia_gpu,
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
    """Strip a single-host path prefix (e.g. /helpdesk, /superset) to obtain the root origin."""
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
    """Resolve DUCKDB_PATH relative to `repo_root` when not already absolute."""
    raw = os.getenv(env_var, "").strip() or default_rel
    p = Path(raw)
    return p if p.is_absolute() else (repo_root / p).resolve()


def parse_env_file(env_path: Path) -> dict[str, str]:
    """Parse a `.env` file using pure stdlib without requiring `python-dotenv`."""
    if not env_path.is_file():
        return {}
    parsed: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, val = stripped.split("=", 1)
        cleaned_key = key.strip()
        if cleaned_key:
            parsed[cleaned_key] = val.strip().strip('"').strip("'")
    return parsed


def load_env_defaults(env_path: Path) -> None:
    r"""Load `.env` via python-dotenv when installed, falling back to pure-stdlib parsing."""
    if not env_path.is_file():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        for key, val in parse_env_file(env_path).items():
            os.environ.setdefault(key, val)
        return
    load_dotenv(env_path)


def venv_bin_dir(repo_root: Path) -> Path:
    r"""Return `.venv/Scripts` on Windows or `.venv/bin` on POSIX."""
    return repo_root / ".venv" / ("Scripts" if os.name == "nt" else "bin")


def venv_executable(name: str, repo_root: Path) -> Path:
    r"""Resolve an executable inside `.venv`, appending `.exe` on Windows when needed."""
    bin_dir = venv_bin_dir(repo_root)
    if os.name == "nt" and not name.lower().endswith(".exe"):
        exe = bin_dir / f"{name}.exe"
        if exe.is_file():
            return exe
    return bin_dir / name


def container_logs_tail(container: str, lines: int = 25) -> str:
    r"""Return the trailing log lines from a Docker container for error diagnostics."""
    res = subprocess.run(
        ["docker", "logs", "--tail", str(lines), container],
        capture_output=True,
        text=True,
        check=False,
    )
    out = (res.stdout + "\n" + res.stderr).strip()
    return f"\n--- {container} last {lines} log lines ---\n{out}" if out else ""


def wait_for_container_healthy(container: str, timeout_s: int = 180) -> None:
    """Poll `docker inspect` until a container reports `healthy` or `running`."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = subprocess.run(
            [
                "docker",
                "inspect",
                "--format",
                "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
                container,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        state = res.stdout.strip().lower()
        if state in {"healthy", "running"}:
            return
        if state in {"exited", "dead"}:
            raise RuntimeError(f"Container {container} stopped unexpectedly (state={state}).{container_logs_tail(container)}")
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for container {container} to become healthy.{container_logs_tail(container)}")


def wait_for_exited_zero(container: str, timeout_s: int = 420) -> None:
    """Poll an init container until it exits with status code 0."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Status}}:{{.State.ExitCode}}", container],
            capture_output=True,
            text=True,
            check=False,
        )
        raw = res.stdout.strip().lower()
        if raw == "exited:0":
            return
        if raw.startswith("exited:"):
            raise RuntimeError(f"Init container {container} failed ({raw}).{container_logs_tail(container)}")
        time.sleep(3)
    raise RuntimeError(f"Timed out waiting for init container {container}.{container_logs_tail(container)}")


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def resolve_blueprint_path(relative_path: str, repo_root: Path) -> Path:
    """Resolve a Layer 1/2 blueprint asset, preferring an optional EDUOSS_BLUEPRINT_DIR override if present."""
    override_root = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
    if override_root:
        candidate = (Path(override_root) / relative_path).resolve()
        try:
            candidate.relative_to(Path(override_root).resolve())
        except ValueError:
            candidate = Path()
        if candidate.is_file():
            return candidate
    return repo_root / relative_path


def resolve_local_ca_verify(
    repo_root: Path,
    env_map: dict[str, str] | None = None,
) -> bool | str:
    """Return configured local CA bundle path for HTTPS probes, or True for system trust."""
    src = env_map if env_map is not None else os.environ
    explicit = str(src.get("EDUOSS_CA_CERT", "")).strip()
    if explicit:
        explicit_path = Path(explicit).expanduser()
        if explicit_path.is_file():
            return str(explicit_path)

    raw_domain = str(src.get("EDUOSS_DOMAIN", "")).strip().lower()
    if not raw_domain:
        base_url = str(src.get("EDUOSS_BASE_URL", "")).strip()
        raw_domain = (urlparse(base_url).hostname or "").strip().lower() if base_url else "localhost"
    is_loopback = raw_domain in _LOOPBACK_HOSTS

    demo_dir = str(src.get("EDUOSS_DEMO_TLS_DIR", "")).strip()
    exported_ca = repo_root / "data" / "exports" / "eduoss-caddy-root-ca.crt"
    byo_ca = repo_root / "deploy" / "tls" / "certs" / "ca.crt"
    if is_loopback:
        candidates = [
            *([Path(demo_dir).expanduser() / "root.crt"] if demo_dir else []),
            byo_ca,
            Path.home() / ".eduoss" / "demo-tls" / "root.crt",
            exported_ca,
        ]
    else:
        candidates = [byo_ca, exported_ca]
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
    """Build a canonical `docker compose` CLI invocation across lifecycle scripts."""
    cmd = ["docker", "compose", "-f", str(repo_root / compose_file)]
    for extra_file in extra_compose_files:
        cmd.extend(["-f", str(repo_root / extra_file)])
    if project:
        cmd.extend(["-p", project])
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
    """Execute a command inside a running Docker container with optional stdin and StepProgress routing."""
    full = ["docker", "exec"]
    for key, val in (env_vars or {}).items():
        full.extend(["-e", f"{key}={val}"])
    payload: str | None = stdin_text
    if stdin_path is not None:
        payload = stdin_path.read_text(encoding="utf-8")
    if payload is not None:
        full.append("-i")
    full.extend([container, *cmd])
    if ui is not None:
        return ui.run(full, input_text=payload, check=check)
    return subprocess.run(full, input=payload, text=True, check=check)


def is_remote_target(base_url: str) -> bool:
    """Return True when `base_url` points to a non-loopback remote Center Node."""
    cleaned = base_url.strip()
    if not cleaned:
        return False
    host = (urlparse(cleaned).hostname or "localhost").strip().lower()
    return host not in _LOOPBACK_HOSTS


def detect_active_compose_project(
    preferred: tuple[str, ...] = ("eduoss_demo", "eduoss_prod", "eduoss"),
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
    *,
    target_base_url: str | None = None,
) -> str | None:
    """Detect a running zero-trust Compose project on the local host (always None for remote targets)."""
    if target_base_url and is_remote_target(target_base_url):
        return None
    runner = cmd_runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, check=False))
    if cmd_runner is None and shutil.which("docker") is None:
        return None
    res = runner(["docker", "ps", "--format", "{{.Names}}"])
    if res.returncode != 0:
        return None
    running = {ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()}
    for proj in preferred:
        if f"{proj}-dagster-webserver-1" in running:
            return proj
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
    """Run a command inside the active zero-trust `eduoss_data_internal` network via dagster-webserver."""
    full = ["docker", "exec"]
    for key, val in (env_vars or {}).items():
        full.extend(["-e", f"{key}={val}"])
    if stdin_text is not None:
        full.append("-i")
    full.extend([f"{project}-dagster-webserver-1", *cmd])
    return subprocess.run(full, input=stdin_text, capture_output=True, text=True, check=False, timeout=timeout)


def cleanup_managed_user_workspaces(remove: bool = True) -> list[str]:
    """Stop (and optionally remove) dynamically brokered `eduoss.component=user-workspace` containers."""
    if not shutil.which("docker"):
        return []
    listed = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=eduoss.component=user-workspace"],
        capture_output=True,
        text=True,
        check=False,
    )
    cids = [ln.strip() for ln in (listed.stdout or "").splitlines() if ln.strip()]
    if not cids:
        return []
    if remove:
        subprocess.run(["docker", "rm", "-f", *cids], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        subprocess.run(["docker", "stop", *cids], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return cids


def resolve_portal_base_url(env_map: dict[str, str] | None = None) -> str:
    """Resolve canonical HTTPS portal base URL (matching Caddy default_sni / SAN)."""
    src = env_map if env_map is not None else os.environ
    explicit = str(src.get("EDUOSS_BASE_URL", "")).strip().rstrip("/")
    if explicit:
        return explicit
    domain = str(src.get("EDUOSS_DOMAIN", "")).strip() or "localhost"
    return f"https://{domain}"


def load_merged_env(
    repo_root: Path,
    filenames: tuple[str, ...] = (".env",),
    *,
    include_os_environ: bool = True,
    env_override: dict[str, str] | None = None,
) -> dict[str, str]:
    """Merge repository env files, process environment, and explicit overrides deterministically."""
    merged: dict[str, str] = {}
    for fname in filenames:
        merged.update(parse_env_file(repo_root / fname))
    if include_os_environ:
        merged.update({k: v for k, v in os.environ.items() if v is not None})
    if env_override is not None:
        merged.update(env_override)
    return merged


def load_python_module(module_name: str, path: Path) -> Any:
    """Load an arbitrary repository Python file cleanly via importlib without mutating sys.path."""
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load Python module spec from {path}")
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
    """Resolve current commit provenance from `EDUOSS_GIT_SHA`, host `git`, or `EDUOSS_IMAGE_TAG`."""
    env_sha = os.getenv("EDUOSS_GIT_SHA", "").strip()
    if env_sha:
        return env_sha[:40]
    try:
        res = subprocess.run(
            ["git", "--no-pager", "rev-parse", f"--short={max(4, short)}", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        out = res.stdout.strip()
        if res.returncode == 0 and out:
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    if fallback_to_image_tag:
        img_tag = os.getenv("EDUOSS_IMAGE_TAG", "").strip()
        if img_tag:
            return img_tag
    return default


def is_ai_enabled(env_map: Mapping[str, str] | None = None) -> bool:
    """Return False when either `EDUOSS_ENABLE_AI` or `EDUOSS_EDUAI_ENABLED` disables local AI."""
    src = os.environ if env_map is None else env_map
    disabled_tokens = {"0", "false", "no", "off"}
    for key in ("EDUOSS_ENABLE_AI", "EDUOSS_EDUAI_ENABLED"):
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
    """Resolve validated IDE schema-discovery mode (`mcp_single` default when AI is enabled, `off` when disabled)."""
    effective_ai = is_ai_enabled(env_map) if ai_enabled is None else ai_enabled
    if not effective_ai:
        return "off"
    src = os.environ if env_map is None else env_map
    raw = str(src.get("EDUOSS_IDE_SCHEMA_DISCOVERY_MODE") or DEFAULT_SCHEMA_DISCOVERY_MODE).strip().lower()
    return _SCHEMA_DISCOVERY_MODE_MAP.get(raw, DEFAULT_SCHEMA_DISCOVERY_MODE)
