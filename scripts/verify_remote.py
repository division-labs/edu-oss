#!/usr/bin/env python3
"""One-command cross-platform remote HTTPS certification runner (`make verify-remote`)."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlparse

import requests


class RemoteStepResult(TypedDict, total=False):
    """Typed result row for a single remote certification gate."""

    check: str
    passed: bool
    status_code: int
    returncode: int
    detail: str


class RemoteVerificationSummary(TypedDict):
    """Typed aggregate report returned by `run_remote_verification()`."""

    base_url: str
    mode: str
    browser: str
    passed: bool
    steps: list[RemoteStepResult]

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.runtime_env import is_production_env

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def resolve_remote_mode(mode: str = "auto") -> str:
    """Resolve ``auto`` into ``standup`` (production/standup env) or ``demo``.

    Args:
        mode: Requested posture (``auto``, ``demo``, or ``standup``).

    Returns:
        Normalized posture string (``demo`` or ``standup``).
    """
    # Normalize caller input and preserve explicit demo/standup overrides.
    cleaned = mode.strip().lower()
    if cleaned in {"demo", "standup"}:
        return cleaned
    # Map `auto` based on active EDUOSS_ENV / EDUOSS_SECURITY_PROFILE posture.
    if cleaned == "auto":
        return "standup" if is_production_env() else "demo"
    raise ValueError(f"Invalid verify-remote mode {mode!r}; expected auto, demo, or standup.")


def validate_remote_base_url(raw_url: str) -> str:
    """Enforce HTTPS-only remote certification targets and return normalized origin.

    Args:
        raw_url: Raw target URL supplied via ``--base-url``.

    Returns:
        Normalized HTTPS base URL without trailing slash.
    """
    # Strip trailing slashes and reject non-HTTPS or hostless URLs fail-closed.
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    # Refuse plaintext HTTP or empty hostname targets before any network probe runs.
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"Remote verification requires an https:// URL with a hostname (got {raw_url!r}).")
    return cleaned


def default_browser_for_platform(system_name: str | None = None) -> str:
    """Select the default installed Playwright browser channel for the active OS.

    Args:
        system_name: Optional OS name override (defaults to ``platform.system()``).

    Returns:
        Playwright browser identifier (``"msedge"`` on Windows/macOS, else ``"chromium"``).
    """
    # Prefer preinstalled Edge on Windows/macOS and bundled Chromium on Linux.
    sys_name = (system_name or platform.system()).strip().lower()
    if sys_name == "windows":
        return "msedge"
    # Use Edge channel on macOS as well when available, else default to Chromium.
    if sys_name == "darwin":
        return "msedge"
    return "chromium"


def normalize_ca_cert_path(ca_cert: str | None) -> str | None:
    """Expand user home shortcuts (`~`) on an optional CA certificate bundle path.

    Args:
        ca_cert: Optional path to a PEM CA certificate bundle.

    Returns:
        Expanded filesystem path string, or ``None`` when blank.
    """
    # Strip whitespace and return None when no explicit CA bundle was provided.
    cleaned = (ca_cert or "").strip()
    if not cleaned:
        return None
    # Expand leading `~` so TLS clients receive a concrete absolute path.
    return str(Path(cleaned).expanduser())


def check_remote_https_health(base_url: str, *, ca_cert: str | None = None, timeout: int = 10) -> RemoteStepResult:
    """Verify strict TLS HTTPS reachability at ``/caddy-healthz``.

    Args:
        base_url: Normalized remote HTTPS Portal origin.
        ca_cert: Optional explicit Root CA bundle path for strict TLS validation.
        timeout: HTTP timeout in seconds.

    Returns:
        ``RemoteStepResult`` recording HTTP status and pass/fail outcome.
    """
    # Expand `~` and enforce strict TLS verification (system trust store or explicit CA cert).
    resolved_ca = normalize_ca_cert_path(ca_cert)
    verify: bool | str = resolved_ca if resolved_ca else True
    resp = requests.get(f"{base_url}/caddy-healthz", verify=verify, timeout=timeout)
    passed = resp.status_code == 200
    # Return structured health probe status for CLI and JSON summaries.
    return {
        "check": "strict_https_healthz",
        "passed": passed,
        # Capture raw HTTP status code and human-readable target URL detail.
        "status_code": resp.status_code,
        "detail": f"GET {base_url}/caddy-healthz -> HTTP {resp.status_code}",
    }


def check_remote_ollama_blocked(base_url: str, *, timeout: int = 3) -> RemoteStepResult:
    """Verify external Ollama port ``:11434`` is blocked on non-loopback remote hosts.

    Args:
        base_url: Normalized remote HTTPS Portal origin.
        timeout: Short connection timeout in seconds.

    Returns:
        ``RemoteStepResult`` failing if remote ``:11434`` answers over LAN/WAN.
    """
    # Skip external firewall check on loopback hosts where local Ollama is expected.
    host = (urlparse(base_url).hostname or "").strip().lower()
    if host in _LOOPBACK_HOSTS:
        # Mark loopback check passing without probing external firewall rules.
        return {
            "check": "ollama_port_blocked",
            "passed": True,
            "detail": f"Loopback host {host}; external LAN firewall check skipped.",
        }
    # Probe remote `:11434` and fail closed if Ollama responds outside loopback.
    try:
        resp = requests.get(f"http://{host}:11434/api/tags", timeout=timeout)
        return {
            "check": "ollama_port_blocked",
            # Report actionable firewall remediation when Ollama is externally reachable.
            "passed": False,
            "status_code": resp.status_code,
            "detail": (
                f"SECURITY FAIL: Ollama responded on http://{host}:11434/api/tags (HTTP {resp.status_code}). "
                # Point operator to platform-native firewall lockdown generator.
                "Lock down :11434 via `scripts/setup_center_node.py --platform auto`."
            ),
        }
    except requests.RequestException:
        # Connection refusal or timeout confirms host firewall blocks external `:11434`.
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
        python_bin: Active Python interpreter executable path.
        base_url: Normalized remote HTTPS Portal origin.
        mode: Certification posture (``"demo"`` or ``"standup"``).
        browser: Playwright browser channel name.
        include_mlflow: Enable MLflow checks in browser E2E.
        include_ide: Enable VSCodium IDE checks in browser E2E.
        include_ide_notebook: Enable VSCodium notebook execution in browser E2E.
        skip_browser: Omit Playwright browser E2E when ``True``.

    Returns:
        Ordered list of ``(step_name, command_argv)`` tuples.
    """
    # Always run non-destructive Diamond E2E and Security Red-Team gates first.
    cmds: list[tuple[str, list[str]]] = [
        (
            "diamond_e2e",
            [python_bin, "scripts/verify_diamond_e2e.py", "--mode", mode, "--base-url", base_url],
        ),
        # Follow with automated unauthenticated/RBAC/header-spoof Red-Team probes.
        (
            "security_redteam",
            [python_bin, "scripts/security_redteam.py", "--mode", mode, "--base-url", base_url],
        ),
    ]
    # Append strict-TLS 4-persona Playwright browser E2E unless explicitly skipped.
    if not skip_browser:
        e2e_cmd = [
            python_bin,
            "scripts/verify_portal_e2e.py",
            # Enforce strict TLS verification against the remote HTTPS origin.
            "--base-url",
            base_url,
            # Pass selected Playwright browser channel and strict TLS requirement.
            "--browser",
            browser,
            "--strict-tls",
        ]
        # Forward optional MLflow and VSCodium browser E2E flags when requested.
        if include_mlflow:
            e2e_cmd.append("--include-mlflow")
        # Include optional VSCodium IDE and live notebook execution flags.
        if include_ide:
            e2e_cmd.append("--include-ide")
        if include_ide_notebook:
            e2e_cmd.append("--include-ide-notebook")
        # Append browser E2E step after HTTP and Red-Team certification gates.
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
) -> RemoteVerificationSummary:
    """Run all non-destructive strict-TLS remote certification gates against an EduOSS host.

    Args:
        base_url: Target remote HTTPS Portal origin.
        mode: Certification posture (``"demo"`` or ``"standup"``).
        browser: Optional Playwright browser channel override.
        ca_cert: Optional explicit Root CA PEM bundle path for strict TLS.
        include_mlflow: Enable MLflow checks in browser E2E.
        include_ide: Enable VSCodium IDE checks in browser E2E.
        include_ide_notebook: Execute VSCodium notebook in browser E2E.
        skip_browser: Skip Playwright browser E2E when ``True``.
        repo_root: Repository root directory for subprocess execution.

    Returns:
        ``RemoteVerificationSummary`` containing per-step results and overall pass flag.
    """
    # Validate HTTPS origin and resolve platform-default browser channel.
    normalized_url = validate_remote_base_url(base_url)
    effective_mode = resolve_remote_mode(mode)
    selected_browser = (browser or "").strip() or default_browser_for_platform()
    # Expand optional CA cert path and initialize the ordered verification step list.
    resolved_ca = normalize_ca_cert_path(ca_cert)
    steps: list[RemoteStepResult] = []

    # Step 1: Verify strict TLS HTTPS reachability at `/caddy-healthz`.
    try:
        steps.append(check_remote_https_health(normalized_url, ca_cert=resolved_ca))
    except (requests.RequestException, OSError) as exc:
        # Record strict-TLS or missing-CA failure clearly so downstream gates halt immediately.
        steps.append(
            {
                "check": "strict_https_healthz",
                "passed": False,
                "detail": f"Strict TLS probe failed at {normalized_url}/caddy-healthz: {exc}",
            }
        )

    # Step 2: Confirm remote Ollama port `:11434` is blocked externally.
    steps.append(check_remote_ollama_blocked(normalized_url))

    # Proceed to full Diamond, Red-Team, and browser E2E gates only when TLS & firewall checks pass.
    if all(bool(s.get("passed")) for s in steps):
        env_extra: dict[str, str] = {}
        # Propagate optional expanded explicit CA bundle into downstream `requests` probes.
        if resolved_ca:
            env_extra["EDUOSS_CA_CERT"] = resolved_ca
            env_extra["REQUESTS_CA_BUNDLE"] = resolved_ca
        run_env = {**os.environ, **env_extra}
        # Assemble ordered certification commands for the target remote origin.
        cmds = build_remote_suite_commands(
            python_bin=sys.executable,
            base_url=normalized_url,
            mode=effective_mode,
            # Pass selected browser and optional MLflow/IDE E2E flags.
            browser=selected_browser,
            include_mlflow=include_mlflow,
            # Forward optional VSCodium IDE and skip-browser toggles.
            include_ide=include_ide,
            include_ide_notebook=include_ide_notebook,
            skip_browser=skip_browser,
        )
        # Execute each certification gate sequentially and capture concise tail diagnostics.
        for name, cmd in cmds:
            res = subprocess.run(cmd, cwd=repo_root, env=run_env, capture_output=True, text=True, check=False)
            tail = ((res.stdout or "") + "\n" + (res.stderr or "")).strip().splitlines()[-3:]
            # Record step pass/fail status, return code, and last 3 log lines.
            steps.append(
                {
                    "check": name,
                    "passed": res.returncode == 0,
                    # Persist process exit code alongside concise tail diagnostics.
                    "returncode": res.returncode,
                    "detail": " | ".join(tail) if tail else f"exit={res.returncode}",
                }
            )

    # Return aggregate pass/fail summary across all executed remote gates.
    return {
        "base_url": normalized_url,
        "mode": effective_mode,
        # Include resolved browser channel, overall pass flag, and per-step results.
        "browser": selected_browser,
        "passed": all(bool(s.get("passed")) for s in steps),
        "steps": steps,
    }


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and run strict-TLS remote certification gates.

    Args:
        argv: Optional CLI argument list for test invocation.

    Returns:
        Exit code ``0`` when all remote checks pass, else ``1``.
    """
    # Parse target HTTPS URL, certification mode, browser channel, and optional flags.
    parser = argparse.ArgumentParser(description="Run strict-TLS cross-platform remote certification against an EduOSS host.")
    parser.add_argument("--base-url", required=True, help="Target HTTPS Portal origin (e.g., https://demo.university.edu)")
    parser.add_argument("--mode", choices=("auto", "demo", "standup"), default="auto", help="Certification posture (default: auto)")
    # Optional browser channel and explicit Root CA bundle override flags.
    parser.add_argument("--browser", default="", help="Playwright browser channel (msedge, chrome, webkit, firefox, chromium)")
    parser.add_argument("--ca-cert", default="", help="Optional path to exported eduoss-caddy-root-ca.crt for strict TLS")
    parser.add_argument("--include-mlflow", action="store_true", help="Include MLflow checks in browser E2E")
    # Optional IDE/notebook checks, browser skip, and JSON machine-output switches.
    parser.add_argument("--include-ide", action="store_true", help="Include VSCodium IDE checks in browser E2E")
    parser.add_argument("--include-ide-notebook", action="store_true", help="Execute VSCodium notebook in browser E2E")
    # Allow skipping Playwright browser E2E or emitting JSON for CI pipelines.
    parser.add_argument("--skip-browser", action="store_true", help="Skip Playwright browser E2E (run HTTP/Red-Team gates only)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    args = parser.parse_args(argv)

    # Execute remote verification suite and render JSON or human-readable report.
    summary = run_remote_verification(
        base_url=args.base_url,
        mode=args.mode,
        browser=args.browser or None,
        # Forward optional CA path and browser/MLflow/IDE feature switches.
        ca_cert=args.ca_cert.strip() or None,
        include_mlflow=bool(args.include_mlflow),
        # Pass optional VSCodium IDE/notebook and skip-browser settings.
        include_ide=bool(args.include_ide),
        include_ide_notebook=bool(args.include_ide_notebook),
        skip_browser=bool(args.skip_browser),
    )
    # Emit JSON payload for CI/automation or compact `[PASS]/[FAIL]` table for operators.
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        # Print one compact status line per certification gate followed by overall verdict.
        for step in summary["steps"]:
            tag = "PASS" if step.get("passed") else "FAIL"
            print(f"[{tag}] {step.get('check')}: {step.get('detail')}")
        # Print final pass/fail banner and exit with matching POSIX status code.
        print(f"Remote Verification ({summary['base_url']}): {'PASSED' if summary['passed'] else 'FAILED'}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
