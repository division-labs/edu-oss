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
    """Resolve `auto` into `standup` (production/standup env) or `demo`."""
    cleaned = mode.strip().lower()
    if cleaned in {"demo", "standup"}:
        return cleaned
    if cleaned == "auto":
        return "standup" if is_production_env() else "demo"
    raise ValueError(f"Invalid verify-remote mode {mode!r}; expected auto, demo, or standup.")


def validate_remote_base_url(raw_url: str) -> str:
    """Enforce HTTPS-only remote certification targets and return normalized origin."""
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"Remote verification requires an https:// URL with a hostname (got {raw_url!r}).")
    return cleaned


def default_browser_for_platform(system_name: str | None = None) -> str:
    """Select the default installed Playwright browser channel for the active OS."""
    sys_name = (system_name or platform.system()).strip().lower()
    if sys_name == "windows":
        return "msedge"
    if sys_name == "darwin":
        return "msedge"
    return "chromium"


def normalize_ca_cert_path(ca_cert: str | None) -> str | None:
    """Expand user home shortcuts (`~`) on an optional CA certificate bundle path."""
    cleaned = (ca_cert or "").strip()
    if not cleaned:
        return None
    return str(Path(cleaned).expanduser())


def check_remote_https_health(base_url: str, *, ca_cert: str | None = None, timeout: int = 10) -> RemoteStepResult:
    """Verify strict TLS HTTPS reachability at `/caddy-healthz`."""
    resolved_ca = normalize_ca_cert_path(ca_cert)
    verify: bool | str = resolved_ca if resolved_ca else True
    resp = get_http_session().get(f"{base_url}/caddy-healthz", verify=verify, timeout=timeout)
    passed = resp.status_code == 200
    return {
        "check": "strict_https_healthz",
        "passed": passed,
        "status_code": resp.status_code,
        "detail": f"GET {base_url}/caddy-healthz -> HTTP {resp.status_code}",
    }


def check_remote_ollama_blocked(base_url: str, *, timeout: int = 3) -> RemoteStepResult:
    """Verify external Ollama port `:11434` is blocked on non-loopback remote hosts."""
    host = (urlparse(base_url).hostname or "").strip().lower()
    if host in _LOOPBACK_HOSTS:
        return {
            "check": "ollama_port_blocked",
            "passed": True,
            "detail": f"Loopback host {host}; external LAN firewall check skipped.",
        }
    try:
        resp = get_http_session().get(f"http://{host}:11434/api/tags", timeout=timeout)
        return {
            "check": "ollama_port_blocked",
            "passed": False,
            "status_code": resp.status_code,
            "detail": (
                f"SECURITY FAIL: Ollama responded on http://{host}:11434/api/tags (HTTP {resp.status_code}). "
                "Lock down :11434 via `eduoss/ops/center_node.py --platform auto`."
            ),
        }
    except requests.RequestException:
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
    """Build the ordered remote certification command list."""
    cmds: list[tuple[str, list[str]]] = [
        (
            "diamond_e2e",
            [python_bin, "-m", "eduoss.verify.diamond_e2e", "--mode", mode, "--base-url", base_url],
        ),
        (
            "security_redteam",
            [python_bin, "-m", "eduoss.verify.redteam", "--mode", mode, "--base-url", base_url],
        ),
    ]
    if not skip_browser:
        e2e_cmd = [
            python_bin,
            "-m",
            "eduoss.verify.portal_e2e",
            "--base-url",
            base_url,
            "--browser",
            browser,
            "--strict-tls",
        ]
        if include_mlflow:
            e2e_cmd.append("--include-mlflow")
        if include_ide:
            e2e_cmd.append("--include-ide")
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
    """Run all non-destructive strict-TLS remote certification gates against an EduOSS host."""
    normalized_url = validate_remote_base_url(base_url)
    effective_mode = resolve_remote_mode(mode)
    selected_browser = (browser or "").strip() or default_browser_for_platform()
    resolved_ca = normalize_ca_cert_path(ca_cert)
    steps: list[RemoteStepResult] = []
    cmds = build_remote_suite_commands(
        python_bin=sys.executable,
        base_url=normalized_url,
        mode=effective_mode,
        browser=selected_browser,
        include_mlflow=include_mlflow,
        include_ide=include_ide,
        include_ide_notebook=include_ide_notebook,
        skip_browser=skip_browser,
    )
    total_steps = 2 + len(cmds)

    def _record(step: RemoteStepResult) -> None:
        steps.append(step)
        if on_step_done is not None:
            on_step_done(step)

    if on_step_start is not None:
        on_step_start(1, total_steps, "strict_https_healthz")
    t0 = time.monotonic()
    try:
        res_health = check_remote_https_health(normalized_url, ca_cert=resolved_ca)
        res_health["elapsed_s"] = round(time.monotonic() - t0, 2)
        _record(res_health)
    except (requests.RequestException, OSError) as exc:
        _record(
            {
                "check": "strict_https_healthz",
                "passed": False,
                "elapsed_s": round(time.monotonic() - t0, 2),
                "detail": f"Strict TLS probe failed at {normalized_url}/caddy-healthz: {exc}",
            }
        )

    if on_step_start is not None:
        on_step_start(2, total_steps, "ollama_port_blocked")
    t1 = time.monotonic()
    res_ollama = check_remote_ollama_blocked(normalized_url)
    res_ollama["elapsed_s"] = round(time.monotonic() - t1, 2)
    _record(res_ollama)

    if all(bool(s.get("passed")) for s in steps):
        env_extra: dict[str, str] = {}
        if resolved_ca:
            env_extra["EDUOSS_CA_CERT"] = resolved_ca
            env_extra["REQUESTS_CA_BUNDLE"] = resolved_ca
        run_env = {**os.environ, **env_extra}
        for idx, (name, cmd) in enumerate(cmds, start=3):
            if on_step_start is not None:
                on_step_start(idx, total_steps, name)
            ts = time.monotonic()
            res = subprocess.run(cmd, cwd=repo_root, env=run_env, capture_output=True, text=True, check=False)
            tail = ((res.stdout or "") + "\n" + (res.stderr or "")).strip().splitlines()[-3:]
            _record(
                {
                    "check": name,
                    "passed": res.returncode == 0,
                    "returncode": res.returncode,
                    "elapsed_s": round(time.monotonic() - ts, 2),
                    "detail": " | ".join(tail) if tail else f"exit={res.returncode}",
                }
            )

    return {
        "base_url": normalized_url,
        "mode": effective_mode,
        "browser": selected_browser,
        "passed": all(bool(s.get("passed")) for s in steps),
        "steps": steps,
    }


def _step_hint(check_name: str) -> str:
    if check_name == "portal_browser_e2e":
        return " (testing 4 personas across consoles — may take 20-60s)"
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run strict-TLS cross-platform remote certification against an EduOSS host.")
    parser.add_argument("--base-url", required=True, help="Target HTTPS Portal origin (e.g., https://demo.university.edu)")
    parser.add_argument("--mode", choices=("auto", "demo", "standup"), default="auto", help="Certification posture (default: auto)")
    parser.add_argument("--browser", default="", help="Playwright browser channel (msedge, chrome, webkit, firefox, chromium)")
    parser.add_argument("--ca-cert", default="", help="Optional path to exported eduoss-caddy-root-ca.crt for strict TLS")
    parser.add_argument("--include-mlflow", action="store_true", help="Include MLflow checks in browser E2E")
    parser.add_argument("--include-ide", action="store_true", help="Include VSCodium IDE checks in browser E2E")
    parser.add_argument("--include-ide-notebook", action="store_true", help="Execute VSCodium notebook in browser E2E")
    parser.add_argument("--skip-browser", action="store_true", help="Skip Playwright browser E2E (run HTTP/Red-Team gates only)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output")
    args = parser.parse_args(argv)

    def _on_start(idx: int, total: int, name: str) -> None:
        print(f"  [{idx}/{total}] Running {name}{_step_hint(name)}...", flush=True)

    def _on_done(step: RemoteStepResult) -> None:
        tag = "PASS" if step.get("passed") else "FAIL"
        elapsed = step.get("elapsed_s")
        timing = f" ({elapsed:.1f}s)" if isinstance(elapsed, (int, float)) else ""
        print(f"[{tag}] {step.get('check')}{timing}: {step.get('detail')}", flush=True)

    if not args.json:
        target = validate_remote_base_url(args.base_url)
        eff_mode = resolve_remote_mode(args.mode)
        sel_browser = (args.browser or "").strip() or default_browser_for_platform()
        print(f"==> Remote verification against {target} (mode={eff_mode}, browser={sel_browser})", flush=True)

    summary = run_remote_verification(
        base_url=args.base_url,
        mode=args.mode,
        browser=args.browser or None,
        ca_cert=args.ca_cert.strip() or None,
        include_mlflow=bool(args.include_mlflow),
        include_ide=bool(args.include_ide),
        include_ide_notebook=bool(args.include_ide_notebook),
        skip_browser=bool(args.skip_browser),
        on_step_start=None if args.json else _on_start,
        on_step_done=None if args.json else _on_done,
    )
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"Remote Verification ({summary['base_url']}): {'PASSED' if summary['passed'] else 'FAILED'}", flush=True)
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
