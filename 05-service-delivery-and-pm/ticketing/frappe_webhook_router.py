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
    """Resolve a human-readable steward title declaratively from `intake_schemas.yaml`."""
    cleaned = str(role_code or "").strip()
    if not cleaned:
        return "Platform Admin"
    cfg = config or load_intake_config()
    stewards = cfg.get("steward_routing_by_domain", {})
    if isinstance(stewards, dict):
        for meta in stewards.values():
            if isinstance(meta, dict) and str(meta.get("steward_role") or "").strip() == cleaned:
                title = str(meta.get("steward_title") or "").strip()
                if title:
                    return title
    return cleaned.replace("_", " ").strip()


def resolve_queue_for_steward(steward_role: str, config: dict[str, object] | None = None) -> str:
    """Resolve the ITSM agent queue for a Domain Steward declaratively from `intake_schemas.yaml`."""
    cleaned = str(steward_role or "").strip()
    queue = "admin"
    try:
        cfg = config or load_intake_config()
        default_q = str(cfg.get("default_queue") or "").strip()
        if default_q:
            queue = default_q
        stewards = cfg.get("steward_routing_by_domain", {})
        if cleaned and isinstance(stewards, dict):
            for meta in stewards.values():
                if isinstance(meta, dict) and str(meta.get("steward_role") or "").strip() == cleaned:
                    q_val = str(meta.get("queue") or "").strip()
                    if q_val:
                        return q_val
    except (OSError, ValueError):
        pass
    return queue


def build_quarantine_table_alert_map(config: dict[str, object] | None = None) -> dict[str, str]:
    """Build a lowercase `quarantine_table -> alert_code` lookup from `intake_schemas.yaml`."""
    cfg = config or load_intake_config()
    routes = cfg.get("quarantine_webhook_routing", [])
    mapping: dict[str, str] = {}
    if isinstance(routes, list):
        for rule in routes:
            if not isinstance(rule, dict):
                continue
            tbl = str(rule.get("quarantine_table") or "").strip().lower()
            code = str(rule.get("alert_code") or "").strip()
            if tbl and code:
                mapping[tbl] = code
    return mapping


def route_quarantine_alert(
    alert_code: str,
    details: str,
    config: dict[str, object] | None = None,
    *,
    fallback_steward: str = "",
) -> RoutedTicket:
    """Map a Dagster quarantine, job-failure, or drift alert to the owning Domain Steward ticket."""
    validated = QuarantineAlertPayload.model_validate({"alert_code": alert_code, "details": details})
    alert_code = validated.alert_code
    details = validated.details
    cfg = config or load_intake_config()
    routes = cfg.get("quarantine_webhook_routing", [])
    stewards = cfg.get("steward_routing_by_domain", {})

    if not isinstance(routes, list) or not isinstance(stewards, dict):
        raise TypeError("Invalid intake_schemas.yaml structure.")

    candidate_codes = [alert_code]
    if alert_code.startswith("JOB_FAILURE_") and "DAGSTER_JOB_FAILURE" not in candidate_codes:
        candidate_codes.append("DAGSTER_JOB_FAILURE")

    for target_code in candidate_codes:
        for rule in routes:
            if isinstance(rule, dict) and rule.get("alert_code") == target_code:
                domain = str(rule["target_domain"])
                domain_meta = stewards.get(domain, {})
                queue = str(domain_meta.get("queue", "admin")) if isinstance(domain_meta, dict) else "admin"
                role_code = str(rule["steward_role"])
                return RoutedTicket(
                    subject=f"[{rule['default_sla']}] Automated Quarantine Alert: {alert_code}",
                    priority=str(rule["default_sla"]),
                    domain=domain,
                    assigned_steward=role_code,
                    steward_title=resolve_steward_title(role_code, cfg),
                    queue=queue,
                    dual_control_required=bool(rule.get("dual_control_required", False)),
                    runbook=str(rule.get("auto_attach_runbook", "")),
                    details=details,
                )

    eff_steward = str(fallback_steward or "").strip() or "admin"
    eff_queue = resolve_queue_for_steward(eff_steward, cfg) if eff_steward != "admin" else "admin"
    return RoutedTicket(
        subject=f"[P2_Urgent] Unclassified Pipeline Alert: {alert_code}",
        priority="P2_Urgent",
        domain="Platform_Administration",
        assigned_steward=eff_steward,
        steward_title=resolve_steward_title(eff_steward, cfg),
        queue=eff_queue,
        dual_control_required=False,
        runbook="FAQ-Census-vs-Live-Data.md",
        details=details,
    )
