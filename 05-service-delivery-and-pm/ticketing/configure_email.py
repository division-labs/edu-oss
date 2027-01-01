r"""Configure Frappe Helpdesk inbound/outbound Email-to-Ticket & Mailpit/campus relay transition (#148)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, TypedDict

import requests
from dotenv import load_dotenv

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from eduoss.core.urls import resolve_internal_service_url
from frappe_client import SharedFrappeClient, resolve_frappe_secret

load_dotenv()


class EmailSettings(TypedDict):
    """Typed resolved Frappe Email-to-Ticket settings."""

    mode: str
    intake_address: str
    domain_name: str
    auth_method: str
    connected_app: str
    imap_host: str
    imap_port: int
    use_imap: bool
    imap_use_ssl: bool
    imap_password: str
    smtp_host: str
    smtp_port: int
    smtp_use_starttls: bool
    smtp_password: str


PII_INTAKE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ssn_pattern", re.compile(r"\b\d{3}-\d{2}-\d{4}\b|\bssn\b|social security", re.IGNORECASE)),
    ("ferpa_transcript", re.compile(r"\btranscript\b|\bgpa\b|\bgrade\s+report\b|\bstudent\s+id\b", re.IGNORECASE)),
    ("title_iv_aid", re.compile(r"\bfafsa\b|\bsai\b|\bisir\b|\btitle\s*iv\b", re.IGNORECASE)),
    ("health_rhi_phi", re.compile(r"\bhipaa\b|\bmedical\b|\bcounseling\b|\bimmunization\b", re.IGNORECASE)),
)
RISKY_ATTACHMENT_EXTENSIONS: frozenset[str] = frozenset({".csv", ".xlsx", ".xls", ".tsv", ".parquet", ".sql", ".zip"})


def _resolve_secret(key: str, default: str = "") -> str:
    """Resolve an email relay credential from ``<KEY>_FILE`` secret or env var.

    Args:
        key: Environment variable base name.
        default: Fallback string when neither file nor env var is set.

    Returns:
        Stripped credential string.
    """
    return resolve_frappe_secret(key, default)


def assess_inbound_email_ferpa_risk(
    subject: str,
    body: str,
    attachment_names: list[str] | tuple[str, ...] = (),
) -> dict[str, object]:
    r"""Screen inbound Email-to-Ticket content for potential PII/FERPA/Title IV data needing redaction.

    Args:
        subject: Email subject line.
        body: Email plain-text/HTML body content.
        attachment_names: Filenames attached to the inbound email.

    Returns:
        Dictionary with ``flagged`` boolean, ``reasons`` list, and
        ``warning_banner`` string for Domain Steward triage.
    """
    reasons: list[str] = []
    combined = f"{subject}\n{body}"
    # Scan combined subject+body against SSN, FERPA, Title IV, and PHI regexes.
    for label, pat in PII_INTAKE_PATTERNS:
        if pat.search(combined):
            reasons.append(label)
    # Flag tabular/archive attachments capable of carrying bulk student extracts.
    for fname in attachment_names:
        suffix = Path(str(fname).strip()).suffix.lower()
        # Append `attachment_ext:<ext>` reason when suffix matches risky formats.
        if suffix in RISKY_ATTACHMENT_EXTENSIONS:
            reasons.append(f"attachment_ext:{suffix}")

    # Build a calm TipTap HTML privacy screening note when any indicator triggered.
    flagged = bool(reasons)
    banner = ""
    if flagged:
        # Lazy-import shared TipTap brief renderer and topology-aware URL resolver.
        from kb_desk_loader import render_ticket_brief_html
        from eduoss.core.urls import resolve_service_url

        # Convert internal indicator codes into plain-English labels for the steward note.
        human_reasons = [
            f"attached {r.split(':', 1)[1]} file" if r.startswith("attachment_ext:") else r.replace("_", " ")
            for r in reasons
        ]
        # Render structured zero-blame privacy pause brief with quiet closing marker.
        banner = render_ticket_brief_html(
            summary=(
                "Automated intake routing paused because this message may include restricted student or financial aid "
                "details or a bulk data file."
            ),
            # State the exact steward deliverable and confirm no requester action is needed yet.
            deliverable=(
                "Domain Steward privacy review before triage. No action is needed from the requester unless "
                "the steward requests a secure file transfer."
            ),
            # Include detected indicators and the portable FERPA guide link.
            details=(("Detected indicators", ", ".join(human_reasons)),),
            links=(
                (
                    "Data Classification & FERPA Guide",
                    resolve_service_url("cookbook", "/cookbook/governance/data-classification-and-ferpa/", context="ticket"),
                ),
            ),
            # Append machine-readable notice marker for sensor idempotency.
            closing="Reference: [FERPA / GLBA INTAKE NOTICE]",
        )
    return {"flagged": flagged, "reasons": reasons, "warning_banner": banner}


def build_email_domain_payload(
    *,
    domain_name: str,
    imap_host: str,
    imap_port: int,
    use_imap: bool,
    imap_use_ssl: bool,
    smtp_host: str,
    smtp_port: int,
    smtp_use_starttls: bool,
    attachment_limit_mb: int = 10,
) -> dict[str, object]:
    """Build a Frappe ``Email Domain`` document for Mailpit demo or campus IMAP/SMTP relay.

    Args:
        domain_name: Mail domain suffix (e.g., ``"eduoss.local"`` or ``"campus.edu"``).
        imap_host: Inbound IMAP server hostname.
        imap_port: Inbound IMAP/POP port.
        use_imap: Enable IMAP polling instead of POP3.
        imap_use_ssl: Enable implicit TLS on inbound connection.
        smtp_host: Outbound SMTP relay hostname.
        smtp_port: Outbound SMTP port.
        smtp_use_starttls: Upgrade outbound SMTP via STARTTLS.
        attachment_limit_mb: Max attachment size in MiB (defaults to ``10``).

    Returns:
        Dictionary formatted for Frappe ``Email Domain`` REST upsert.
    """
    return {
        # Frappe DocType identifier and inbound IMAP/POP3 server settings.
        "doctype": "Email Domain",
        "domain_name": domain_name,
        "email_server": imap_host,
        "use_imap": 1 if use_imap else 0,
        # Port and TLS settings for inbound mail polling.
        "incoming_port": str(imap_port),
        "use_ssl": 1 if imap_use_ssl else 0,
        "smtp_server": smtp_host,
        "smtp_port": str(smtp_port),
        # Outbound STARTTLS flag and 10 MiB attachment ceiling.
        "use_tls": 1 if smtp_use_starttls else 0,
        "use_ssl_for_outgoing": 0,
        "attachment_limit": attachment_limit_mb,
    }


def build_email_account_payload(
    *,
    intake_address: str,
    domain_name: str,
    imap_host: str,
    imap_port: int,
    use_imap: bool,
    imap_use_ssl: bool,
    imap_password: str,
    smtp_host: str,
    smtp_port: int,
    smtp_use_starttls: bool,
    smtp_password: str,
    auth_method: str = "Basic",
    connected_app: str = "",
) -> dict[str, object]:
    """Build a Frappe ``Email Account`` document appending inbound messages to ``HD Ticket``.

    Args:
        intake_address: Shared Helpdesk inbox address (e.g. ``ir-helpdesk@eduoss.local``).
        domain_name: Parent ``Email Domain`` name.
        imap_host: Inbound IMAP server host.
        imap_port: Inbound IMAP server port.
        use_imap: Enable IMAP polling.
        imap_use_ssl: Use SSL/TLS for IMAP.
        imap_password: IMAP password when ``auth_method == "Basic"``.
        smtp_host: Outbound SMTP relay host.
        smtp_port: Outbound SMTP relay port.
        smtp_use_starttls: Enable STARTTLS for outbound SMTP.
        smtp_password: SMTP password when ``auth_method == "Basic"``.
        auth_method: ``"Basic"`` or ``"OAuth"`` authentication mode.
        connected_app: Frappe ``Connected App`` name when ``auth_method == "OAuth"``.

    Returns:
        Dictionary formatted for Frappe ``Email Account`` REST upsert.
    """
    payload: dict[str, object] = {
        # Account identity and parent domain binding.
        "doctype": "Email Account",
        "email_account_name": "EduOSS IR Helpdesk",
        "email_id": intake_address,
        "domain": domain_name,
        # Authentication method (`Basic` vs `OAuth`) and inbound ticket creation toggle.
        "auth_method": auth_method,
        "enable_incoming": 1,
        "use_imap": 1 if use_imap else 0,
        "email_server": imap_host,
        # Inbound IMAP port/TLS and automatic `HD Ticket` appending.
        "incoming_port": str(imap_port),
        "use_ssl": 1 if imap_use_ssl else 0,
        "append_to": "HD Ticket",
        "default_incoming": 1,
        # Poll unread messages (initial backfill 50) and auto-create Frappe Contacts.
        "email_sync_option": "UNSEEN",
        "initial_sync_count": "100",
        "create_contact": 1,
        "track_email_status": 1,
        # Outbound SMTP relay coordinates and TLS upgrade toggle.
        "enable_outgoing": 1,
        "smtp_server": smtp_host,
        "smtp_port": str(smtp_port),
        "use_tls": 1 if smtp_use_starttls else 0,
        # Enforce consistent `From` address/name on outbound ticket replies.
        "default_outgoing": 1,
        "always_use_account_email_id_as_sender": 1,
        "always_use_account_name_as_sender_name": 1,
    }
    # Bind Frappe OAuth Connected App when campus M365/Google OAuth is used; else passwords.
    if auth_method == "OAuth" and connected_app:
        payload["connected_app"] = connected_app
        payload["connected_user"] = intake_address
    else:
        # Store Basic IMAP and SMTP credentials when OAuth is not enabled.
        payload["password"] = imap_password
        payload["smtp_password"] = smtp_password
    return payload


def resolve_email_settings(env_map: dict[str, str] | None = None) -> EmailSettings:
    """Resolve Frappe Email-to-Ticket configuration from environment/files.

    Args:
        env_map: Optional environment mapping overriding ``os.environ``.

    Returns:
        Validated ``EmailSettings`` dictionary with IMAP/SMTP hosts, ports,
        TLS flags, and resolved credentials.

    Raises:
        ValueError: If ``EDUOSS_EMAIL_MODE`` is not one of ``disabled``,
            ``mailpit_demo``, or ``campus_relay``.
    """
    # Normalize operating mode and reject unrecognized relay profiles early.
    src = dict(os.environ) if env_map is None else env_map
    mode = src.get("EDUOSS_EMAIL_MODE", "mailpit_demo").strip().lower() or "mailpit_demo"
    if mode not in {"disabled", "mailpit_demo", "campus_relay"}:
        raise ValueError(f"Unsupported EDUOSS_EMAIL_MODE={mode!r}; expected disabled|mailpit_demo|campus_relay.")

    # Use local Mailpit container defaults for offline demos vs hardened TLS for campus relays.
    if mode == "mailpit_demo":
        intake = src.get("EMAIL_INTAKE_ADDRESS", "ir-helpdesk@eduoss.local").strip() or "ir-helpdesk@eduoss.local"
        domain = intake.split("@", 1)[1] if "@" in intake else "eduoss.local"
        # Resolve Mailpit IMAP settings (disabled by default in container demo mode).
        imap_host = src.get("EMAIL_IMAP_HOST", "mailpit").strip() or "mailpit"
        imap_port = int(src.get("EMAIL_IMAP_PORT", "1110") or "1110")
        use_imap = src.get("EMAIL_USE_IMAP", "false").strip().lower() in {"1", "true", "yes"}
        imap_ssl = src.get("EMAIL_IMAP_SSL", "false").strip().lower() in {"1", "true", "yes"}
        # Resolve Mailpit SMTP sink host/port without STARTTLS requirement.
        smtp_host = src.get("EMAIL_SMTP_HOST", "mailpit").strip() or "mailpit"
        smtp_port = int(src.get("EMAIL_SMTP_PORT", "1025") or "1025")
        smtp_tls = src.get("EMAIL_SMTP_STARTTLS", "false").strip().lower() in {"1", "true", "yes"}
        # Load non-sensitive demo passwords via secret helper.
        imap_pw = _resolve_secret("EMAIL_IMAP_PASSWORD", "demo_mailpit_pw")
        smtp_pw = _resolve_secret("EMAIL_SMTP_PASSWORD", "demo_mailpit_pw")
    else:
        # Derive institutional domain and default encrypted IMAPS/STARTTLS ports.
        intake = src.get("EMAIL_INTAKE_ADDRESS", "ir-helpdesk@university.edu").strip() or "ir-helpdesk@university.edu"
        domain = intake.split("@", 1)[1] if "@" in intake else "university.edu"
        imap_host = src.get("EMAIL_IMAP_HOST", f"imap.{domain}").strip()
        imap_port = int(src.get("EMAIL_IMAP_PORT", "993") or "993")
        # Default campus relays to encrypted IMAP + SSL and STARTTLS SMTP submission.
        use_imap = src.get("EMAIL_USE_IMAP", "true").strip().lower() in {"1", "true", "yes"}
        imap_ssl = src.get("EMAIL_IMAP_SSL", "true").strip().lower() in {"1", "true", "yes"}
        smtp_host = src.get("EMAIL_SMTP_HOST", f"smtp.{domain}").strip()
        smtp_port = int(src.get("EMAIL_SMTP_PORT", "587") or "587")
        # Require STARTTLS by default and read campus relay secrets without fallback literals.
        smtp_tls = src.get("EMAIL_SMTP_STARTTLS", "true").strip().lower() in {"1", "true", "yes"}
        imap_pw = _resolve_secret("EMAIL_IMAP_PASSWORD", "")
        smtp_pw = _resolve_secret("EMAIL_SMTP_PASSWORD", "")

    # Return unified `EmailSettings` payload consumed by Frappe Domain/Account builders.
    return {
        "mode": mode,
        "intake_address": intake,
        "domain_name": domain,
        # Capture auth method (`Basic` vs `OAuth`) and optional Frappe Connected App name.
        "auth_method": src.get("EMAIL_AUTH_METHOD", "Basic").strip() or "Basic",
        "connected_app": src.get("EMAIL_CONNECTED_APP", "").strip(),
        "imap_host": imap_host,
        "imap_port": imap_port,
        # Include inbound IMAP toggle, SSL flag, and resolved credential.
        "use_imap": use_imap,
        "imap_use_ssl": imap_ssl,
        "imap_password": imap_pw,
        "smtp_host": smtp_host,
        # Include outbound SMTP port, STARTTLS enforcement flag, and secret.
        "smtp_port": smtp_port,
        "smtp_use_starttls": smtp_tls,
        "smtp_password": smtp_pw,
    }


def apply_frappe_email_config(
    *,
    env_map: dict[str, str] | None = None,
    dry_run: bool = False,
) -> dict[str, object]:
    """Provision or transition Frappe ``Email Domain`` and ``Email Account`` (idempotent).

    Args:
        env_map: Optional env dict override passed to ``resolve_email_settings``.
        dry_run: When ``True``, returns redacted payloads without mutating Frappe.

    Returns:
        Summary dict describing applied mode, or redacted dry-run payloads.
    """
    cfg = resolve_email_settings(env_map=env_map)
    if cfg["mode"] == "disabled":
        return {"mode": "disabled", "applied": False, "dry_run": dry_run}

    # Build Email Domain and Email Account payloads from validated environment settings.
    domain_payload: dict[str, Any] = build_email_domain_payload(
        domain_name=cfg["domain_name"],
        imap_host=cfg["imap_host"],
        imap_port=cfg["imap_port"],
        # Pass inbound IMAP protocol and TLS flags into Frappe Email Domain.
        use_imap=cfg["use_imap"],
        imap_use_ssl=cfg["imap_use_ssl"],
        smtp_host=cfg["smtp_host"],
        # Pass outbound SMTP relay port and STARTTLS enforcement setting.
        smtp_port=cfg["smtp_port"],
        smtp_use_starttls=cfg["smtp_use_starttls"],
    )
    # Construct Frappe Email Account document payload targeting the intake domain.
    acct_payload: dict[str, Any] = build_email_account_payload(
        intake_address=cfg["intake_address"],
        domain_name=cfg["domain_name"],
        imap_host=cfg["imap_host"],
        # Bind IMAP listener port, polling toggle, SSL flag, and mailbox secret.
        imap_port=cfg["imap_port"],
        use_imap=cfg["use_imap"],
        imap_use_ssl=cfg["imap_use_ssl"],
        imap_password=cfg["imap_password"],
        # Bind outbound SMTP relay host, port, STARTTLS toggle, and credential.
        smtp_host=cfg["smtp_host"],
        smtp_port=cfg["smtp_port"],
        smtp_use_starttls=cfg["smtp_use_starttls"],
        smtp_password=cfg["smtp_password"],
        # Attach authentication scheme (`Basic` vs `OAuth`) and optional Connected App.
        auth_method=cfg["auth_method"],
        connected_app=cfg["connected_app"],
    )
    # Return redacted preview without hitting Frappe HTTP API during `--dry-run`.
    if dry_run:
        redacted_acct = {**acct_payload, "password": "***", "smtp_password": "***"}
        # Mask IMAP/SMTP secrets before returning dry-run payload structure.
        return {
            "dry_run": True,
            "mode": cfg["mode"],
            # Include non-secret domain config alongside redacted account credentials.
            "email_domain": domain_payload,
            "email_account": redacted_acct,
        }

    # Authenticate admin session against Frappe Helpdesk REST API.
    frappe_url = resolve_internal_service_url("frappe")
    client = SharedFrappeClient(frappe_url)
    client.upsert_resource("Email Domain", cfg["domain_name"], domain_payload)
    client.upsert_resource("Email Account", "EduOSS IR Helpdesk", acct_payload)

    # Return applied email configuration summary for CLI output.
    return {"dry_run": False, "applied": True, "mode": cfg["mode"], "intake_address": cfg["intake_address"]}


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint parsing ``--dry-run`` and applying Frappe email settings.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.

    Returns:
        Exit code ``0`` on success, ``1`` on configuration or HTTP failure.
    """
    # Parse `--dry-run` flag to support redacted payload inspection before mutating Frappe.
    parser = argparse.ArgumentParser(description="Configure or transition Frappe Helpdesk Email-to-Ticket.")
    parser.add_argument("--dry-run", action="store_true", help="Print resolved Email Domain & Account payloads without mutating Frappe")
    args = parser.parse_args(argv)
    try:
        # Apply or preview email configuration and print structured JSON result.
        res = apply_frappe_email_config(dry_run=args.dry_run)
    except (ValueError, requests.RequestException) as exc:
        print(f"Frappe Email-to-Ticket configuration failed: {exc}", file=sys.stderr)
        return 1
    # Print resulting dry-run/applied JSON summary to stdout on success.
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
