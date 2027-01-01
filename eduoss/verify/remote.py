#!/usr/bin/env python3
"""One-command cross-platform remote HTTPS certification runner (`make verify-remote`)."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlparse

import requests
from eduoss.core.clients import get_http_session


class RemoteStepResult(TypedDict, total=False):
    """Typed result row for a single remote certification gate."""

    check: str
    passed: bool
    status_code: int
    returncode: int
    elapsed_s: float
    detail: str


class RemoteVerificationSummary(TypedDict):
    """Typed aggregate report returned by `run_remote_verification()`."""

    base_url: str
    mode: str
    browser: str
    passed: bool
    steps: list[RemoteStepResult]

REPO_ROOT = Path(__file__).resolve().parents[2]

from eduoss.core.env import is_production_env

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def resolve_remote_mode(mode: str = "auto") -> str:
    """Resolve `auto` into `standup` (production/standup env) or `demo`.

    Args:
        mode: Requested verification mode (`auto`, `demo`, or `standup`).

    Returns:
        Normalized mode string (`demo` or `standup`).

    Raises:
        ValueError: If `mode` is not one of the supported values.
    """
    # Normalize caller input before checking explicit mode overrides.
    cleaned = mode.strip().lower()
    if cleaned in {"demo", "standup"}:
        return cleaned
    # Auto-detect standup posture from active production environment flags.
    if cleaned == "auto":
        return "standup" if is_production_env() else "demo"
    raise ValueError(f"Invalid verify-remote mode {mode!r}; expected auto, demo, or standup.")


def validate_remote_base_url(raw_url: str) -> str:
    """Enforce HTTPS-only remote certification targets and return normalized origin.

    Args:
        raw_url: Candidate base URL supplied by the operator.

    Returns:
        Trimmed HTTPS origin without a trailing slash.

    Raises:
        ValueError: If the URL is not `https://` or omits a hostname.
    """
    # Strip surrounding whitespace and trailing slashes before URL parsing.
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    # Fail closed on non-HTTPS schemes or hostless targets.
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"Remote verification requires an https:// URL with a hostname (got {raw_url!r}).")
    return cleaned


def default_browser_for_platform(system_name: str | None = None) -> str:
    """Select the default installed Playwright browser channel for the active OS.

    Args:
        system_name: Optional OS name override (defaults to `platform.system()`).

    Returns:
        Playwright browser channel identifier (`msedge` or `chromium`).
    """
    # Normalize the OS identifier for cross-platform channel selection.
    sys_name = (system_name or platform.system()).strip().lower()
    if sys_name == "windows":
        return "msedge"
    # Prefer installed Edge on macOS and Chromium elsewhere.
    if sys_name == "darwin":
        return "msedge"
    return "chromium"


def normalize_ca_cert_path(ca_cert: str | None) -> str | None:
    """Expand user home shortcuts (`~`) on an optional CA certificate bundle path.

    Args:
        ca_cert: Optional path string to an exported Caddy Root CA certificate.

    Returns:
        Expanded filesystem path string, or `None` when omitted.
    """
    # Return None when no custom CA bundle was supplied.
    cleaned = (ca_cert or "").strip()
    if not cleaned:
        return None
    return str(Path(cleaned).expanduser())


def check_remote_https_health(base_url: str, *, ca_cert: str | None = None, timeout: int = 10) -> RemoteStepResult:
    """Verify strict TLS HTTPS reachability at `/caddy-healthz`.

    Args:
        base_url: Normalized HTTPS origin of the target EduOSS host.
        ca_cert: Optional path to a custom CA certificate bundle.
        timeout: HTTP request timeout in seconds.

    Returns:
        `RemoteStepResult` describing the strict-TLS health probe outcome.
    """
    # Resolve optional CA bundle while keeping TLS verification strictly enabled.
    resolved_ca = normalize_ca_cert_path(ca_cert)
    verify: bool | str = resolved_ca if resolved_ca else True
    # Execute strict HTTPS health probe against Caddy's dedicated endpoint.
    resp = get_http_session().get(f"{base_url}/caddy-healthz", verify=verify, timeout=timeout)
    passed = resp.status_code == 200
    # Package structured probe telemetry for the certification summary.
    return {
        "check": "strict_https_healthz",
        "passed": passed,
        # Capture raw HTTP status code and human-readable target summary.
        "status_code": resp.status_code,
        "detail": f"GET {base_url}/caddy-healthz -> HTTP {resp.status_code}",
    }


def check_remote_ollama_blocked(base_url: str, *, timeout: int = 3) -> RemoteStepResult:
    """Verify external Ollama port `:11434` is blocked on non-loopback remote hosts.

    Args:
        base_url: Normalized HTTPS origin of the target EduOSS host.
        timeout: Connection timeout in seconds for the negative port probe.

    Returns:
        `RemoteStepResult` indicating whether `:11434` is properly unreachable.
    """
    # Skip external firewall checks when targeting loopback development hosts.
    host = (urlparse(base_url).hostname or "").strip().lower()
    if host in _LOOPBACK_HOSTS:
        # Return an immediate pass for local development targets.
        return {
            "check": "ollama_port_blocked",
            "passed": True,
            "detail": f"Loopback host {host}; external LAN firewall check skipped.",
        }
    # Probe TCP :11434 directly; any HTTP response signals an exposed Ollama port.
    try:
        resp = get_http_session().get(f"http://{host}:11434/api/tags", timeout=timeout)
        # Report a hard security failure when the Ollama API responds remotely.
        return {
            "check": "ollama_port_blocked",
            "passed": False,
            # Include HTTP status and remediation pointer for host lockdown.
            "status_code": resp.status_code,
            "detail": (
                f"SECURITY FAIL: Ollama responded on http://{host}:11434/api/tags (HTTP {resp.status_code}). "
                "Lock down :11434 via `eduoss/ops/center_node.py --platform auto`."
            ),
        }
    # Treat connection refusal or timeout as expected perimeter isolation.
    except requests.RequestException:
        # Return pass telemetry confirming :11434 could not be reached remotely.
        return {
            "check": "ollama_port_blocked",
            "passed": True,
            "detail": f"Verified http://{host}:11434/api/tags is unreachable from remote client.",
        }


def build_remote_suite_commands(
    *,
    python_bin: str,
    base_url: str,
    mode: str = "demo",
    browser: str = "msedge",
    include_mlflow: bool = False,
    include_ide: bool = False,
    include_ide_notebook: bool = False,
    skip_browser: bool = False,
) -> list[tuple[str, list[str]]]:
    """Build the ordered remote certification command list.

    Args:
        python_bin: Path to the Python executable used to spawn child suites.
        base_url: Normalized HTTPS origin of the target EduOSS host.
        mode: Active verification posture (`demo` or `standup`).
        browser: Playwright browser channel name.
        include_mlflow: Whether to include MLflow browser probes.
        include_ide: Whether to include VSCodium IDE browser probes.
        include_ide_notebook: Whether to execute the VSCodium notebook probe.
        skip_browser: Whether to omit the Playwright browser E2E suite.

    Returns:
        Ordered list of `(check_name, argv)` command tuples.
    """
    # Always schedule Diamond E2E and adversarial Red-Team suites first.
    cmds: list[tuple[str, list[str]]] = [
        (
            "diamond_e2e",
            [python_bin, "-m", "eduoss.verify.diamond_e2e", "--mode", mode, "--base-url", base_url],
        ),
        # Schedule adversarial RBAC, SSRF, and SQL-injection red-team checks next.
        (
            "security_redteam",
            [python_bin, "-m", "eduoss.verify.redteam", "--mode", mode, "--base-url", base_url],
        ),
    ]
    # Append strict-TLS Playwright Portal E2E unless explicitly skipped.
    if not skip_browser:
        # Assemble base Playwright invocation with target origin and browser channel.
        e2e_cmd = [
            python_bin,
            "-m",
            "eduoss.verify.portal_e2e",
            # Target the normalized HTTPS base URL.
            "--base-url",
            base_url,
            # Pass selected Playwright channel and enforce strict TLS validation.
            "--browser",
            browser,
            "--strict-tls",
        ]
        # Attach optional MLflow and IDE browser verification flags.
        if include_mlflow:
            e2e_cmd.append("--include-mlflow")
        if include_ide:
            e2e_cmd.append("--include-ide")
        # Append notebook execution flag and register the browser E2E step.
        if include_ide_notebook:
            e2e_cmd.append("--include-ide-notebook")
        cmds.append(("portal_browser_e2e", e2e_cmd))
    return cmds


def run_remote_verification(
    *,
    base_url: str,
    mode: str = "auto",
    browser: str | None = None,
    ca_cert: str | None = None,
    include_mlflow: bool = False,
    include_ide: bool = False,
    include_ide_notebook: bool = False,
    skip_browser: bool = False,
    repo_root: Path = REPO_ROOT,
    on_step_start: Callable[[int, int, str], None] | None = None,
    on_step_done: Callable[[RemoteStepResult], None] | None = None,
) -> RemoteVerificationSummary:
    """Run all non-destructive strict-TLS remote certification gates against an EduOSS host.

    Args:
        base_url: Target HTTPS Portal origin.
        mode: Requested mode (`auto`, `demo`, or `standup`).
        browser: Optional Playwright browser channel override.
        ca_cert: Optional path to exported Caddy Root CA certificate.
        include_mlflow: Include MLflow browser verification.
        include_ide: Include VSCodium IDE browser verification.
        include_ide_notebook: Execute VSCodium notebook during browser verification.
        skip_browser: Skip Playwright browser verification.
        repo_root: Repository root working directory for child commands.
        on_step_start: Optional callback invoked before each step starts.
        on_step_done: Optional callback invoked immediately after each step finishes.

    Returns:
        Aggregated `RemoteVerificationSummary` with per-step outcomes and pass flag.
    """
    # Normalize target origin and certification posture mode.
    normalized_url = validate_remote_base_url(base_url)
    effective_mode = resolve_remote_mode(mode)
    # Resolve browser channel, custom CA path, and results accumulator.
    selected_browser = (browser or "").strip() or default_browser_for_platform()
    resolved_ca = normalize_ca_cert_path(ca_cert)
    steps: list[RemoteStepResult] = []
    # Pre-build child suite commands so total step count is known up front.
    cmds = build_remote_suite_commands(
        python_bin=sys.executable,
        base_url=normalized_url,
        mode=effective_mode,
        # Forward browser channel and optional MLflow/IDE flags to the command builder.
        browser=selected_browser,
        include_mlflow=include_mlflow,
        include_ide=include_ide,
        # Forward notebook and browser-skip toggles.
        include_ide_notebook=include_ide_notebook,
        skip_browser=skip_browser,
    )
    # Compute total certification steps (2 direct probes plus child suites).
    total_steps = 2 + len(cmds)

    def _record(step: RemoteStepResult) -> None:
        """Append `step` to results and emit live completion callback if configured."""
        steps.append(step)
        if on_step_done is not None:
            on_step_done(step)

    # Step 1: verify strict-TLS HTTPS reachability on `/caddy-healthz`.
    if on_step_start is not None:
        on_step_start(1, total_steps, "strict_https_healthz")
    t0 = time.monotonic()
    # Run the health check and attach elapsed wall-clock seconds.
    try:
        res_health = check_remote_https_health(normalized_url, ca_cert=resolved_ca)
        res_health["elapsed_s"] = round(time.monotonic() - t0, 2)
        _record(res_health)
    # Record connection/TLS errors cleanly instead of crashing the runner.
    except (requests.RequestException, OSError) as exc:
        # Capture failure details with elapsed time for reporting.
        _record(
            {
                "check": "strict_https_healthz",
                "passed": False,
                # Store elapsed probe time and formatted error detail.
                "elapsed_s": round(time.monotonic() - t0, 2),
                "detail": f"Strict TLS probe failed at {normalized_url}/caddy-healthz: {exc}",
            }
        )

    # Step 2: verify external Ollama port `:11434` is blocked from remote clients.
    if on_step_start is not None:
        on_step_start(2, total_steps, "ollama_port_blocked")
    t1 = time.monotonic()
    # Execute negative port check and record elapsed timing.
    res_ollama = check_remote_ollama_blocked(normalized_url)
    res_ollama["elapsed_s"] = round(time.monotonic() - t1, 2)
    _record(res_ollama)

    # Execute downstream E2E and red-team suites only when preflight checks passed.
    if all(bool(s.get("passed")) for s in steps):
        # Propagate custom CA bundle path to child Python requests and Playwright probes.
        env_extra: dict[str, str] = {}
        if resolved_ca:
            env_extra["EDUOSS_CA_CERT"] = resolved_ca
            env_extra["REQUESTS_CA_BUNDLE"] = resolved_ca
        # Merge CA overrides onto the current process environment.
        run_env = {**os.environ, **env_extra}
        # Run each certification command sequentially and capture concise tail output.
        for idx, (name, cmd) in enumerate(cmds, start=3):
            if on_step_start is not None:
                on_step_start(idx, total_steps, name)
            ts = time.monotonic()
            # Execute child suite and extract up to 3 trailing lines of diagnostic output.
            res = subprocess.run(cmd, cwd=repo_root, env=run_env, capture_output=True, text=True, check=False)
            tail = ((res.stdout or "") + "\n" + (res.stderr or "")).strip().splitlines()[-3:]
            # Record exit status, elapsed duration, and trailing diagnostic lines.
            _record(
                {
                    "check": name,
                    "passed": res.returncode == 0,
                    # Store child exit code, wall-clock duration, and condensed tail.
                    "returncode": res.returncode,
                    "elapsed_s": round(time.monotonic() - ts, 2),
                    "detail": " | ".join(tail) if tail else f"exit={res.returncode}",
                }
            )

    # Return final structured certification summary.
    return {
        "base_url": normalized_url,
        "mode": effective_mode,
        # Include selected browser, overall pass state, and all step rows.
        "browser": selected_browser,
        "passed": all(bool(s.get("passed")) for s in steps),
        "steps": steps,
    }


def _step_hint(check_name: str) -> str:
    """Return an optional human progress hint for long-running verification steps."""
    if check_name == "portal_browser_e2e":
        return " (testing 4 personas across consoles — may take 20-60s)"
    return ""


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, execute remote certification, and print human or JSON results.

    Args:
        argv: Optional argument list override for testing.

    Returns:
        Process exit code (`0` on full pass, `1` on any failed check).
    """
    # Configure CLI flags for remote target, posture, and browser channel.
    parser = argparse.ArgumentParser(description="Run strict-TLS cross-platform remote certification against an EduOSS host.")
    parser.add_argument("--base-url", required=True, help="Target HTTPS Portal origin (e.g., https://demo.university.edu)")
    parser.add_argument("--mode", choices=("auto", "demo", "standup"), default="auto", help="Certification posture (default: auto)")
    parser.add_argument("--browser", default="", help="Playwright browser channel (msedge, chrome, webkit, firefox, chromium)")
    # Register optional CA bundle and MLflow/IDE browser toggles.
    parser.add_argument("--ca-cert", default="", help="Optional path to exported eduoss-caddy-root-ca.crt for strict TLS")
    parser.add_argument("--include-mlflow", action="store_true", help="Include MLflow checks in browser E2E")
    parser.add_argument("--include-ide", action="store_true", help="Include VSCodium IDE checks in browser E2E")
    # Register notebook execution, browser skip, and JSON output flags.
    parser.add_argument("--include-ide-notebook", action="store_true", help="Execute VSCodium notebook in browser E2E")
    parser.add_argument("--skip-browser", action="store_true", help="Skip Playwright browser E2E (run HTTP/Red-Team gates only)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    args = parser.parse_args(argv)

    def _on_start(idx: int, total: int, name: str) -> None:
        """Print a flushed progress banner before each step starts."""
        print(f"  [{idx}/{total}] Running {name}{_step_hint(name)}...", flush=True)

    def _on_done(step: RemoteStepResult) -> None:
        """Print a flushed pass/fail summary line with elapsed timing after each step.

        Args:
            step: Completed `RemoteStepResult` entry to render.
        """
        tag = "PASS" if step.get("passed") else "FAIL"
        elapsed = step.get("elapsed_s")
        timing = f" ({elapsed:.1f}s)" if isinstance(elapsed, (int, float)) else ""
        print(f"[{tag}] {step.get('check')}{timing}: {step.get('detail')}", flush=True)

    # Emit an initial target banner when running in interactive human-readable mode.
    if not args.json:
        target = validate_remote_base_url(args.base_url)
        eff_mode = resolve_remote_mode(args.mode)
        # Resolve effective browser channel and print flushed header line.
        sel_browser = (args.browser or "").strip() or default_browser_for_platform()
        print(f"==> Remote verification against {target} (mode={eff_mode}, browser={sel_browser})", flush=True)

    # Execute all remote verification gates with optional live progress streaming.
    summary = run_remote_verification(
        base_url=args.base_url,
        mode=args.mode,
        browser=args.browser or None,
        # Forward optional CA cert path and profile-gated browser flags.
        ca_cert=args.ca_cert.strip() or None,
        include_mlflow=bool(args.include_mlflow),
        include_ide=bool(args.include_ide),
        include_ide_notebook=bool(args.include_ide_notebook),
        # Attach live progress callbacks unless machine-readable JSON was requested.
        skip_browser=bool(args.skip_browser),
        on_step_start=None if args.json else _on_start,
        on_step_done=None if args.json else _on_done,
    )
    # Emit either machine-readable JSON or the final human-readable pass/fail banner.
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"Remote Verification ({summary['base_url']}): {'PASSED' if summary['passed'] else 'FAILED'}", flush=True)
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
