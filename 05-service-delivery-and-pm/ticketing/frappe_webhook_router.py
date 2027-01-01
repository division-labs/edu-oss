"""Frappe Helpdesk intake validator and Dagster quarantine webhook router for Phase 5."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TypedDict

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from eduoss.contracts.api import IntakeSchemasConfig, QuarantineAlertPayload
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


def load_intake_schema(path: Path | None = None) -> IntakeSchemasConfig:
    """Load and Pydantic-validate `intake_schemas.yaml` (honoring blueprint overlays)."""
    target = path if path is not None else resolve_blueprint_path("05-service-delivery-and-pm/ticketing/intake_schemas.yaml", _REPO_ROOT)
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    return IntakeSchemasConfig.model_validate(raw)


def load_intake_config(path: Path | None = None) -> dict[str, object]:
    """Load Pydantic-validated Frappe Helpdesk intake and routing configuration as a dict."""
    return load_intake_schema(path).model_dump()


def _alert_subject_prefix(alert_code: str) -> str:
    if alert_code.startswith("JOB_FAILURE_") or alert_code == "DAGSTER_JOB_FAILURE":
        return "Dagster Job Failure"
    if alert_code.startswith("ML_"):
        return "ML Drift Alert"
    return "Automated Quarantine Alert"


def _resolve_steward_title_from_schema(role_code: str, schema: IntakeSchemasConfig) -> str:
    cleaned = str(role_code or "").strip()
    if not cleaned:
        return "Platform Admin"
    for meta in schema.steward_routing_by_domain.values():
        if meta.steward_role.strip() == cleaned and meta.steward_title.strip():
            return meta.steward_title.strip()
    return cleaned.replace("_", " ").strip()


def _resolve_queue_from_schema(steward_role: str, schema: IntakeSchemasConfig) -> str:
    cleaned = str(steward_role or "").strip()
    queue = schema.default_queue.strip() or "admin"
    if cleaned:
        for meta in schema.steward_routing_by_domain.values():
            if meta.steward_role.strip() == cleaned and meta.queue.strip():
                return meta.queue.strip()
    return queue


def resolve_steward_title(role_code: str, config: dict[str, object] | None = None) -> str:
    """Resolve a human-readable steward title declaratively from `intake_schemas.yaml`."""
    cleaned = str(role_code or "").strip()
    if not cleaned:
        return "Platform Admin"
    schema = IntakeSchemasConfig.model_validate(config) if config is not None else load_intake_schema()
    return _resolve_steward_title_from_schema(cleaned, schema)


def resolve_queue_for_steward(steward_role: str, config: dict[str, object] | None = None) -> str:
    """Resolve the ITSM agent queue for a Domain Steward declaratively from `intake_schemas.yaml`."""
    try:
        schema = IntakeSchemasConfig.model_validate(config) if config is not None else load_intake_schema()
        return _resolve_queue_from_schema(steward_role, schema)
    except (OSError, ValueError):
        return "admin"


def build_quarantine_table_alert_map(config: dict[str, object] | None = None) -> dict[str, str]:
    """Build a lowercase `quarantine_table -> alert_code` lookup from `intake_schemas.yaml`."""
    schema = IntakeSchemasConfig.model_validate(config) if config is not None else load_intake_schema()
    return {
        rule.quarantine_table.strip().lower(): rule.alert_code
        for rule in schema.quarantine_webhook_routing
        if rule.quarantine_table.strip() and rule.alert_code.strip()
    }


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
    schema = IntakeSchemasConfig.model_validate(config) if config is not None else load_intake_schema()

    candidate_codes = [alert_code]
    if alert_code.startswith("JOB_FAILURE_") and "DAGSTER_JOB_FAILURE" not in candidate_codes:
        candidate_codes.append("DAGSTER_JOB_FAILURE")

    for target_code in candidate_codes:
        for rule in schema.quarantine_webhook_routing:
            if rule.alert_code == target_code:
                domain_meta = schema.steward_routing_by_domain.get(rule.target_domain)
                queue = domain_meta.queue if domain_meta is not None else schema.default_queue
                return RoutedTicket(
                    subject=f"[{rule.default_sla}] {_alert_subject_prefix(alert_code)}: {alert_code}",
                    priority=rule.default_sla,
                    domain=rule.target_domain,
                    assigned_steward=rule.steward_role,
                    steward_title=_resolve_steward_title_from_schema(rule.steward_role, schema),
                    queue=queue,
                    dual_control_required=rule.dual_control_required,
                    runbook=rule.auto_attach_runbook,
                    details=details,
                )

    eff_steward = str(fallback_steward or "").strip() or "admin"
    eff_queue = _resolve_queue_from_schema(eff_steward, schema)
    return RoutedTicket(
        subject=f"[P2_Urgent] Unclassified Pipeline Alert: {alert_code}",
        priority="P2_Urgent",
        domain="Platform_Administration",
        assigned_steward=eff_steward,
        steward_title=_resolve_steward_title_from_schema(eff_steward, schema),
        queue=eff_queue,
        dual_control_required=False,
        runbook="FAQ-Census-vs-Live-Data.md",
        details=details,
    )
