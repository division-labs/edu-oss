"""Frappe Helpdesk intake validator and Dagster quarantine webhook router for Phase 5."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TypedDict

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.api_contracts import QuarantineAlertPayload

SCHEMA_PATH = Path(__file__).resolve().parent / "intake_schemas.yaml"


class RoutedTicket(TypedDict):
    """Structured ticket payload ready for Frappe Helpdesk REST API."""

    subject: str
    priority: str
    domain: str
    assigned_steward: str
    queue: str
    dual_control_required: bool
    runbook: str
    details: str


def load_intake_config(path: Path = SCHEMA_PATH) -> dict[str, object]:
    """Load declarative Frappe Helpdesk intake and routing configuration.

    Args:
        path: Path to ``intake_schemas.yaml``.

    Returns:
        Parsed YAML intake schema dictionary.
    """
    return dict(yaml.safe_load(path.read_text(encoding="utf-8")))


def route_quarantine_alert(
    alert_code: str,
    details: str,
    config: dict[str, object] | None = None,
) -> RoutedTicket:
    """Map a Dagster quarantine or failure event to the owning Domain Steward ticket.

    Args:
        alert_code: Canonical quarantine alert identifier (e.g.
            ``"UNMAPPED_PROGRAM_CODE"`` or ``"UNMAPPED_FUND_CODE"``).
        details: Diagnostic message attached to the Frappe ticket description.
        config: Optional parsed ``intake_schemas.yaml`` dictionary.

    Returns:
        ``RoutedTicket`` dictionary with SLA priority, Domain Steward queue,
        runbook link, and dual-control flag.

    Raises:
        TypeError: If ``intake_schemas.yaml`` lacks list/dict routing tables.
    """
    # Validate and normalize alert fields against the canonical Pydantic contract.
    validated = QuarantineAlertPayload.model_validate({"alert_code": alert_code, "details": details})
    alert_code = validated.alert_code
    details = validated.details
    # Read route rules and domain steward map from `intake_schemas.yaml`.
    cfg = config or load_intake_config()
    routes = cfg.get("quarantine_webhook_routing", [])
    stewards = cfg.get("steward_routing_by_domain", {})

    # Fail fast if YAML routing tables do not match expected list/dict types.
    if not isinstance(routes, list) or not isinstance(stewards, dict):
        raise TypeError("Invalid intake_schemas.yaml structure.")

    for rule in routes:
        # Match incoming Dagster alert_code against declarative quarantine routing rules.
        if isinstance(rule, dict) and rule.get("alert_code") == alert_code:
            domain = str(rule["target_domain"])
            domain_meta = stewards.get(domain, {})
            # Resolve Frappe agent group queue (defaulting to `ir-core-analytics`).
            queue = str(domain_meta.get("queue", "ir-core-analytics")) if isinstance(domain_meta, dict) else "ir-core-analytics"
            return RoutedTicket(
                # Prefix subject with SLA tier (`[P2_Urgent]`) for Frappe triage sorting.
                subject=f"[{rule['default_sla']}] Automated Quarantine Alert: {alert_code}",
                priority=str(rule["default_sla"]),
                domain=domain,
                assigned_steward=str(rule["steward_role"]),
                # Include target steward queue, dual-control flag, and linked SOP runbook.
                queue=queue,
                dual_control_required=bool(rule.get("dual_control_required", False)),
                runbook=str(rule.get("auto_attach_runbook", "")),
                details=details,
            )

    # Safe fallback routes unknown alerts to IR Core Analytics at P2_Urgent SLA.
    return RoutedTicket(
        # Label unclassified alert at P2_Urgent SLA and attach canonical Census FAQ runbook.
        subject=f"[P2_Urgent] Unclassified Pipeline Alert: {alert_code}",
        priority="P2_Urgent",
        domain="Institutional_Reporting_and_KPIs",
        assigned_steward="IR_Director",
        # Route unknown quarantine codes to core IR analysts without dual-control lock.
        queue="ir-core-analytics",
        dual_control_required=False,
        runbook="FAQ-Census-vs-Live-Data.md",
        details=details,
    )
