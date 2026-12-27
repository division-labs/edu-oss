#!/usr/bin/env python3
"""Diamond Service-Delivery Contract Suite (`make verify SUITE=diamond`).

Validates remote or local EduOSS stacks across ingress/OIDC/WebSockets,
Superset 6-tab native filter & Dean RBAC posture, live cross-service seams,
Email-to-Ticket + 3-tier standup transition (`ALERT_MODE=shadow`), backup/restore
readiness, and container memory budget compliance.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import requests
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.provision_schema import EduossProvisionConfig
from scripts.runtime_env import (
    detect_active_compose_project,
    load_merged_env,
    resolve_local_ca_verify,
    resolve_portal_base_url,
    run_in_app_network,
)
from scripts.verification_ledger import (
    DEFAULT_VERIFICATION_LEDGER,
    AttestationStatus,
    AttestationTier,
    record_attestation,
)

ValidationMode = Literal["auto", "demo", "standup"]

MEM_SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?i?B)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class DiamondCheckResult:
    """Result of a single diamond service-delivery contract check."""

    check_id: str
    status: AttestationStatus
    tier: AttestationTier
    detail: str
    elapsed_s: float
    mode: str

    @property
    def passed(self) -> bool:
        """Return True when the contract outcome is PASS, PROVISIONAL, or explicitly WAIVED."""
        return self.status in {"PASS", "PROVISIONAL", "WAIVED"}


def _load_merged_env() -> dict[str, str]:
    return load_merged_env(REPO_ROOT, filenames=(".env", ".env.demo"))


def resolve_validation_mode(requested: ValidationMode, env_map: dict[str, str]) -> Literal["demo", "standup"]:
    """Resolve effective demo vs. standup validation strictness.

    Args:
        requested: Explicit CLI mode (``"demo"`` or ``"standup"``) or ``"auto"``.
        env_map: Merged environment variables from ``.env`` and ``.env.demo``.

    Returns:
        Effective validation mode (``"demo"`` or ``"standup"``).
    """
    # Honor explicit caller overrides before inspecting environment defaults.
    if requested in ("demo", "standup"):
        return requested
    sec_profile = (env_map.get("EDUOSS_SECURITY_PROFILE") or "").strip().lower()
    eduoss_env = (env_map.get("EDUOSS_ENV") or "").strip().lower()
    # Escalate to standup strictness whenever production or standup posture is declared.
    if sec_profile == "standup" or eduoss_env == "production":
        return "standup"
    return "demo"


def parse_docker_mem_to_gib(raw_mem: str) -> float:
    """Parse Docker stats MemUsage left-hand token (e.g. '412.5MiB', '1.8GiB') into GiB.

    Args:
        raw_mem: Raw ``MemUsage`` field from ``docker stats`` (e.g. ``"412.5MiB / 16GiB"``).

    Returns:
        Current memory usage converted to binary gibibytes (``0.0`` if unparseable).
    """
    # Extract the usage value before the slash delimiter and validate unit syntax.
    token = raw_mem.split("/", 1)[0].strip()
    m = MEM_SIZE_RE.match(token)
    if not m:
        return 0.0
    # Convert both SI decimal and IEC binary Docker unit suffixes into bytes.
    val = float(m.group(1))
    unit = m.group(2).lower()
    # Map lowercase SI and IEC suffixes to byte multipliers for uniform GiB conversion.
    scale_bytes = {
        "b": 1.0,
        "kb": 1e3,
        # Support binary KiB/MiB alongside decimal kB/MB reported by Docker engines.
        "kib": 1024.0,
        "mb": 1e6,
        "mib": 1024.0**2,
        "gb": 1e9,
        # Include GiB and TiB tiers for large multi-container memory budgets.
        "gib": 1024.0**3,
        "tb": 1e12,
        "tib": 1024.0**4,
    }.get(unit, 0.0)
    # Normalize byte total to GiB for comparison against max_memory_gib.
    return (val * scale_bytes) / (1024.0**3)


def check_tcp_port_closed(host: str, port: int, timeout_s: float = 1.5) -> bool:
    """Return True when TCP host:port refuses or times out (not publicly exposed).

    Args:
        host: Target hostname or IP address to probe.
        port: TCP port expected to be firewalled from external access.
        timeout_s: Socket connect timeout in seconds.

    Returns:
        ``True`` if connection is refused or times out; ``False`` if reachable.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return False
    except OSError:
        return True


def build_diamond_plan(
    *,
    base_url: str,
    mode: Literal["demo", "standup"],
    max_memory_gib: float = 12.0,
    ollama_port: int = 11434,
) -> dict[str, object]:
    """Build deterministic diamond validation contract matrix without running live probes.

    Args:
        base_url: Target Center Node portal base URL.
        mode: Effective validation strictness (``"demo"`` or ``"standup"``).
        max_memory_gib: Maximum allowed aggregate container RSS in GiB.
        ollama_port: Ollama TCP port verified closed on remote hosts.

    Returns:
        JSON-serializable plan dictionary listing target metadata and ordered check IDs.
    """
    # Normalize base URL and distinguish loopback dev targets from remote deployments.
    clean_base = base_url.rstrip("/")
    parsed = urlparse(clean_base)
    host = parsed.hostname or "localhost"
    is_remote = host not in {"localhost", "127.0.0.1", "::1"}
    # Emit deterministic contract metadata for dry-run inspection and CI diffs.
    return {
        "base_url": clean_base,
        "mode": mode,
        "remote_target": is_remote,
        # Only enforce external Ollama port blocking when targeting non-loopback hosts.
        "max_memory_gib": max_memory_gib,
        "ollama_external_block_check": is_remote,
        "ollama_port": ollama_port,
        "checks": [
            # Preserve canonical execution order across ingress, BI, seams, email, and DR.
            "ingress_oidc_and_remote_ws",
            "superset_tabs_filters_and_dean_rls",
            "live_seams_contract",
            "email_to_ticket_and_transition",
            # Verify backup readiness and container RSS budget last.
            "backup_restore_and_memory_budget",
        ],
    }


def _check_ingress_oidc_and_remote_ws(
    base_url: str,
    mode: Literal["demo", "standup"],
    env_map: dict[str, str],
    _project: str | None,
    _max_memory_gib: float,
    ollama_port: int,
) -> tuple[AttestationStatus, AttestationTier, str]:
    """Verify Caddy health, WebSocket upgrade routes, OIDC discovery/JWKS, and Ollama isolation.

    Args:
        base_url: Target Center Node base URL.
        mode: Effective validation strictness (``"demo"`` or ``"standup"``).
        env_map: Merged environment variables containing CA and OIDC settings.
        _project: Unused active Compose project name.
        _max_memory_gib: Unused memory budget parameter.
        ollama_port: Ollama port checked for external firewall blocking on remote targets.

    Returns:
        Tuple of ``(status, tier, detail)`` attestation fields.
    """
    # Resolve local CA trust and determine whether this run qualifies as tier-3 cutover.
    verify = resolve_local_ca_verify(REPO_ROOT, env_map)
    clean_base = base_url.rstrip("/")
    parsed = urlparse(clean_base)
    host = parsed.hostname or "localhost"
    # Promote remote hosts or standup mode to tier-3 operator cutover attestations.
    is_remote = host not in {"localhost", "127.0.0.1", "::1"}
    tier: AttestationTier = "tier3_operator_cutover" if (is_remote or mode == "standup") else "tier2_live_local"
    # Suppress urllib3 self-signed TLS warnings only when CA verification is explicitly disabled.
    with warnings.catch_warnings():
        if verify is False:
            warnings.simplefilter("ignore")
        # Confirm Caddy edge proxy responds 200 on its dedicated health endpoint.
        r = requests.get(f"{clean_base}/caddy-healthz", timeout=5, verify=verify, allow_redirects=False)
        if r.status_code != 200:
            return "FAIL", tier, f"Caddy healthz returned HTTP {r.status_code} at {clean_base}/caddy-healthz"

        # Probe WebSocket-capable routes to verify Caddy accepts upgrade headers cleanly.
        ws_routes = ("/ide/", "/helpdesk", "/dagster/")
        route_statuses: dict[str, int] = {}
        for route in ws_routes:
            rr = requests.get(
                # Send standard HTTP Upgrade headers without following SSO redirects.
                f"{clean_base}{route}",
                headers={"Connection": "Upgrade", "Upgrade": "websocket"},
                # Bound each upgrade probe to 5s and stop before SSO redirects.
                timeout=5,
                verify=verify,
                allow_redirects=False,
            )
            # Accept auth redirects and 426 upgrade responses while rejecting 5xx/404 errors.
            route_statuses[route] = rr.status_code
            if rr.status_code not in (200, 301, 302, 307, 401, 403, 426):
                return "FAIL", tier, f"Unexpected status on WebSocket route {route}: HTTP {rr.status_code}"

        # Fetch OIDC discovery metadata and ensure a valid JWKS URI is published.
        issuer = (env_map.get("OIDC_ISSUER_URL") or f"{clean_base}/dex").rstrip("/")
        disc_r = requests.get(f"{issuer}/.well-known/openid-configuration", timeout=5, verify=verify)
        if not disc_r.ok:
            return "FAIL", tier, f"OIDC discovery unreachable at {issuer}/.well-known/openid-configuration (HTTP {disc_r.status_code})"
        # Reject missing JWKS endpoints or demo Dex issuers when running in standup mode.
        jwks_uri = str((disc_r.json() or {}).get("jwks_uri") or "").strip()
        if not jwks_uri:
            return "FAIL", tier, "OIDC discovery document missing jwks_uri"
        # Standup requires a campus IdP rather than the local Dex demo container.
        if mode == "standup" and "/dex" in issuer:
            return "FAIL", tier, f"Standup mode must not use demo Dex issuer ({issuer})"

    # Enforce that Ollama is never publicly exposed on non-loopback campus hosts.
    ollama_note = "loopback target (host-local Ollama allowed)"
    if is_remote:
        # Fail closed if the remote host exposes the unauthenticated Ollama API port.
        if not check_tcp_port_closed(host, ollama_port):
            return "FAIL", tier, f"External Ollama port {host}:{ollama_port} is publicly reachable; lock down firewall rules"
        ollama_note = f"external {host}:{ollama_port} blocked"

    return "PASS", tier, f"Caddy 200, OIDC discovery/JWKS valid, WS routes={route_statuses}, {ollama_note}"


def _is_remote_target(base_url: str) -> bool:
    """Return True when `base_url` targets a non-loopback remote Center Node."""
    host = (urlparse(base_url.rstrip("/")).hostname or "localhost").strip().lower()
    return host not in {"localhost", "127.0.0.1", "::1"}


def _check_superset_tabs_filters_and_dean_rls(
    base_url: str,
    _mode: Literal["demo", "standup"],
    env_map: dict[str, str],
    project: str | None,
    _max_memory_gib: float,
    _ollama_port: int,
) -> tuple[AttestationStatus, AttestationTier, str]:
    """Verify Superset 6-tab dashboard, native filter scopes, and Dean CSV export restriction.

    Args:
        _base_url: Unused portal base URL.
        _mode: Unused validation mode.
        env_map: Merged environment variables containing Superset admin credentials.
        project: Active Docker Compose project name used to execute in-network probes.
        _max_memory_gib: Unused memory budget parameter.
        _ollama_port: Unused Ollama port parameter.

    Returns:
        Tuple of ``(status, tier, detail)`` attestation fields.
    """
    # Require an active local Docker Compose project to query the internal Superset API.
    if not project:
        if _is_remote_target(base_url):
            # Remote clients cannot reach the Center Node Docker daemon; mark PROVISIONAL.
            return (
                "PROVISIONAL",
                "tier3_operator_cutover",
                "Remote client has no local Compose stack; run `make verify SUITE=diamond` on the Center Node for internal Superset probes",
            )
        # Fail closed when running locally on loopback with Docker stopped.
        return "FAIL", "tier2_live_local", "No active Docker Compose stack detected for live Superset verification"
    # Build an in-network probe script checking tabs, native filter scoping, and Dean RBAC.
    probe = r"""
import json, os, requests, time
s = requests.Session()
pw = os.environ.get("SUPERSET_ADMIN_PASSWORD") or os.environ.get("SUPERSET_PASSWORD") or "admin"
login = s.post("http://superset:8088/api/v1/security/login", json={"username": "admin", "password": pw, "provider": "db"}, timeout=10)
if not login.ok:
    print(json.dumps({"ok": False, "error": f"login HTTP {login.status_code}"}))
    raise SystemExit(1)
s.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})

dash = s.get("http://superset:8088/api/v1/dashboard/eduoss-executive-command-center", timeout=10).json()["result"]
pos = json.loads(dash["position_json"])
tabs = [k for k in pos if k.startswith("TAB-")]
jm = json.loads(dash["json_metadata"])
nfs = jm.get("native_filter_configuration", [])
charts = {c["id"]: c for c in s.get("http://superset:8088/api/v1/dashboard/eduoss-executive-command-center/charts", timeout=10).json()["result"]}

# Cache each unique chart definition once to avoid redundant GETs
qc_cache = {}
for cid in sorted({c for nf in nfs for c in nf.get("chartsInScope", [])}):
    r_ch = s.get(f"http://superset:8088/api/v1/chart/{cid}", timeout=10)
    if r_ch.ok and "result" in r_ch.json():
        qc_cache[cid] = json.loads(r_ch.json()["result"]["query_context"])
    time.sleep(0.03)

sample_vals = {
    "term_code": "20253",
    "student_campus_code": "CAMP_01",
    "cohort_term_code": "20243",
    "entry_college_code": "ENG",
    "class_campus_code": "CAMP_01",
    "college_code": "ENG",
    "subject_code": "MATH",
    "academic_year": 2025,
    "reporting_term_code": "20253",
    "event_category": "ACADEMIC",
}
rejected_pairs = []
checked = 0
for nf in nfs:
    col = nf["targets"][0]["column"]["name"]
    val = sample_vals.get(col, "20253")
    for cid in nf.get("chartsInScope", []):
        checked += 1
        base_qc = qc_cache.get(cid)
        if not base_qc:
            rejected_pairs.append({"filter": nf["id"], "chart": cid, "err": "missing chart query_context"})
            continue
        qc = json.loads(json.dumps(base_qc))
        qc["form_data"] = charts[cid]["form_data"]
        for q in qc.get("queries", []):
            q["filters"] = list(q.get("filters") or []) + [{"col": col, "op": "IN", "val": [val]}]
        res = s.post("http://superset:8088/api/v1/chart/data", json=qc, timeout=15)
        if res.status_code != 200:
            rejected_pairs.append({"filter": nf["id"], "chart": cid, "err": f"HTTP {res.status_code}"})
            continue
        r0 = res.json()["result"][0]
        app = {f["column"] for f in (r0.get("applied_filters") or [])}
        rej = r0.get("rejected_filters") or []
        if rej or col not in app:
            rejected_pairs.append({"filter": nf["id"], "chart": cid, "col": col, "rejected": rej})

roles = s.get("http://superset:8088/api/v1/security/roles/?q=(page_size:100)", timeout=10).json().get("result", [])
dean_role = next((r for r in roles if r.get("name") == "EduOSS_Dean_ENG"), None)
dean_csv_blocked = False
if dean_role:
    perms = s.get(f"http://superset:8088/api/v1/security/roles/{dean_role['id']}/permissions/", timeout=10).json().get("result", [])
    perm_names = {p.get("permission_name") for p in perms}
    dean_csv_blocked = not bool(perm_names & {"can_csv", "can_export_csv"})

ok = len(tabs) >= 6 and len(nfs) >= 10 and not rejected_pairs and dean_csv_blocked
print(json.dumps({"ok": ok, "tabs": len(tabs), "filters": len(nfs), "checked_pairs": checked, "rejected": rejected_pairs, "dean_csv_blocked": dean_csv_blocked}))
"""
    # Execute the probe inside the app Docker network with Superset admin credentials.
    res = run_in_app_network(
        project,
        ["python", "-c", probe],
        # Prefer explicit SUPERSET_ADMIN_PASSWORD while falling back to demo credentials.
        env_vars={"SUPERSET_ADMIN_PASSWORD": env_map.get("SUPERSET_ADMIN_PASSWORD", env_map.get("SUPERSET_PASSWORD", "admin"))},
        timeout=90,
    )
    # Fail cleanly if the container execution errored or produced no JSON summary.
    if res.returncode != 0 or not res.stdout.strip():
        return "FAIL", "tier2_live_local", f"Superset diamond probe failed: {(res.stderr or res.stdout).strip()[:240]}"
    # Parse the final JSON status line emitted by the in-network Superset probe.
    payload = json.loads(res.stdout.strip().splitlines()[-1])
    if not payload.get("ok"):
        return "FAIL", "tier2_live_local", f"Superset contract violation: {payload}"
    # Emit concise pass attestation summarizing validated tabs, filters, and RBAC.
    return (
        "PASS",
        "tier2_live_local",
        f"{payload['tabs']} tabs, {payload['filters']} native filters ({payload['checked_pairs']} pairs, 0 rejected), dean_csv_blocked=True",
    )


def _check_live_seams_contract(
    base_url: str,
    _mode: Literal["demo", "standup"],
    _env_map: dict[str, str],
    project: str | None,
    _max_memory_gib: float,
    _ollama_port: int,
) -> tuple[AttestationStatus, AttestationTier, str]:
    """Execute the full cross-service live seams registry against the active Compose stack.

    Args:
        _base_url: Unused portal base URL.
        _mode: Unused validation mode.
        _env_map: Unused merged environment map.
        project: Active Docker Compose project name.
        _max_memory_gib: Unused memory budget parameter.
        _ollama_port: Unused Ollama port parameter.

    Returns:
        Tuple of ``(status, tier, detail)`` attestation fields.
    """
    # Abort early if no active Docker Compose project is available for seam probes.
    if not project:
        if _is_remote_target(base_url):
            # Remote clients cannot execute host-local Docker seams; mark PROVISIONAL.
            return (
                "PROVISIONAL",
                "tier3_operator_cutover",
                "Remote client has no local Compose stack; run `make verify` on the Center Node for host-internal live seams",
            )
        # Fail closed when running locally on loopback with Docker stopped.
        return "FAIL", "tier2_live_local", "No active Docker Compose stack detected for live seams contract"
    from scripts import verify_live_seams

    # Load live seam environment and run every registered cross-service contract probe.
    env = verify_live_seams._load_env()
    failed: list[str] = []
    passed = 0
    for seam_name, fn in verify_live_seams.SEAM_REGISTRY:
        # Collect per-seam failures so all regressions surface in a single summary.
        ok, detail = fn(project, env)
        if ok:
            passed += 1
        else:
            failed.append(f"{seam_name}: {detail[:120]}")
    # Report pass only when every registered seam passes without error.
    if failed:
        return "FAIL", "tier2_live_local", f"{passed}/{len(verify_live_seams.SEAM_REGISTRY)} seams passed; failed: {'; '.join(failed)}"
    return "PASS", "tier2_live_local", f"All {passed}/{len(verify_live_seams.SEAM_REGISTRY)} live cross-service seams passed"


def _check_email_to_ticket_and_transition(
    _base_url: str,
    mode: Literal["demo", "standup"],
    env_map: dict[str, str],
    project: str | None,
    _max_memory_gib: float,
    _ollama_port: int,
) -> tuple[AttestationStatus, AttestationTier, str]:
    """Validate standup email guardrails, transition dry-run, and optional Mailpit roundtrip.

    Args:
        _base_url: Unused portal base URL.
        mode: Effective validation strictness (``"demo"`` or ``"standup"``).
        env_map: Merged environment variables containing SMTP and alert settings.
        project: Active Docker Compose project name (if running locally).
        _max_memory_gib: Unused memory budget parameter.
        _ollama_port: Unused Ollama port parameter.

    Returns:
        Tuple of ``(status, tier, detail)`` attestation fields.
    """
    # 1. Verify standup schema strictly rejects mailpit_demo
    sample_standup = {
        "schema_version": "1.0",
        "mode": "production",
        "security_profile": "standup",
        # Construct an otherwise valid production config using forbidden mailpit_demo.
        "domain": "data.university.edu",
        "identity": {"issuer_url": "https://idp.university.edu", "allowed_domains": ["university.edu"], "require_mfa": True},
        "email": {"mode": "mailpit_demo", "intake_address": "ir-helpdesk@university.edu"},
    }
    try:
        # Expect Pydantic ValidationError to confirm standup blocks demo mail sinks.
        EduossProvisionConfig.model_validate(sample_standup)
        return "FAIL", "tier2_live_local", "Provision schema unexpectedly accepted mailpit_demo under standup profile"
    except ValidationError:
        pass

    # 2. Verify transition_standup dry-run contract with campus example
    campus_cfg = REPO_ROOT / "deploy" / "provision.campus.example.json"
    if campus_cfg.is_file():
        # Execute promotion dry-run to guarantee standup transition script stays healthy.
        tr = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "transition_standup.py"), "promote", "--config", str(campus_cfg), "--dry-run"],
            cwd=REPO_ROOT,
            capture_output=True,
            # Bound subprocess runtime so CI never stalls on interactive prompts.
            text=True,
            timeout=30,
            check=False,
        )
        # Fail contract validation if the standup dry-run exits non-zero.
        if tr.returncode != 0:
            return "FAIL", "tier2_live_local", f"transition_standup --dry-run failed: {(tr.stderr or tr.stdout).strip()[:200]}"

    # 3. In demo mode, probe live Mailpit if optional mail-demo profile is running; otherwise record honest PROVISIONAL
    if mode == "demo" and project:
        # Inspect Docker daemon for the optional mail-demo Mailpit container.
        mp_running = subprocess.run(
            ["docker", "ps", "--filter", f"name={project}-mailpit-1", "--format", "{{.Names}}"],
            capture_output=True,
            # Capture container names as text within a short 10-second timeout.
            text=True,
            timeout=10,
            # Avoid raising on docker CLI exit so we can emit a structured attestation.
            check=False,
        ).stdout.strip()
        # Distinguish absent optional mail-demo service from an actual SMTP failure.
        if not mp_running:
            return (
                "PROVISIONAL",
                # Record PROVISIONAL rather than false PASS when optional mail-demo is off.
                "tier3_operator_cutover",
                "standup rejects mailpit_demo & transition_standup --dry-run passed; mailpit (--profile mail-demo) not active for live SMTP roundtrip",
            )
        # Send a synthetic email to Mailpit SMTP and confirm receipt via its HTTP API.
        smtp_probe = r"""
import json, smtplib, time, requests
from email.message import EmailMessage
subject = f"EduOSS Diamond Probe {int(time.time())}"
msg = EmailMessage()
msg["From"] = "diamond-probe@eduoss.local"
msg["To"] = "ir-helpdesk@eduoss.local"
msg["Subject"] = subject
msg.set_content("Automated Diamond Email-to-Ticket synthetic probe.")
with smtplib.SMTP("mailpit", 1025, timeout=5) as smtp:
    smtp.send_message(msg)
r = requests.get("http://mailpit:8025/mail/api/v1/messages", timeout=5)
r.raise_for_status()
msgs = r.json().get("messages") or []
found = any(m.get("Subject") == subject for m in msgs)
print(json.dumps({"found": found, "total": len(msgs)}))
"""
        # Run SMTP roundtrip inside the app network where mailpit DNS resolves.
        res = run_in_app_network(project, ["python", "-c", smtp_probe], timeout=25)
        if res.returncode != 0 or not res.stdout.strip():
            return "FAIL", "tier2_live_local", f"Mailpit synthetic SMTP probe failed: {(res.stderr or res.stdout).strip()[:200]}"
        data = json.loads(res.stdout.strip().splitlines()[-1])
        # Verify the exact synthetic probe subject landed in Mailpit's inbox.
        if not data.get("found"):
            return "FAIL", "tier2_live_local", "Synthetic test email was not observed in Mailpit inbox"
        return "PASS", "tier2_live_local", f"Mailpit SMTP roundtrip verified ({data['total']} msgs), standup rejects mailpit_demo, transition dry-run passed"

    # In standup mode, require a real non-Mailpit SMTP relay configuration.
    alert_mode = (env_map.get("ALERT_MODE") or "live").strip().lower()
    smtp_host = (env_map.get("SMTP_HOST") or env_map.get("EMAIL_SMTP_HOST") or "").strip()
    # Reject empty or demo Mailpit relays when operating under standup posture.
    if mode == "standup" and (not smtp_host or smtp_host == "mailpit"):
        return "FAIL", "tier3_operator_cutover", f"Standup mode requires non-mailpit SMTP relay (found '{smtp_host}')"
    return "PASS", "tier3_operator_cutover", f"Standup email/transition guard verified (smtp_host={smtp_host or 'n/a'}, alert_mode={alert_mode})"


def _check_backup_restore_and_memory_budget(
    base_url: str,
    _mode: Literal["demo", "standup"],
    env_map: dict[str, str],
    project: str | None,
    max_memory_gib: float,
    _ollama_port: int,
) -> tuple[AttestationStatus, AttestationTier, str]:
    """Verify backup readiness, restore-drill dry-run, and aggregate container RSS budget.

    Args:
        base_url: Target portal base URL used to detect remote clients.
        _mode: Unused validation mode.
        env_map: Merged environment variables for backup readiness inspection.
        project: Active Docker Compose project name.
        max_memory_gib: Maximum permissible aggregate container memory in GiB.
        _ollama_port: Unused Ollama port parameter.

    Returns:
        Tuple of ``(status, tier, detail)`` attestation fields.
    """
    # Remote client laptops without a local Compose stack report PROVISIONAL for host checks.
    if not project and _is_remote_target(base_url):
        # Defer backup and container memory checks to the Center Node host.
        return (
            "PROVISIONAL",
            "tier3_operator_cutover",
            "Remote client has no local Compose stack; run `make verify SUITE=diamond` on the Center Node for backup & memory budget checks",
        )

    # Validate backup prerequisites using doctor's canonical backup readiness check.
    from scripts.doctor import check_backup_readiness

    b_checks = check_backup_readiness(env_map)
    if any(c.status == "FAIL" for c in b_checks):
        return "FAIL", "tier2_live_local", f"Backup readiness failed: {b_checks[0].detail}"

    # Execute restore_drill.sh in dry-run mode and confirm JSON report emission.
    with tempfile.TemporaryDirectory() as td:
        rep = Path(td) / "restore_drill.json"
        dr = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "restore_drill.sh"), "--dry-run", "--report", str(rep)],
            # Capture output and enforce a 30-second bound on the dry-run script.
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            # Require both zero exit status and a written JSON drill report.
            check=False,
        )
        if dr.returncode != 0 or not rep.is_file():
            return "FAIL", "tier2_live_local", f"restore_drill.sh --dry-run failed: {(dr.stderr or dr.stdout).strip()[:200]}"

    # Require a live Docker Compose project to measure actual container RSS usage.
    if not project:
        return "FAIL", "tier2_live_local", "No active Docker Compose stack detected for container memory compliance check"

    # Enumerate running containers belonging exclusively to the active Compose project.
    ps = subprocess.run(
        ["docker", "ps", "--filter", f"label=com.docker.compose.project={project}", "--format", "{{.Names}}"],
        capture_output=True,
        # Capture newline-delimited container names within a 15-second budget.
        text=True,
        timeout=15,
        # Handle CLI errors gracefully via parsed output checks below.
        check=False,
    )
    names = [line.strip() for line in ps.stdout.splitlines() if line.strip()]
    if not names:
        return "FAIL", "tier2_live_local", f"No running containers found for project {project}"
    # Snapshot instantaneous memory usage across all project containers without streaming.
    stats = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}", *names],
        capture_output=True,
        # Limit docker stats collection to 30 seconds across the full container set.
        text=True,
        timeout=30,
        # Inspect returncode explicitly before aggregating memory metrics.
        check=False,
    )
    if stats.returncode != 0:
        return "FAIL", "tier2_live_local", f"docker stats failed: {stats.stderr.strip()[:200]}"
    # Sum each container's binary GiB memory consumption against max_memory_gib.
    total_gib = 0.0
    for line in stats.stdout.splitlines():
        # Split tab-delimited container name and MemUsage columns before conversion.
        parts = line.split("\t")
        if len(parts) >= 2:
            total_gib += parse_docker_mem_to_gib(parts[1])
    # Fail when aggregate memory exceeds the hardware envelope budget.
    if total_gib > max_memory_gib:
        return "FAIL", "tier2_live_local", f"Active stack RSS {total_gib:.2f} GiB exceeds {max_memory_gib:.2f} GiB budget ({len(names)} containers)"
    return (
        "PASS",
        # Include backup status, container count, and measured RSS in attestation detail.
        "tier2_live_local",
        f"Backup ({b_checks[0].status}), restore-drill dry-run passed, {len(names)} containers using {total_gib:.2f} GiB <= {max_memory_gib:.2f} GiB",
    )


DiamondCheckFn = Callable[
    [str, Literal["demo", "standup"], dict[str, str], str | None, float, int],
    tuple[AttestationStatus, AttestationTier, str],
]

DIAMOND_CHECKS: tuple[tuple[str, DiamondCheckFn], ...] = (
    ("ingress_oidc_and_remote_ws", _check_ingress_oidc_and_remote_ws),
    ("superset_tabs_filters_and_dean_rls", _check_superset_tabs_filters_and_dean_rls),
    ("live_seams_contract", _check_live_seams_contract),
    ("email_to_ticket_and_transition", _check_email_to_ticket_and_transition),
    ("backup_restore_and_memory_budget", _check_backup_restore_and_memory_budget),
)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the EduOSS Diamond Service-Delivery Contract Suite.

    Args:
        argv: Optional command-line argument list; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit code (``0`` when all selected checks pass, ``1`` on failure).
    """
    # Configure CLI flags for target URL, strictness mode, budgets, and ledger logging.
    parser = argparse.ArgumentParser(description="Run the EduOSS Diamond Service-Delivery Contract Suite.")
    parser.add_argument("--base-url", default="", help="Target Center Node base URL (default from .env)")
    parser.add_argument("--mode", choices=("auto", "demo", "standup"), default="auto", help="Validation strictness")
    parser.add_argument("--max-memory-gib", type=float, default=12.0, help="Container RSS budget in GiB (default: 12.0)")
    # Allow filtering checks, dry-run planning, and custom verification ledger paths.
    parser.add_argument("--ollama-port", type=int, default=11434, help="Ollama port to verify blocked on remote hosts")
    parser.add_argument("--only", action="append", default=[], help="Run only named check_id(s)")
    parser.add_argument("--dry-run", action="store_true", help="Print planned diamond validation matrix without live calls")
    parser.add_argument("--no-ledger", action="store_true", help="Skip appending attestations to verification_ledger.jsonl")
    # Support overriding ledger output path and switching output to structured JSON.
    parser.add_argument("--ledger-path", default=str(DEFAULT_VERIFICATION_LEDGER), help="Override verification ledger path")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(argv)

    # Resolve merged runtime environment, target base URL, and effective strictness mode.
    env_map = _load_merged_env()
    base_url = (args.base_url or resolve_portal_base_url(env_map)).rstrip("/")
    eff_mode = resolve_validation_mode(args.mode, env_map)

    # Emit deterministic contract plan and exit early when invoked with --dry-run.
    if args.dry_run:
        plan = build_diamond_plan(
            base_url=base_url,
            mode=eff_mode,
            # Pass memory budget and Ollama port into the dry-run contract matrix.
            max_memory_gib=args.max_memory_gib,
            ollama_port=args.ollama_port,
        )
        print(json.dumps(plan, indent=2))
        return 0

    # Discover active Compose stack and filter checks by optional --only selectors.
    project = detect_active_compose_project()
    only_set = set(args.only)
    selected = [(cid, fn) for cid, fn in DIAMOND_CHECKS if not only_set or cid in only_set]
    results: list[DiamondCheckResult] = []
    # Execute each selected contract check while capturing timing and unexpected errors.
    ledger_p = Path(args.ledger_path)
    for cid, fn in selected:
        t0 = time.monotonic()
        try:
            st, tier, detail = fn(base_url, eff_mode, env_map, project, args.max_memory_gib, args.ollama_port)
        except Exception as exc:  # noqa: BLE001
            st, tier, detail = "FAIL", "tier2_live_local", f"{type(exc).__name__}: {exc}"
        # Record immutable result and optionally append an attestation to the ledger.
        elapsed = round(time.monotonic() - t0, 2)
        res = DiamondCheckResult(cid, st, tier, detail, elapsed, eff_mode)
        results.append(res)
        if not args.no_ledger:
            # Persist auditable pass/provisional/fail evidence to verification_ledger.jsonl.
            record_attestation(
                suite="validate-diamond",
                standard_id=f"DIAMOND.{cid}",
                tier=tier,
                # Include target URL, mode, and elapsed duration in attestation payload.
                status=st,
                mode=eff_mode,
                target=base_url,
                detail=detail,
                # Attach structured timing evidence and custom ledger path.
                evidence={"elapsed_s": elapsed},
                ledger_path=ledger_p,
            )

    # Render either machine-readable JSON or human-readable console summary output.
    passed_all = all(r.passed for r in results)
    if args.json:
        print(json.dumps({"base_url": base_url, "mode": eff_mode, "passed": passed_all, "results": [asdict(r) for r in results]}, indent=2))
    else:
        print(f"edu-oss validate-diamond (base_url={base_url}, mode={eff_mode}, project={project or 'remote'})")
        # Print each check status line followed by aggregate PASS/PROVISIONAL/FAIL counts.
        for r in results:
            print(f"  [{r.status}] {r.check_id} ({r.tier}, {r.elapsed_s:.2f}s): {r.detail}")
        n_pass = sum(1 for r in results if r.status == "PASS")
        n_prov = sum(1 for r in results if r.status == "PROVISIONAL")
        # Summarize totals and return non-zero exit code on any contract failure.
        n_fail = sum(1 for r in results if r.status == "FAIL")
        print(f"Summary: PASS={n_pass} PROVISIONAL={n_prov} FAIL={n_fail}")
    return 0 if passed_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
