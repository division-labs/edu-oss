"""Frappe Helpdesk intake validator and Dagster quarantine webhook router for Phase 5."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TypedDict

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from eduoss.contracts.api import QuarantineAlertPayload
from eduoss.core.env import resolve_blueprint_path

SCHEMA_PATH = Path(__file__).resolve().parent / "intake_schemas.yaml"


class RoutedTicket(TypedDict):
    """Structured ticket payload ready for Frappe Helpdesk REST API."""

    subject: str
    priority: str
    domain: str
    assigned_steward: str
    steward_title: str
    queue: str
    dual_control_required: bool
    runbook: str
    details: str


def load_intake_config(path: Path | None = None) -> dict[str, object]:
    """Load declarative Frappe Helpdesk intake and routing configuration (with blueprint overlay)."""
    target = path if path is not None else resolve_blueprint_path("05-service-delivery-and-pm/ticketing/intake_schemas.yaml", _REPO_ROOT)
    return dict(yaml.safe_load(target.read_text(encoding="utf-8")))


def resolve_steward_title(role_code: str, config: dict[str, object] | None = None) -> str:
    """Resolve a human-readable steward title declaratively from `intake_schemas.yaml`.

    Args:
        role_code: Internal steward role identifier (for example ``IR_Director``).
        config: Optional parsed ``intake_schemas.yaml`` dictionary.

    Returns:
        Configured institutional steward title or normalized fallback string.
    """
    # Return default office label when no steward role code was provided.
    cleaned = str(role_code or "").strip()
    if not cleaned:
        return "Platform Admin"
    # Look up matching `steward_title` across domain entries in `intake_schemas.yaml`.
    cfg = config or load_intake_config()
    stewards = cfg.get("steward_routing_by_domain", {})
    if isinstance(stewards, dict):
        for meta in stewards.values():
            # Return explicit blueprint/YAML title whenever configured for this role.
            if isinstance(meta, dict) and str(meta.get("steward_role") or "").strip() == cleaned:
                title = str(meta.get("steward_title") or "").strip()
                if title:
                    return title
    # Fall back cleanly to space-separated words for custom unmapped roles.
    return cleaned.replace("_", " ").strip()


def resolve_queue_for_steward(steward_role: str, config: dict[str, object] | None = None) -> str:
    """Resolve the ITSM agent queue for a Domain Steward declaratively from `intake_schemas.yaml`.

    Args:
        steward_role: Canonical Domain Steward role identifier (e.g., `University_Registrar`).
        config: Optional pre-loaded `intake_schemas.yaml` dictionary.

    Returns:
        Matching ITSM queue slug, defaulting to configured `default_queue` or `"admin"`.
    """
    # Normalize the incoming steward role and seed the fallback queue to `"admin"`.
    cleaned = str(steward_role or "").strip()
    queue = "admin"
    try:
        # Load declarative routing YAML and extract its optional default queue.
        cfg = config or load_intake_config()
        default_q = str(cfg.get("default_queue") or "").strip()
        if default_q:
            queue = default_q
        # Scan domain steward routing entries for an exact `steward_role` match.
        stewards = cfg.get("steward_routing_by_domain", {})
        if cleaned and isinstance(stewards, dict):
            for meta in stewards.values():
                # Return the configured agent queue slug on first matching steward entry.
                if isinstance(meta, dict) and str(meta.get("steward_role") or "").strip() == cleaned:
                    q_val = str(meta.get("queue") or "").strip()
                    # Short-circuit as soon as a non-empty queue name is found.
                    if q_val:
                        return q_val
    except (OSError, ValueError):
        # Fall back cleanly when intake routing configuration cannot be read.
        pass
    return queue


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
            queue = str(domain_meta.get("queue", "admin")) if isinstance(domain_meta, dict) else "admin"
            role_code = str(rule["steward_role"])
            return RoutedTicket(
                # Prefix subject with SLA tier (`[P2_Urgent]`) for Frappe triage sorting.
                subject=f"[{rule['default_sla']}] Automated Quarantine Alert: {alert_code}",
                priority=str(rule["default_sla"]),
                domain=domain,
                assigned_steward=role_code,
                # Include declarative steward display title alongside canonical queue/runbook.
                steward_title=resolve_steward_title(role_code, cfg),
                queue=queue,
                dual_control_required=bool(rule.get("dual_control_required", False)),
                # Continue building structured Frappe ticket payload and metadata fields.
                runbook=str(rule.get("auto_attach_runbook", "")),
                details=details,
            )

    # Safe fallback routes unknown alerts to IR Core Analytics at P2_Urgent SLA.
    return RoutedTicket(
        # Label unclassified alert at P2_Urgent SLA and attach canonical Census FAQ runbook.
        subject=f"[P2_Urgent] Unclassified Pipeline Alert: {alert_code}",
        priority="P2_Urgent",
        domain="Platform_Administration",
        assigned_steward="admin",
        # Attach declarative fallback steward title from `intake_schemas.yaml`.
        steward_title=resolve_steward_title("admin", cfg),
        queue="admin",
        # Continue building structured Frappe ticket payload and metadata fields.
        dual_control_required=False,
        runbook="FAQ-Census-vs-Live-Data.md",
        details=details,
    )
