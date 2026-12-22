r"""Configure Frappe Helpdesk inbound/outbound Email-to-Ticket & Mailpit/campus relay transition (#148)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()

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
    fp = os.getenv(f"{key}_FILE", "").strip()
    if fp and Path(fp).is_file():
        return Path(fp).read_text(encoding="utf-8").strip()
    return os.getenv(key, default).strip()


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

    flagged = bool(reasons)
    # Build steward inspection notice banner only when one or more risk signals fired.
    banner = (
        # Format flagged risk signals into a domain-steward warning banner.
        "[FERPA / GLBA INTAKE NOTICE] Potential restricted student/aid data or bulk attachment detected "
        f"({', '.join(reasons)}). Domain Steward must inspect and redact before triage."
        if flagged
        else ""
    )
    # Return structured triage risk summary for webhook/ticket pre-processing.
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
        "initial_sync_count": "50",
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


def resolve_email_settings(env_map: dict[str, str] | None = None) -> dict[str, object]:
    """Resolve Frappe Email-to-Ticket configuration from environment or secret files.

    Args:
        env_map: Optional environment dictionary override for unit tests.

    Returns:
        Normalized email settings dict for ``disabled``, ``mailpit_demo``, or
        ``campus_relay`` mode.

    Raises:
        ValueError: If ``EDUOSS_EMAIL_MODE`` is not an accepted mode.
    """
    # Select email intake mode (`disabled`, `mailpit_demo`, or `campus_relay`).
    src = dict(os.environ) if env_map is None else env_map
    mode = src.get("EDUOSS_EMAIL_MODE", "mailpit_demo").strip().lower() or "mailpit_demo"
    # Reject unknown modes early to prevent silent misconfiguration.
    if mode not in {"disabled", "mailpit_demo", "campus_relay"}:
        raise ValueError(f"Unsupported EDUOSS_EMAIL_MODE={mode!r}; expected disabled|mailpit_demo|campus_relay.")

    if mode == "mailpit_demo":
        # Local Mailpit container defaults: plaintext port 1025 SMTP, optional IMAP 1110.
        intake = src.get("EMAIL_INTAKE_ADDRESS", "ir-helpdesk@eduoss.local").strip() or "ir-helpdesk@eduoss.local"
        domain = intake.split("@", 1)[1] if "@" in intake else "eduoss.local"
        imap_host = src.get("EMAIL_IMAP_HOST", "mailpit").strip() or "mailpit"
        imap_port = int(src.get("EMAIL_IMAP_PORT", "1110") or "1110")
        # Mailpit demo keeps IMAP disabled unless explicitly enabled.
        use_imap = src.get("EMAIL_USE_IMAP", "false").strip().lower() in {"1", "true", "yes"}
        imap_ssl = src.get("EMAIL_IMAP_SSL", "false").strip().lower() in {"1", "true", "yes"}
        smtp_host = src.get("EMAIL_SMTP_HOST", "mailpit").strip() or "mailpit"
        smtp_port = int(src.get("EMAIL_SMTP_PORT", "1025") or "1025")
        # Plaintext SMTP relay inside Docker network with demo fallback credentials.
        smtp_tls = src.get("EMAIL_SMTP_STARTTLS", "false").strip().lower() in {"1", "true", "yes"}
        imap_pw = _resolve_secret("EMAIL_IMAP_PASSWORD", "demo_mailpit_pw")
        smtp_pw = _resolve_secret("EMAIL_SMTP_PASSWORD", "demo_mailpit_pw")
    else:
        # Campus relay defaults: TLS IMAP 993 + STARTTLS SMTP 587 with `_FILE` secrets.
        intake = src.get("EMAIL_INTAKE_ADDRESS", "ir-helpdesk@campus.edu").strip() or "ir-helpdesk@campus.edu"
        domain = intake.split("@", 1)[1] if "@" in intake else "campus.edu"
        imap_host = src.get("EMAIL_IMAP_HOST", f"imap.{domain}").strip()
        imap_port = int(src.get("EMAIL_IMAP_PORT", "993") or "993")
        # Enable IMAPS + STARTTLS submission by default for campus Exchange/Google relays.
        use_imap = src.get("EMAIL_USE_IMAP", "true").strip().lower() in {"1", "true", "yes"}
        imap_ssl = src.get("EMAIL_IMAP_SSL", "true").strip().lower() in {"1", "true", "yes"}
        smtp_host = src.get("EMAIL_SMTP_HOST", f"smtp.{domain}").strip()
        smtp_port = int(src.get("EMAIL_SMTP_PORT", "587") or "587")
        # Require explicit `_FILE` secret or env passwords (no hardcoded campus fallback).
        smtp_tls = src.get("EMAIL_SMTP_STARTTLS", "true").strip().lower() in {"1", "true", "yes"}
        imap_pw = _resolve_secret("EMAIL_IMAP_PASSWORD", "")
        smtp_pw = _resolve_secret("EMAIL_SMTP_PASSWORD", "")

    return {
        # Mode, intake address, domain, and optional OAuth Connected App fields.
        "mode": mode,
        "intake_address": intake,
        "domain_name": domain,
        "auth_method": src.get("EMAIL_AUTH_METHOD", "Basic").strip() or "Basic",
        # Inbound IMAP host, port, TLS flag, and secret password.
        "connected_app": src.get("EMAIL_CONNECTED_APP", "").strip(),
        "imap_host": imap_host,
        "imap_port": imap_port,
        "use_imap": use_imap,
        # Outbound SMTP host, port, STARTTLS flag, and secret password.
        "imap_use_ssl": imap_ssl,
        "imap_password": imap_pw,
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        # Remaining TLS & SMTP password parameters.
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

    # Build Frappe Email Domain payload matching resolved IMAP/SMTP settings.
    domain_payload = build_email_domain_payload(
        domain_name=str(cfg["domain_name"]),
        imap_host=str(cfg["imap_host"]),
        imap_port=int(cfg["imap_port"]),  # type: ignore[arg-type]
        # Inbound IMAP polling & SSL flags plus outbound SMTP coordinates.
        use_imap=bool(cfg["use_imap"]),
        imap_use_ssl=bool(cfg["imap_use_ssl"]),
        smtp_host=str(cfg["smtp_host"]),
        smtp_port=int(cfg["smtp_port"]),  # type: ignore[arg-type]
        smtp_use_starttls=bool(cfg["smtp_use_starttls"]),
    )
    # Build Frappe Email Account payload routing inbound mail into `HD Ticket`.
    acct_payload = build_email_account_payload(
        intake_address=str(cfg["intake_address"]),
        domain_name=str(cfg["domain_name"]),
        imap_host=str(cfg["imap_host"]),
        # Inbound IMAP port, toggle, SSL flag, and password.
        imap_port=int(cfg["imap_port"]),  # type: ignore[arg-type]
        use_imap=bool(cfg["use_imap"]),
        imap_use_ssl=bool(cfg["imap_use_ssl"]),
        imap_password=str(cfg["imap_password"]),
        # Outbound SMTP host, port, STARTTLS toggle, password, and OAuth fields.
        smtp_host=str(cfg["smtp_host"]),
        smtp_port=int(cfg["smtp_port"]),  # type: ignore[arg-type]
        smtp_use_starttls=bool(cfg["smtp_use_starttls"]),
        smtp_password=str(cfg["smtp_password"]),
        auth_method=str(cfg["auth_method"]),
        connected_app=str(cfg["connected_app"]),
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
    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    sess = requests.Session()
    # Log in as Administrator (or configured `FRAPPE_USER`) so Email Doctype writes succeed.
    sess.post(
        # Submit Administrator form login to establish Frappe `sid` session cookie.
        f"{frappe_url}/api/method/login",
        data={"usr": os.getenv("FRAPPE_USER", "Administrator"), "pwd": _resolve_secret("FRAPPE_PASSWORD", "admin")},
        # Fail fast if Frappe login endpoint rejects credentials or times out.
        timeout=20,
    ).raise_for_status()

    # Upsert `Email Domain/<domain_name>` via PUT if present, else POST.
    dom_name = str(cfg["domain_name"])
    ex_dom = sess.get(f"{frappe_url}/api/resource/Email Domain/{dom_name}", timeout=15)
    # Update existing Email Domain or create a new one.
    if ex_dom.status_code == 200:
        sess.put(f"{frappe_url}/api/resource/Email Domain/{dom_name}", json=domain_payload, timeout=15).raise_for_status()
    else:
        sess.post(f"{frappe_url}/api/resource/Email Domain", json=domain_payload, timeout=15).raise_for_status()

    # Upsert `Email Account/EduOSS IR Helpdesk` linked to the domain above.
    acct_name = "EduOSS IR Helpdesk"
    ex_acct = sess.get(f"{frappe_url}/api/resource/Email Account/{acct_name}", timeout=15)
    # Update existing Email Account or create a new one.
    if ex_acct.status_code == 200:
        sess.put(f"{frappe_url}/api/resource/Email Account/{acct_name}", json=acct_payload, timeout=15).raise_for_status()
    else:
        sess.post(f"{frappe_url}/api/resource/Email Account", json=acct_payload, timeout=15).raise_for_status()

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
