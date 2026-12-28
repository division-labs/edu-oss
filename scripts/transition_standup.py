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
    """Emit Central IT DNS, TLS, OIDC Callback, and SPF/DKIM/DMARC cutover requirements."""
    sub_mode = cfg.network.routing_mode == "subdomain" and cfg.domain not in {"localhost", "127.0.0.1"}
    mail_domain = cfg.email.intake_address.split("@", 1)[1] if "@" in cfg.email.intake_address else cfg.domain
    dns_records = (
        [f"A/AAAA or CNAME for {cfg.domain} and *.{cfg.domain}"]
        if sub_mode
        else [f"A/AAAA or CNAME for {cfg.domain}"]
    )
    oidc_callbacks = [
        env_overrides["OAUTH2_PROXY_REDIRECT_URL"],
        env_overrides["OM_OIDC_CALLBACK_URL"],
        f"{env_overrides['SUPERSET_PUBLIC_URL']}/oauth-authorized/eduoss_oidc"
        if sub_mode
        else f"{env_overrides['EDUOSS_BASE_URL']}/superset/oauth-authorized/eduoss_oidc",
        f"{env_overrides['FRAPPE_PUBLIC_URL']}/api/method/frappe.integrations.oauth2_logins.custom/eduoss_oidc"
        if sub_mode
        else f"{env_overrides['EDUOSS_BASE_URL']}/api/method/frappe.integrations.oauth2_logins.custom/eduoss_oidc",
    ]
    return {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "domain": cfg.domain,
        "routing_mode": cfg.network.routing_mode,
        "ingress_mode": cfg.ingress_mode,
        "security_profile": env_overrides["EDUOSS_SECURITY_PROFILE"],
        "dns_records_required": dns_records,
        "oidc_redirect_uris": oidc_callbacks,
        "oidc_allowed_domains": cfg.identity.allowed_email_domains,
        "email_cutover": {
            "mode": cfg.email.mode,
            "intake_address": cfg.email.intake_address,
            "smtp_host": env_overrides.get("SMTP_HOST", ""),
            "smtp_port": env_overrides.get("SMTP_PORT", ""),
            "mail_from": env_overrides.get("MAIL_FROM", ""),
            "spf_check": f"Authorize EduOSS/Campus relay IP in TXT v=spf1 record for {mail_domain}",
            "dkim_check": f"Sign outbound Superset/Dagster/Frappe mail with selector on {mail_domain}",
            "dmarc_check": f"Verify TXT _dmarc.{mail_domain} alignment (From == {env_overrides.get('MAIL_FROM', '')})",
        },
        "alert_mode": env_overrides["ALERT_MODE"],
        "preserved_on_cutover": [
            "Certified Superset dashboards & RLS definitions",
            "Zensical Cookbook SOPs & Git Markdown pages",
            "OpenMetadata Business Glossary, Steward teams & column lineage",
        ],
    }


def export_caddy_root_ca(
    repo_root: Path = REPO_ROOT,
    project_name: str = "eduoss_demo",
    out_path: Path | None = None,
) -> dict[str, object]:
    """Export Caddy's active internal/demo Root CA cert with client trust commands."""
    dest = out_path or (repo_root / "data" / "exports" / "eduoss-caddy-root-ca.crt")
    dest.parent.mkdir(parents=True, exist_ok=True)
    ctr = f"{project_name}-caddy-1"
    exported = False
    for container_cert in (
        "/data/caddy/pki/authorities/local/root.crt",
        "/etc/caddy/demo-ca/root.crt",
    ):
        res = subprocess.run(
            ["docker", "cp", f"{ctr}:{container_cert}", str(dest)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and dest.is_file():
            exported = True
            break
    sha256_fp = ""
    if exported:
        try:
            cert = x509.load_pem_x509_certificate(dest.read_bytes())
            raw_hex = cert.fingerprint(hashes.SHA256()).hex().upper()
            sha256_fp = ":".join(raw_hex[i : i + 2] for i in range(0, len(raw_hex), 2))
        except ValueError:
            sha256_fp = ""
    return {
        "exported": exported,
        "ca_cert_path": str(dest),
        "sha256_fingerprint": sha256_fp,
        "trust_commands": {
            "macos": f"sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain {dest}",
            "windows_admin_cmd": f"certutil -addstore -f ROOT {dest}",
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
    """Promote EduOSS cleanly from demo -> pilot -> standup using eduoss.provision.json."""
    cfg = load_provision_config(config_path)
    if domain_override or target_stage:
        update_data: dict[str, object] = {}
        if domain_override:
            update_data["domain"] = domain_override.strip()
        if target_stage == "pilot":
            update_data["mode"] = "sandbox"
            update_data["security_profile"] = "demo"
        elif target_stage == "standup":
            update_data["mode"] = "production"
            update_data["security_profile"] = "standup"
        cfg = EduossProvisionConfig.model_validate({**cfg.model_dump(by_alias=True), **update_data})

    env_overrides = provision_to_env_overrides(cfg)
    checklist = build_it_cutover_checklist(cfg, env_overrides)
    resolved_env_path = env_path or (repo_root / ".env")

    ckpt = capture_upgrade_checkpoint(
        repo_root=repo_root,
        project_name=project_name,
        target_tag=env_overrides.get("EDUOSS_ENV", "production"),
        dry_run=dry_run,
    )

    purge_summary: dict[str, object] = {"skipped": True}
    should_purge = cfg.source_mode == "campus" and (
        confirm_purge or env_overrides["EDUOSS_SECURITY_PROFILE"] == "standup"
    )
    if should_purge:
        purge_summary = purge_synthetic_data(
            repo_root=repo_root,
            env_map=env_overrides,
            dry_run=dry_run,
        )

    if not dry_run:
        if cfg.campuses:
            write_campuses_seed(
                cfg.campuses,
                repo_root / "02-elt-and-orchestration" / "university_analytics" / "seeds",
            )
        write_campus_env_settings(
            resolved_env_path,
            source_erp=env_overrides.get("SOURCE_ERP") or "banner",
            ingestion_target=env_overrides.get("INGESTION_TARGET", "postgres_ods"),
            ingestion_tier=int(env_overrides.get("INGESTION_TIER", "1") or "1"),
            extra_updates=env_overrides,
        )
        checklist_file = repo_root / "data" / "exports" / "it_dns_email_cutover_checklist.json"
        checklist_file.parent.mkdir(parents=True, exist_ok=True)
        checklist_file.write_text(json.dumps(checklist, indent=2) + "\n", encoding="utf-8")

    return {
        "dry_run": dry_run,
        "domain": cfg.domain,
        "routing_mode": cfg.network.routing_mode,
        "ingress_mode": cfg.ingress_mode,
        "mode": cfg.mode,
        "security_profile": env_overrides["EDUOSS_SECURITY_PROFILE"],
        "email_mode": cfg.email.mode,
        "alert_mode": env_overrides["ALERT_MODE"],
        "checkpoint": ckpt,
        "purge_summary": purge_summary,
        "checklist": checklist,
        "env_keys_updated": sorted(env_overrides),
        "passed": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Promote EduOSS domain, TLS, OIDC & email across demo -> pilot -> standup.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_tr = sub.add_parser("promote", help="Promote platform to pilot or standup from eduoss.provision.json")
    p_tr.add_argument("--config", type=Path, required=True, help="Path to eduoss.provision.json")
    p_tr.add_argument("--stage", choices=("pilot", "standup"), default=None)
    p_tr.add_argument("--domain", default=None, help="Override EDUOSS_DOMAIN")
    p_tr.add_argument("--confirm-purge", action="store_true", help="Purge synthetic SIS/Mailpit/demo tickets")
    p_tr.add_argument("--dry-run", action="store_true")
    p_tr.add_argument("--project", default="eduoss_demo")

    p_ca = sub.add_parser("export-ca", help="Export Caddy local Root CA cert for Mac/Windows/Linux LAN testing")
    p_ca.add_argument("--project", default="eduoss_demo")
    p_ca.add_argument("--out", type=Path, default=None)

    args = parser.parse_args(argv)
    try:
        if args.command == "export-ca":
            res = export_caddy_root_ca(project_name=args.project, out_path=args.out)
        else:
            file_env = {k: v for k, v in dotenv_values(REPO_ROOT / ".env").items() if k and v is not None}
            os.environ.update({k: v for k, v in file_env.items() if k not in os.environ})
            res = transition_standup(
                config_path=args.config,
                target_stage=args.stage,
                domain_override=args.domain,
                confirm_purge=args.confirm_purge,
                dry_run=args.dry_run,
                project_name=args.project,
            )
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
