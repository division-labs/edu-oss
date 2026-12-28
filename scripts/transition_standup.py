#!/usr/bin/env python3
"""Full-platform domain, DNS/TLS, email relay & demo -> pilot -> standup transition CLI (#149)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.backup_rollback import capture_upgrade_checkpoint
from scripts.init_campus import purge_synthetic_data, write_campus_env_settings
from scripts.provision_schema import (
    EduossProvisionConfig,
    load_provision_config,
    provision_to_env_overrides,
    write_campuses_seed,
)


def build_it_cutover_checklist(cfg: EduossProvisionConfig, env_overrides: dict[str, str]) -> dict[str, object]:
    """Emit Central IT DNS, TLS, OIDC Callback, and SPF/DKIM/DMARC cutover requirements.

    Args:
        cfg: Validated declarative provisioning config.
        env_overrides: Derived environment mapping from ``provision_to_env_overrides``.

    Returns:
        Structured IT cutover checklist dictionary.
    """
    # Compute subdomain vs path-based DNS records and mail domain suffix.
    sub_mode = cfg.network.routing_mode == "subdomain" and cfg.domain not in {"localhost", "127.0.0.1"}
    mail_domain = cfg.email.intake_address.split("@", 1)[1] if "@" in cfg.email.intake_address else cfg.domain
    # Require wildcard DNS entry when subdomain routing is active.
    dns_records = (
        [f"A/AAAA or CNAME for {cfg.domain} and *.{cfg.domain}"]
        if sub_mode
        else [f"A/AAAA or CNAME for {cfg.domain}"]
    )
    # Build exact OIDC redirect URIs across oauth2-proxy, OpenMetadata, Superset, and Frappe.
    oidc_callbacks = [
        env_overrides["OAUTH2_PROXY_REDIRECT_URL"],
        env_overrides["OM_OIDC_CALLBACK_URL"],
        # Compute Superset OIDC callback URL for subdomain vs path routing.
        f"{env_overrides['SUPERSET_PUBLIC_URL']}/oauth-authorized/eduoss_oidc"
        if sub_mode
        else f"{env_overrides['EDUOSS_BASE_URL']}/superset/oauth-authorized/eduoss_oidc",
        # Compute Frappe Helpdesk custom OAuth2 callback URL for subdomain vs path routing.
        f"{env_overrides['FRAPPE_PUBLIC_URL']}/api/method/frappe.integrations.oauth2_logins.custom/eduoss_oidc"
        if sub_mode
        else f"{env_overrides['EDUOSS_BASE_URL']}/api/method/frappe.integrations.oauth2_logins.custom/eduoss_oidc",
    ]
    # Assemble DNS, OIDC, email authentication (SPF/DKIM/DMARC), and preserved-asset manifest.
    return {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "domain": cfg.domain,
        # Record active URL routing strategy.
        "routing_mode": cfg.network.routing_mode,
        # Include ingress/TLS mode and enforced security profile metadata.
        "ingress_mode": cfg.ingress_mode,
        "security_profile": env_overrides["EDUOSS_SECURITY_PROFILE"],
        # List required DNS entries and OIDC redirect URIs.
        "dns_records_required": dns_records,
        "oidc_redirect_uris": oidc_callbacks,
        "oidc_allowed_domains": cfg.identity.allowed_email_domains,
        # Embed SMTP relay host, Mail-From alignment, and DNS authentication checks.
        "email_cutover": {
            "mode": cfg.email.mode,
            "intake_address": cfg.email.intake_address,
            # Expose outbound SMTP host, port, and Mail-From identity for relay firewalling.
            "smtp_host": env_overrides.get("SMTP_HOST", ""),
            "smtp_port": env_overrides.get("SMTP_PORT", ""),
            "mail_from": env_overrides.get("MAIL_FROM", ""),
            # Provide Central IT DNS verification checks for SPF, DKIM, and DMARC alignment.
            "spf_check": f"Authorize EduOSS/Campus relay IP in TXT v=spf1 record for {mail_domain}",
            "dkim_check": f"Sign outbound Superset/Dagster/Frappe mail with selector on {mail_domain}",
            "dmarc_check": f"Verify TXT _dmarc.{mail_domain} alignment (From == {env_overrides.get('MAIL_FROM', '')})",
        },
        "alert_mode": env_overrides["ALERT_MODE"],
        # Document institutional content preserved in place when synthetic SIS rows are purged.
        "preserved_on_cutover": [
            "Certified Superset dashboards & RLS definitions",
            # Preserve Zensical SOP documentation and OpenMetadata glossary/lineage across cutover.
            "Zensical Cookbook SOPs & Git Markdown pages",
            "OpenMetadata Business Glossary, Steward teams & column lineage",
        ],
    }


def export_caddy_root_ca(
    repo_root: Path = REPO_ROOT,
    project_name: str = "eduoss_demo",
    out_path: Path | None = None,
) -> dict[str, object]:
    """Export Caddy's active internal/demo Root CA cert with client trust commands.

    Args:
        repo_root: Repository root directory.
        project_name: Docker Compose project prefix for the Caddy container.
        out_path: Optional destination file path for the exported PEM certificate.

    Returns:
        Dictionary with ``exported`` boolean, ``ca_cert_path``, ``sha256_fingerprint``, and OS trust commands.
    """
    # Copy Caddy's active internal or local demo Root CA certificate out of the gateway container.
    dest = out_path or (repo_root / "data" / "exports" / "eduoss-caddy-root-ca.crt")
    dest.parent.mkdir(parents=True, exist_ok=True)
    ctr = f"{project_name}-caddy-1"
    # Check native remote/standup PKI path first, then fall back to local demo-tls CA mount.
    exported = False
    for container_cert in (
        "/data/caddy/pki/authorities/local/root.crt",
        # Local `demo-tls` overlay mounts persistent demo Root CA here.
        "/etc/caddy/demo-ca/root.crt",
    ):
        # Run `docker cp` without raising so missing paths fall through cleanly.
        res = subprocess.run(
            ["docker", "cp", f"{ctr}:{container_cert}", str(dest)],
            # Capture output cleanly without failing when Caddy is stopped.
            capture_output=True,
            text=True,
            check=False,
        )
        # Stop at the first container path that exports a valid certificate file.
        if res.returncode == 0 and dest.is_file():
            exported = True
            break
    # Initialize empty fingerprint when no CA certificate could be exported.
    sha256_fp = ""
    if exported:
        try:
            # Parse exported PEM certificate and hash DER bytes with SHA-256.
            cert = x509.load_pem_x509_certificate(dest.read_bytes())
            raw_hex = cert.fingerprint(hashes.SHA256()).hex().upper()
            # Format uppercase colon-separated pairs matching openssl/Keychain output.
            sha256_fp = ":".join(raw_hex[i : i + 2] for i in range(0, len(raw_hex), 2))
        except ValueError:
            sha256_fp = ""
    # Return export status, certificate path, SHA-256 fingerprint, and OS trust commands.
    return {
        "exported": exported,
        "ca_cert_path": str(dest),
        # Include SHA-256 fingerprint for out-of-band client trust verification.
        "sha256_fingerprint": sha256_fp,
        "trust_commands": {
            # Trust commands for macOS Keychain, Windows certutil, and Debian/Ubuntu ca-certificates.
            "macos": f"sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain {dest}",
            # Trust command for elevated Windows Command Prompt.
            "windows_admin_cmd": f"certutil -addstore -f ROOT {dest}",
            # Copy CA into system trust anchors and rebuild CA bundle on Debian/Ubuntu.
            "linux_debian_ubuntu": f"sudo cp {dest} /usr/local/share/ca-certificates/eduoss-root-ca.crt && sudo update-ca-certificates",
        },
    }


def transition_standup(
    *,
    config_path: Path,
    repo_root: Path = REPO_ROOT,
    env_path: Path | None = None,
    target_stage: str | None = None,
    domain_override: str | None = None,
    confirm_purge: bool = False,
    dry_run: bool = False,
    project_name: str = "eduoss_demo",
) -> dict[str, object]:
    """Promote EduOSS cleanly from demo -> pilot -> standup using ``eduoss.provision.json``.

    Args:
        config_path: Path to declarative ``eduoss.provision.json``.
        repo_root: Repository root directory.
        env_path: Optional ``.env`` target path.
        target_stage: Optional promotion stage override (``"pilot"`` or ``"standup"``).
        domain_override: Optional domain override for ``EDUOSS_DOMAIN``.
        confirm_purge: Force purging synthetic SIS/demo records when ``source_mode="campus"``.
        dry_run: Compute promotion checkpoint, purge plan, and checklist without mutating disk.
        project_name: Docker Compose project name for upgrade checkpointing.

    Returns:
        Promotion summary dictionary including checkpoint, purge status, and IT checklist.
    """
    # Load declarative manifest and apply optional stage/domain overrides before re-validating.
    cfg = load_provision_config(config_path)
    if domain_override or target_stage:
        update_data: dict[str, object] = {}
        # Override public domain when supplied via `--domain`.
        if domain_override:
            update_data["domain"] = domain_override.strip()
        # Map `--stage pilot|standup` onto corresponding mode and security profile.
        if target_stage == "pilot":
            update_data["mode"] = "sandbox"
            update_data["security_profile"] = "demo"
        elif target_stage == "standup":
            # Promote pilot/demo config to hardened standup production defaults.
            update_data["mode"] = "production"
            update_data["security_profile"] = "standup"
        # Re-validate full Pydantic model invariants after applying CLI overrides.
        cfg = EduossProvisionConfig.model_validate({**cfg.model_dump(by_alias=True), **update_data})

    # Derive target `.env` overrides and Central IT DNS/OIDC/email checklist.
    env_overrides = provision_to_env_overrides(cfg)
    checklist = build_it_cutover_checklist(cfg, env_overrides)
    resolved_env_path = env_path or (repo_root / ".env")

    # Capture a pre-promotion rollback checkpoint before modifying `.env` or data stores.
    ckpt = capture_upgrade_checkpoint(
        repo_root=repo_root,
        # Tag checkpoint with target environment label (`production` vs `sandbox`).
        project_name=project_name,
        target_tag=env_overrides.get("EDUOSS_ENV", "production"),
        # Honor dry-run flag so preview mode does not copy DuckDB snapshots.
        dry_run=dry_run,
    )

    # Purge synthetic SIS data and demo tickets when transitioning into campus mode/standup.
    purge_summary: dict[str, object] = {"skipped": True}
    should_purge = cfg.source_mode == "campus" and (
        confirm_purge or env_overrides["EDUOSS_SECURITY_PROFILE"] == "standup"
    )
    if should_purge:
        # Execute synthetic purge (or dry-run preview) across Postgres, MinIO, DuckDB, and Mailpit.
        purge_summary = purge_synthetic_data(
            repo_root=repo_root,
            env_map=env_overrides,
            dry_run=dry_run,
        )

    # Write campus seed CSV, `.env` updates, and Central IT cutover checklist when not dry-run.
    if not dry_run:
        # Sync `seed_campuses.csv` from declarative `campuses[]` when present.
        if cfg.campuses:
            write_campuses_seed(
                cfg.campuses,
                repo_root / "02-elt-and-orchestration" / "university_analytics" / "seeds",
            )
        # Merge derived campus & security overrides into `.env` idempotently.
        write_campus_env_settings(
            resolved_env_path,
            source_erp=env_overrides.get("SOURCE_ERP") or "banner",
            # Default ingestion target to postgres_ods and tier 1 when unspecified.
            ingestion_target=env_overrides.get("INGESTION_TARGET", "postgres_ods"),
            ingestion_tier=int(env_overrides.get("INGESTION_TIER", "1") or "1"),
            extra_updates=env_overrides,
        )
        # Persist IT cutover checklist artifact under `data/exports/`.
        checklist_file = repo_root / "data" / "exports" / "it_dns_email_cutover_checklist.json"
        checklist_file.parent.mkdir(parents=True, exist_ok=True)
        checklist_file.write_text(json.dumps(checklist, indent=2) + "\n", encoding="utf-8")

    # Return comprehensive transition report for CLI output or test assertions.
    return {
        "dry_run": dry_run,
        "domain": cfg.domain,
        "routing_mode": cfg.network.routing_mode,
        # Surface ingress, deployment mode, and enforced security profile.
        "ingress_mode": cfg.ingress_mode,
        "mode": cfg.mode,
        "security_profile": env_overrides["EDUOSS_SECURITY_PROFILE"],
        # Surface email/alert mode along with checkpoint, purge, and checklist artifacts.
        "email_mode": cfg.email.mode,
        "alert_mode": env_overrides["ALERT_MODE"],
        "checkpoint": ckpt,
        # Include synthetic purge summary, IT checklist, and updated `.env` key names.
        "purge_summary": purge_summary,
        "checklist": checklist,
        "env_keys_updated": sorted(env_overrides),
        "passed": True,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ``promote`` and ``export-ca`` standup transition subcommands.

    Args:
        argv: Optional CLI argument list for test invocation.

    Returns:
        Process exit status code (``0`` on success, ``1`` on validation/runtime error).
    """
    # Configure `promote` and `export-ca` subcommands.
    parser = argparse.ArgumentParser(description="Promote EduOSS domain, TLS, OIDC & email across demo -> pilot -> standup.")
    sub = parser.add_subparsers(dest="command", required=True)

    # Register `promote` subcommand flags for stage/domain overrides and purge control.
    p_tr = sub.add_parser("promote", help="Promote platform to pilot or standup from eduoss.provision.json")
    p_tr.add_argument("--config", type=Path, required=True, help="Path to eduoss.provision.json")
    p_tr.add_argument("--stage", choices=("pilot", "standup"), default=None)
    # Optional overrides for domain, synthetic data purge confirmation, dry-run, and Compose project.
    p_tr.add_argument("--domain", default=None, help="Override EDUOSS_DOMAIN")
    p_tr.add_argument("--confirm-purge", action="store_true", help="Purge synthetic SIS/Mailpit/demo tickets")
    p_tr.add_argument("--dry-run", action="store_true")
    p_tr.add_argument("--project", default="eduoss_demo")

    # Register `export-ca` subcommand for distributing Caddy's internal Root CA cert.
    p_ca = sub.add_parser("export-ca", help="Export Caddy local Root CA cert for Mac/Windows/Linux LAN testing")
    p_ca.add_argument("--project", default="eduoss_demo")
    p_ca.add_argument("--out", type=Path, default=None)

    # Execute requested subcommand and format errors cleanly as stderr JSON.
    args = parser.parse_args(argv)
    try:
        if args.command == "export-ca":
            res = export_caddy_root_ca(project_name=args.project, out_path=args.out)
        else:
            # Hydrate `.env` defaults into `os.environ` without clobbering explicit exports.
            file_env = {k: v for k, v in dotenv_values(REPO_ROOT / ".env").items() if k and v is not None}
            os.environ.update({k: v for k, v in file_env.items() if k not in os.environ})
            # Run standup promotion with CLI arguments and optional domain/stage overrides.
            res = transition_standup(
                config_path=args.config,
                target_stage=args.stage,
                domain_override=args.domain,
                # Forward synthetic purge confirmation, dry-run mode, and project name.
                confirm_purge=args.confirm_purge,
                dry_run=args.dry_run,
                project_name=args.project,
            )
    except (OSError, ValueError, RuntimeError) as exc:
        # Return exit code 1 with structured JSON error payload on failure.
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    # Print structured JSON outcome to stdout.
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
