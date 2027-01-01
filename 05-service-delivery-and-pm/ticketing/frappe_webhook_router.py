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
    """Load declarative Frappe Helpdesk intake and routing configuration (with blueprint overlay)."""
    return load_intake_schema(path).model_dump()


def _alert_subject_prefix(alert_code: str) -> str:
    """Select category-appropriate Frappe ticket subject prefix for an alert code.

    Args:
        alert_code: Normalized uppercase alert rule identifier.

    Returns:
        Human-readable subject prefix matching Dagster, ML drift, or quarantine alerts.
    """
    # Classify Dagster failures, ML drift alerts, and general quarantine rules.
    if alert_code.startswith("JOB_FAILURE_") or alert_code == "DAGSTER_JOB_FAILURE":
        return "Dagster Job Failure"
    # Use ML Drift Alert prefix for model-drift notifications; default to quarantine.
    if alert_code.startswith("ML_"):
        return "ML Drift Alert"
    return "Automated Quarantine Alert"


def _resolve_steward_title_from_schema(role_code: str, schema: IntakeSchemasConfig) -> str:
    """Resolve human-readable steward title from an already-validated ``IntakeSchemasConfig``.

    Args:
        role_code: Internal steward role identifier.
        schema: Validated intake schema configuration instance.

    Returns:
        Configured institutional steward title or normalized fallback string.
    """
    # Return default admin label when empty, otherwise look up configured domain metadata.
    cleaned = str(role_code or "").strip()
    if not cleaned:
        return "Platform Admin"
    # Scan domain routing rules for matching steward_role metadata.
    for meta in schema.steward_routing_by_domain.values():
        if meta.steward_role.strip() == cleaned and meta.steward_title.strip():
            return meta.steward_title.strip()
    return cleaned.replace("_", " ").strip()


def _resolve_queue_from_schema(steward_role: str, schema: IntakeSchemasConfig) -> str:
    """Resolve ITSM agent queue slug from an already-validated ``IntakeSchemasConfig``.

    Args:
        steward_role: Canonical Domain Steward role identifier.
        schema: Validated intake schema configuration instance.

    Returns:
        Matching queue slug, or configured ``default_queue`` / ``"admin"`` fallback.
    """
    # Fall back to configured default_queue when steward role is absent or unmatched.
    cleaned = str(steward_role or "").strip()
    queue = schema.default_queue.strip() or "admin"
    if cleaned:
        # Match steward_role across steward_routing_by_domain entries.
        for meta in schema.steward_routing_by_domain.values():
            if meta.steward_role.strip() == cleaned and meta.queue.strip():
                return meta.queue.strip()
    return queue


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
    # Validate explicit config once or load canonical intake_schemas.yaml contract.
    schema = IntakeSchemasConfig.model_validate(config) if config is not None else load_intake_schema()
    return _resolve_steward_title_from_schema(cleaned, schema)


def resolve_queue_for_steward(steward_role: str, config: dict[str, object] | None = None) -> str:
    """Resolve the ITSM agent queue for a Domain Steward declaratively from `intake_schemas.yaml`.

    Args:
        steward_role: Canonical Domain Steward role identifier (e.g., `University_Registrar`).
        config: Optional pre-loaded `intake_schemas.yaml` dictionary.

    Returns:
        Matching ITSM queue slug, defaulting to configured `default_queue` or `"admin"`.
    """
    try:
        schema = IntakeSchemasConfig.model_validate(config) if config is not None else load_intake_schema()
        return _resolve_queue_from_schema(steward_role, schema)
    except (OSError, ValueError):
        return "admin"


def build_quarantine_table_alert_map(config: dict[str, object] | None = None) -> dict[str, str]:
    """Build a lowercase ``quarantine_table -> alert_code`` lookup from ``intake_schemas.yaml``.

    Args:
        config: Optional pre-loaded ``intake_schemas.yaml`` dictionary.

    Returns:
        Mapping from lowercase quarantine table name to canonical alert rule code.
    """
    # Validate schema and index non-empty quarantine_table -> alert_code pairs.
    schema = IntakeSchemasConfig.model_validate(config) if config is not None else load_intake_schema()
    # Map non-empty lowercase quarantine table names to their canonical alert codes.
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
    """Map a Dagster quarantine or failure event to the owning Domain Steward ticket.

    Args:
        alert_code: Canonical quarantine alert identifier (e.g.
            ``"UNMAPPED_PROGRAM_CODE"`` or ``"UNMAPPED_FUND_CODE"``).
        details: Diagnostic message attached to the Frappe ticket description.
        config: Optional parsed ``intake_schemas.yaml`` dictionary.
        fallback_steward: Optional domain steward fallback when no rule matches.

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
    schema = IntakeSchemasConfig.model_validate(config) if config is not None else load_intake_schema()

    # Check exact JOB_FAILURE_<NAME> rule first, then fall back to generic DAGSTER_JOB_FAILURE.
    candidate_codes = [alert_code]
    if alert_code.startswith("JOB_FAILURE_") and "DAGSTER_JOB_FAILURE" not in candidate_codes:
        candidate_codes.append("DAGSTER_JOB_FAILURE")

    # Resolve matching webhook rule and owning Domain Steward queue from schema.
    for target_code in candidate_codes:
        for rule in schema.quarantine_webhook_routing:
            # Match first explicit or generic Dagster failure rule in priority order.
            if rule.alert_code == target_code:
                domain_meta = schema.steward_routing_by_domain.get(rule.target_domain)
                queue = domain_meta.queue if domain_meta is not None else schema.default_queue
                # Return routed steward ticket payload with SLA, runbook, and dual-control metadata.
                return RoutedTicket(
                    subject=f"[{rule.default_sla}] {_alert_subject_prefix(alert_code)}: {alert_code}",
                    priority=rule.default_sla,
                    domain=rule.target_domain,
                    # Attach resolved steward title, queue, dual-control flag, and runbook.
                    assigned_steward=rule.steward_role,
                    steward_title=_resolve_steward_title_from_schema(rule.steward_role, schema),
                    # Attach queue, dual-control requirement, runbook, and diagnostic details.
                    queue=queue,
                    dual_control_required=rule.dual_control_required,
                    # Attach target SOP runbook filename and diagnostic details.
                    runbook=rule.auto_attach_runbook,
                    details=details,
                )

    # Fall back to caller-supplied Domain Steward or platform admin queue on unmatched codes.
    eff_steward = str(fallback_steward or "").strip() or "admin"
    eff_queue = _resolve_queue_from_schema(eff_steward, schema)
    return RoutedTicket(
        # Label unclassified alert at P2_Urgent SLA and attach canonical Census FAQ runbook.
        subject=f"[P2_Urgent] Unclassified Pipeline Alert: {alert_code}",
        priority="P2_Urgent",
        # Assign unmatched pipeline alerts to Platform_Administration and resolved steward title.
        domain="Platform_Administration",
        assigned_steward=eff_steward,
        steward_title=_resolve_steward_title_from_schema(eff_steward, schema),
        # Route unmatched alerts through the resolved fallback steward queue.
        queue=eff_queue,
        # Disable dual-control requirement on generic unclassified fallback tickets.
        dual_control_required=False,
        # Attach Census vs. Live Data runbook and diagnostic details on fallback tickets.
        runbook="FAQ-Census-vs-Live-Data.md",
        details=details,
    )
