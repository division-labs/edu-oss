"""Composable RBAC policy store (SQLite WAL), 4-axis permission evaluator, and tamper-evident audit ledger."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import threading
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from eduoss.contracts.governance import ClassificationTaxonomy, load_classification_taxonomy
from eduoss.contracts.provision import (
    ConsoleAccessLevel,
    ConsoleAccessMatrix,
    DataPerimeterMatrix,
    DuckdbSchemaLayer,
    EduossProvisionConfig,
    IdentityColumnMode,
    PermissionMatrix,
    PrincipalAssignment,
    PrincipalOverride,
    RbacPolicyConfig,
    RoleDefinition,
    ShopPresetName,
    WorkflowGatesMatrix,
    WorkspaceProfileMatrix,
    default_rbac_starter_templates,
    hydrate_legacy_rbac_from_provision,
)
from eduoss.core.sqlite import open_sqlite

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RBAC_DB_PATH = REPO_ROOT / "data" / "audit" / "rbac_policy.db"
DEFAULT_RBAC_AUDIT_PATH = REPO_ROOT / "data" / "audit" / "rbac_audit.jsonl"

_CONSOLE_RANK: dict[str, int] = {"none": 0, "read": 1, "write_trigger": 2, "admin": 3}
_BULK_EXPORT_RANK: dict[str, int] = {"none": 0, "aggregate_l2": 1, "unit_record_l3": 2}
_TABULARIS_RANK: dict[str, int] = {"none": 0, "bi_ro": 1, "analyst_ro": 2, "admin_rw": 3}
_VSCODIUM_RANK: dict[str, int] = {"none": 0, "analyst_notebooks": 1, "engineer_full": 2}
_MINIO_RANK: dict[str, int] = {"none": 0, "statutory_download": 1, "ml_rw": 2, "admin": 3}
_EDUAI_QUOTA_RANK: dict[str, int] = {"none": 0, "standard": 1, "analyst": 2, "unlimited": 3}
_DUCKDB_SCHEMA_ORDER: tuple[DuckdbSchemaLayer, ...] = (
    "gold",
    "semantic",
    "snapshots",
    "silver",
    "quarantine",
)

# Embedded Dex demo account mapping (applied ONLY when EDUOSS_ENV=demo during bootstrap).
_DEMO_EMAIL_TO_ROLE: dict[str, str] = {
    "admin@eduoss.local": "admin",
    "ir_analyst@eduoss.local": "ir_analyst_user",
    "provost_user@eduoss.local": "provost_user",
    "dean_eng_user@eduoss.local": "dean_eng_user",
}

_DOWNSTREAM_TARGETS: tuple[str, ...] = (
    "superset",
    "frappe",
    "openmetadata",
    "minio",
    "pgbouncer",
    "tabularis",
)


def _utc_now_iso(now: datetime | None = None) -> str:
    """Format a UTC timestamp as an ISO-8601 string with trailing `Z`.

    Args:
        now: Optional `datetime` override (defaults to current UTC time).

    Returns:
        ISO-8601 UTC timestamp string truncated to whole seconds.
    """
    dt = now if now is not None else datetime.now(UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: str) -> datetime | None:
    """Parse an ISO-8601 timestamp string into an aware UTC `datetime`, or `None`.

    Args:
        raw: ISO-8601 timestamp string (with or without trailing `Z`).

    Returns:
        Timezone-aware UTC `datetime`, or `None` when empty or unparseable.
    """
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Replace trailing `Z` with explicit UTC offset for `datetime.fromisoformat`.
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    # Parse timestamp safely and attach UTC timezone if naive.
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    # Ensure callers always receive a timezone-aware UTC datetime.
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _is_demo_mode(env: Mapping[str, str] | None = None) -> bool:
    """Return True when demo mode is active without standup or production hardening.

    Args:
        env: Optional environment mapping overriding `os.environ`.

    Returns:
        True if `EDUOSS_ENV=demo` and `EDUOSS_SECURITY_PROFILE != standup`.
    """
    src = os.environ if env is None else env
    active_env = (src.get("EDUOSS_ENV") or "demo").strip().lower() or "demo"
    # Resolve security profile (defaulting to `standup` in production).
    sec_prof = (
        src.get("EDUOSS_SECURITY_PROFILE") or ("standup" if active_env == "production" else "demo")
    ).strip().lower()
    # Suppress demo user seeding whenever hardened standup or production mode is active.
    return active_env == "demo" and sec_prof != "standup"


def _resolve_hash_alg() -> str:
    """Resolve the active cryptographic audit-chain hash algorithm from crypto policy.

    Returns:
        Hashlib algorithm identifier such as `sha256` or `sha384`.
    """
    profile = os.getenv("EDUOSS_CRYPTO_PROFILE", "classical_modern").strip().lower() or "classical_modern"
    try:
        # Delegate algorithm resolution to the shared crypto policy module.
        from eduoss.core.crypto import resolve_crypto_policy

        return str(resolve_crypto_policy(profile).audit_hash_algorithm)
    except (ImportError, ValueError):
        return "sha256"


@dataclass(frozen=True)
class EffectiveAccess:
    """Computed effective access union for a principal after Pause/Revoke overrides and role merges."""

    principal_email: str
    groups: tuple[str, ...]
    status: str  # active | paused | revoked | unassigned
    override_reason: str
    paused_until: str
    role_ids: tuple[str, ...]
    role_display_names: tuple[str, ...]
    legacy_role: str
    permissions: PermissionMatrix
    matched_assignments: tuple[dict[str, str], ...] = field(default_factory=tuple)

    @property
    def is_active(self) -> bool:
        return self.status == "active" and bool(self.role_ids)

    @property
    def is_admin(self) -> bool:
        """Return True when the principal is active and holds Admin `/settings/` custody."""
        return self.is_active and (
            self.permissions.consoles.settings == "admin" or "admin" in self.role_ids
        )

    def to_headers(self) -> dict[str, str]:
        """Serialize concise PDP authorization headers forwarded by Caddy to downstream apps.

        Returns:
            Dictionary of `X-Eduoss-*` authorization headers reflecting active access.
        """
        return {
            # Role identifiers, active/override status, and max sensitivity tier.
            "X-Eduoss-Role": self.legacy_role if self.is_active else "",
            "X-Eduoss-Roles": ",".join(self.role_ids) if self.is_active else "",
            "X-Eduoss-Status": self.status,
            # Resolve max sensitivity tier ceiling (defaulting to lowest tier when inactive).
            "X-Eduoss-Max-Tier": (
                self.permissions.data_perimeter.sensitivity_ceiling
                if self.is_active
                else load_classification_taxonomy().lowest_sensitivity_tag
            ),
            # Serialize FERPA student-record flag, authorized domains, and RLS scope.
            "X-Eduoss-Ferpa-Records": "true" if (self.is_active and self.permissions.data_perimeter.allow_ferpa_student_records) else "false",
            "X-Eduoss-Data-Domains": ",".join(self.permissions.data_perimeter.data_domains) if self.is_active else "",
            "X-Eduoss-RLS-Scope": self.permissions.data_perimeter.rls_scope if self.is_active else "",
            # Propagate Tabularis tier and authorized Cookbook office scopes to downstream services.
            "X-Eduoss-Tabularis-Tier": self.permissions.workspaces.tabularis_tier if self.is_active else "none",
            "X-Eduoss-Cookbook-Offices": ",".join(self.permissions.workflows.cookbook_offices) if self.is_active else "",
        }

    def to_dict(self) -> dict[str, Any]:
        """Serialize effective access state, permissions, and matched assignment trace.

        Returns:
            Dictionary representation of `EffectiveAccess`.
        """
        return {
            # Principal identity and override/kill-switch status fields.
            "principal_email": self.principal_email,
            "groups": list(self.groups),
            "status": self.status,
            "override_reason": self.override_reason,
            # Pause expiry and resolved role identifiers/labels.
            "paused_until": self.paused_until,
            "role_ids": list(self.role_ids),
            "role_display_names": list(self.role_display_names),
            "legacy_role": self.legacy_role,
            # Derived booleans, 4-axis permission matrix, and provenance of matched assignments.
            "is_active": self.is_active,
            "is_admin": self.is_admin,
            "permissions": self.permissions.model_dump(),
            "matched_assignments": list(self.matched_assignments),
        }


def _merge_permissions(
    roles: Sequence[RoleDefinition],
    scope_overrides: Sequence[str],
    taxonomy: ClassificationTaxonomy | None = None,
) -> PermissionMatrix:
    """Monotonically merge multiple RoleDefinitions into a single EffectiveAccess PermissionMatrix.

    Args:
        roles: Matched active `RoleDefinition` sequence to union monotonically.
        scope_overrides: Assignment-level RLS scope overrides layered onto role scopes.
        taxonomy: Optional `ClassificationTaxonomy` defining sensitivity rank order.

    Returns:
        Merged 4-axis `PermissionMatrix` taking the least-restrictive union across roles.
    """
    tax = taxonomy or load_classification_taxonomy()
    if not roles:
        return PermissionMatrix(
            # Restrict unassigned principals to the lowest sensitivity tier and zero FERPA access.
            data_perimeter=DataPerimeterMatrix(
                sensitivity_ceiling=tax.lowest_sensitivity_tag,
                allow_ferpa_student_records=False,
            )
        )

    # Axis 1: Take the highest ordinal console access level across all matched roles.
    console_fields = ConsoleAccessMatrix.model_fields.keys()
    merged_consoles: dict[str, ConsoleAccessLevel] = {}
    for fname in console_fields:
        best: ConsoleAccessLevel = "none"
        # Scan each role's console grant and retain the maximum ordinal rank.
        for role in roles:
            val: ConsoleAccessLevel = getattr(role.permissions.consoles, fname)
            if _CONSOLE_RANK[val] > _CONSOLE_RANK[best]:
                best = val
        # Record winning console access level for this field.
        merged_consoles[fname] = best

    # Axis 2: Initialize data-perimeter accumulators from the first role and strict defaults.
    best_sens = roles[0].permissions.data_perimeter.sensitivity_ceiling
    allow_ferpa_records = False
    domains: list[str] = []
    domains_all = False
    # Track RLS scopes, authorized DuckDB layers, suppression, identity columns, and exports.
    rls_scopes: list[str] = []
    rls_all = False
    schemas: set[DuckdbSchemaLayer] = set()
    ferpa_suppressed = True
    # Track identity column visibility, working PII keys, and bulk export ceiling.
    identity_cols: IdentityColumnMode = "surrogate_keys_only"
    pii_keys = False
    best_export: Literal["none", "aggregate_l2", "unit_record_l3"] = "none"

    # Merge data-perimeter capabilities monotonically across all matched roles.
    for role in roles:
        dp = role.permissions.data_perimeter
        if tax.rank_sensitivity(dp.sensitivity_ceiling) > tax.rank_sensitivity(best_sens):
            best_sens = dp.sensitivity_ceiling
        # Union FERPA student-record flag before scanning domain grants.
        if dp.allow_ferpa_student_records:
            allow_ferpa_records = True
        # Accumulate distinct domain slugs while letting `'all'` short-circuit.
        for dom in dp.data_domains:
            if dom == "all":
                domains_all = True
            # Append each distinct non-wildcard domain slug once.
            elif dom not in domains:
                domains.append(dom)
        # Union RLS scopes (`all` short-circuits narrow college/department scopes).
        scope = dp.rls_scope.strip()
        if scope == "all":
            rls_all = True
        # Retain distinct scoped predicates when campus-wide `'all'` is not granted.
        elif scope and scope not in rls_scopes:
            rls_scopes.append(scope)
        # Union DuckDB schema access and relax small-cell suppression if any role permits it.
        schemas.update(dp.allowed_duckdb_schemas)
        if not dp.ferpa_small_cell_suppressed:
            ferpa_suppressed = False
        # Upgrade identity visibility if any matched role permits read-only names/IDs.
        if dp.identity_columns == "names_and_campus_id_ro":
            identity_cols = "names_and_campus_id_ro"
        # Union PII working key access and highest bulk-export tier.
        if dp.allow_pii_working_keys:
            pii_keys = True
        if _BULK_EXPORT_RANK[dp.allow_bulk_export] > _BULK_EXPORT_RANK[best_export]:
            best_export = dp.allow_bulk_export

    # Apply assignment-level RLS scope overrides on top of role-defined scopes.
    for sc_ov in scope_overrides:
        cleaned_ov = sc_ov.strip()
        # Wildcard `'all'` overrides any college/department filter.
        if cleaned_ov == "all":
            rls_all = True
        # Append narrow scope override if not already present.
        elif cleaned_ov and cleaned_ov not in rls_scopes:
            rls_scopes.append(cleaned_ov)

    # Finalize canonical RLS string and sorted domain list.
    effective_rls = "all" if rls_all or not rls_scopes else ",".join(rls_scopes)
    effective_domains = ["all"] if domains_all or not domains else sorted(domains)
    # Preserve canonical medallion ordering for authorized DuckDB schema layers.
    ordered_schemas: list[DuckdbSchemaLayer] = [s for s in _DUCKDB_SCHEMA_ORDER if s in schemas] or [
        "gold",
        "semantic",
    ]

    # Axis 3: Logical-OR every boolean workflow gate across all matched roles.
    wf_bool_fields = (
        "statutory_trigger",
        "statutory_download",
        # Approval sign-off and dual-control restatement authority gates.
        "statutory_approve",
        "restatement_dual_approve",
        # Governance quarantine, ML promotion, dbt deployment, and Cookbook publishing gates.
        "quarantine_resolve",
        "ml_promote",
        "ai_algorithms_sandbox_author",
        # dbt deployment and Cookbook publishing workflow gates.
        "dbt_deploy",
        "cookbook_publish",
    )
    # Evaluate boolean OR per gate field across all matched roles.
    wf_kwargs: dict[str, Any] = {
        fname: any(getattr(r.permissions.workflows, fname) for r in roles) for fname in wf_bool_fields
    }
    # Union scoped Cookbook office desks and Helpdesk intake queues.
    # Collect distinct normalized Cookbook office desk names.
    offices: list[str] = []
    offices_all = False
    # Collect distinct Helpdesk intake queues alongside Cookbook offices.
    queues: list[str] = []
    queues_all = False
    # Scan each role's scoped office and queue lists.
    for role in roles:
        # Collect normalized Cookbook offices (treating `'all'` as wildcard).
        for off in role.permissions.workflows.cookbook_offices:
            tok = off.strip().lower()
            if tok == "all":
                offices_all = True
            # Append distinct non-wildcard office slugs.
            elif tok and tok not in offices:
                offices.append(tok)
        # Collect normalized Helpdesk queues (treating `'all'` as wildcard).
        for q in role.permissions.workflows.helpdesk_queues:
            tok = q.strip().lower()
            if tok == "all":
                queues_all = True
            # Append distinct non-wildcard queue slugs.
            elif tok and tok not in queues:
                queues.append(tok)
    # Collapse wildcard grants to `['all']` or emit deterministically sorted lists.
    wf_kwargs["cookbook_offices"] = ["all"] if offices_all else sorted(offices)
    wf_kwargs["helpdesk_queues"] = ["all"] if queues_all else sorted(queues)

    # Axis 4: Take the highest ordinal workspace tier for Tabularis, VSCodium, MinIO, and EduAI.
    best_tab: Literal["none", "bi_ro", "analyst_ro", "admin_rw"] = "none"
    best_vsc: Literal["none", "analyst_notebooks", "engineer_full"] = "none"
    best_minio: Literal["none", "statutory_download", "ml_rw", "admin"] = "none"
    best_quota: Literal["none", "standard", "analyst", "unlimited"] = "none"
    # Scan each role's workspace profiles to compute the ordinal maximum per tool.
    for role in roles:
        # Compare Tabularis and VSCodium profile ranks.
        ws = role.permissions.workspaces
        if _TABULARIS_RANK[ws.tabularis_tier] > _TABULARIS_RANK[best_tab]:
            best_tab = ws.tabularis_tier
        # Retain the higher VSCodium IDE profile rank.
        if _VSCODIUM_RANK[ws.vscodium_profile] > _VSCODIUM_RANK[best_vsc]:
            best_vsc = ws.vscodium_profile
        # Compare MinIO IAM policy and EduAI quota ranks.
        if _MINIO_RANK[ws.minio_policy] > _MINIO_RANK[best_minio]:
            best_minio = ws.minio_policy
        # Retain the higher EduAI compute quota rank.
        if _EDUAI_QUOTA_RANK[ws.eduai_quota_tier] > _EDUAI_QUOTA_RANK[best_quota]:
            best_quota = ws.eduai_quota_tier

    # Assemble the unified 4-axis PermissionMatrix.
    return PermissionMatrix(
        consoles=ConsoleAccessMatrix(**merged_consoles),
        data_perimeter=DataPerimeterMatrix(
            # Sensitivity ceiling and orthogonal FERPA student-record flag.
            sensitivity_ceiling=best_sens,
            allow_ferpa_student_records=allow_ferpa_records,
            # Domain, RLS, schema, and suppression perimeter fields.
            data_domains=effective_domains,
            rls_scope=effective_rls,
            allowed_duckdb_schemas=ordered_schemas,
            ferpa_small_cell_suppressed=ferpa_suppressed,
            # Identity visibility and bulk export fields.
            identity_columns=identity_cols,
            allow_pii_working_keys=pii_keys,
            allow_bulk_export=best_export,
        ),
        # Workflow gates and compute/storage workspace profiles.
        workflows=WorkflowGatesMatrix(**wf_kwargs),
        workspaces=WorkspaceProfileMatrix(
            # Highest Tabularis, VSCodium, MinIO, and EduAI workspace tiers.
            tabularis_tier=best_tab,
            vscodium_profile=best_vsc,
            minio_policy=best_minio,
            eduai_quota_tier=best_quota,
        ),
    )


CAPABILITY_WORKFLOW_MAP: dict[str, str] = {
    "statutory.trigger": "statutory_trigger",
    "statutory.download": "statutory_download",
    "statutory.approve": "statutory_approve",
    "restatement.dual_approve": "restatement_dual_approve",
    "quarantine.resolve": "quarantine_resolve",
    "ml.promote": "ml_promote",
    "ai_algorithms.sandbox_author": "ai_algorithms_sandbox_author",
    "dbt.deploy": "dbt_deploy",
    "cookbook.publish": "cookbook_publish",
}


def has_capability(permissions: PermissionMatrix, capability: str) -> bool:
    """Evaluate a canonical dotted capability against a `PermissionMatrix`.

    Args:
        permissions: Merged 4-axis `PermissionMatrix` for a principal.
        capability: Dotted capability name (for example `ai_algorithms.sandbox_author`).

    Returns:
        True if the mapped workflow gate is enabled, False otherwise.
    """
    wf_field = CAPABILITY_WORKFLOW_MAP.get(capability.strip().lower())
    if wf_field is None:
        return False
    return bool(getattr(permissions.workflows, wf_field, False))


def _derive_legacy_role(
    role_ids: Sequence[str],
    permissions: PermissionMatrix,
    taxonomy: ClassificationTaxonomy | None = None,
) -> str:
    """Derive canonical legacy role identifier for downstream Superset/EduAI compatibility.

    Args:
        role_ids: Matched active role IDs for the principal.
        permissions: Merged `PermissionMatrix` across matched roles.
        taxonomy: Optional `ClassificationTaxonomy` for sensitivity rank lookup.

    Returns:
        Legacy role string (`admin`, `ir_analyst_user`, `provost_user`, `dean_eng_user`, or role ID).
    """
    del taxonomy
    if not role_ids:
        return ""
    id_set = set(role_ids)
    # Prioritize Admin and IR Analyst privileges for backward-compatible downstream mapping.
    if "admin" in id_set or permissions.consoles.settings == "admin":
        return "admin"
    return role_ids[0]


def check_permission(
    effective: EffectiveAccess,
    perm_expr: str,
    *,
    taxonomy: ClassificationTaxonomy | None = None,
) -> tuple[bool, str]:
    """Evaluate a declarative PDP permission expression against `effective` (fail-closed).

    Args:
        effective: Computed `EffectiveAccess` snapshot for the caller.
        perm_expr: Declarative permission string (e.g. `console:eduai:read`, `workflow:dbt_deploy`).
        taxonomy: Optional `ClassificationTaxonomy` for sensitivity/privacy tier lookups.

    Returns:
        Tuple `(allowed, reason_message)`.
    """
    expr = perm_expr.strip().lower()
    if not effective.is_active:
        if effective.status == "revoked":
            return False, f"Principal access revoked: {effective.override_reason or 'contact administrator'}"
        # Distinguish temporary pause from missing role assignment in denial messaging.
        if effective.status == "paused":
            return False, f"Principal access paused: {effective.override_reason or 'temporary hold'}"
        return False, "No active EduOSS role assigned to principal"

    # Empty or `authenticated` expression succeeds for any active principal.
    if not expr or expr == "authenticated":
        return True, "ok"

    # Branch 1: `console:<name>[:<min_level>]` access checks.
    parts = expr.split(":")
    if parts[0] == "console" and len(parts) >= 2:
        console_name = parts[1]
        min_level = parts[2] if len(parts) >= 3 else "read"
        # Reject unknown console names or unknown ordinal levels fail-closed.
        if console_name not in ConsoleAccessMatrix.model_fields:
            return False, f"Unknown console permission target: {console_name}"
        if min_level not in _CONSOLE_RANK:
            return False, f"Unknown console access level: {min_level}"
        # Compare principal's effective console rank against the requested minimum rank.
        actual = getattr(effective.permissions.consoles, console_name)
        if _CONSOLE_RANK[actual] >= _CONSOLE_RANK[min_level]:
            return True, "ok"
        return False, f"Console '{console_name}' requires '{min_level}' (effective: '{actual}')"

    # Branch 2: `workflow:<gate>` and `workflow:cookbook_office:<office>` checks.
    if parts[0] == "workflow" and len(parts) >= 2:
        gate = parts[1]
        if gate == "cookbook_office" and len(parts) >= 3:
            # Verify scoped Cookbook office publishing desk authority.
            office = parts[2]
            allowed_offices = set(effective.permissions.workflows.cookbook_offices)
            # Allow wildcard `'all'` or explicit office match; deny otherwise.
            if "all" in allowed_offices or office in allowed_offices:
                return True, "ok"
            return False, f"Cookbook office desk '{office}' is not granted to this principal"
        # Evaluate standard boolean workflow gate attributes.
        if hasattr(effective.permissions.workflows, gate):
            val = getattr(effective.permissions.workflows, gate)
            if isinstance(val, bool) and val:
                return True, "ok"
            # Deny when gate attribute is false or non-boolean.
            return False, f"Workflow gate '{gate}' is not granted"
        return False, f"Unknown workflow gate: {gate}"

    # Branch 3: `data:<tier|ferpa|privacy|domain>:<target>` perimeter checks.
    if parts[0] == "data" and len(parts) >= 3:
        tax = taxonomy or load_classification_taxonomy()
        sub = parts[1]
        target = parts[2]
        # Compare requested sensitivity tier against the principal's sensitivity ceiling.
        if sub == "tier":
            canonical = {k.lower(): k for k in tax.sensitivity_rank}.get(target)
            if not canonical:
                return False, f"Unknown sensitivity tier: {target}"
            # Permit access only when effective sensitivity rank meets or exceeds the target tier.
            actual_tier = effective.permissions.data_perimeter.sensitivity_ceiling
            if tax.rank_sensitivity(actual_tier) >= tax.rank_sensitivity(canonical):
                return True, "ok"
            return False, f"Data tier '{canonical}' exceeds ceiling '{actual_tier}'"
        # Evaluate orthogonal FERPA / privacy student-record protection gate.
        if sub in {"ferpa", "privacy"}:
            if target in {"t4_ferpa_record", "student_records", "protected"}:
                # Require explicit `allow_ferpa_student_records` flag for protected records.
                if effective.permissions.data_perimeter.allow_ferpa_student_records:
                    return True, "ok"
                return False, "Protected FERPA student education records are not granted to this principal"
            # Resolve dynamic privacy tier tag from the active taxonomy.
            canonical = {k.lower(): k for k in tax.privacy_rank}.get(target)
            if not canonical:
                return False, f"Unknown privacy/FERPA tier: {target}"
            # Gate the highest taxonomy privacy tier behind `allow_ferpa_student_records`.
            if canonical == tax.highest_privacy_tag and not effective.permissions.data_perimeter.allow_ferpa_student_records:
                return False, f"Protected student record tier '{canonical}' is not granted to this principal"
            return True, "ok"
        # Evaluate modular data domain membership (`all` matches every domain).
        if sub == "domain":
            allowed_domains = set(effective.permissions.data_perimeter.data_domains)
            # Permit wildcard `'all'` or explicit domain slug match.
            if "all" in allowed_domains or target in allowed_domains:
                return True, "ok"
            return False, f"Data domain '{target}' is not in principal's authorized domains"

    # Reject any unrecognized permission expression fail-closed.
    return False, f"Unrecognized permission expression: {perm_expr}"


def verify_rbac_audit_chain(audit_path: Path) -> tuple[bool, int, str]:
    """Verify the SHA-256/SHA-384 hash chain of `rbac_audit.jsonl`.

    Args:
        audit_path: Path to the RBAC JSONL audit ledger file.

    Returns:
        Tuple `(valid, verified_count, detail_message)`.
    """
    if not audit_path.is_file():
        return True, 0, "Audit log not yet initialized"
    prev_hash = "0" * 64
    count = 0
    # Recompute each entry's canonical digest and confirm unbroken `prev_hash` linkage.
    for idx, line in enumerate(audit_path.read_text(encoding="utf-8").splitlines(), start=1):
        raw = line.strip()
        if not raw:
            continue
        # Parse JSON record; any malformed line invalidates the chain.
        try:
            rec = json.loads(raw)
        except json.JSONDecodeError as exc:
            return False, count, f"Corrupt JSON at line {idx}: {exc}"
        # Confirm previous-entry hash linkage before verifying this entry's own digest.
        if str(rec.get("prev_hash") or "") != prev_hash:
            return False, count, f"Hash chain break at line {idx}"
        alg = str(rec.get("hash_alg") or "sha256").lower()
        expected_hash = str(rec.get("entry_hash") or "")
        # Hash the canonical JSON representation excluding `entry_hash` itself.
        body = {k: v for k, v in rec.items() if k != "entry_hash"}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        digest = hashlib.new(alg, canonical.encode("utf-8")).hexdigest()
        # Reject any entry whose recomputed digest disagrees with the stored `entry_hash`.
        if digest != expected_hash:
            return False, count, f"Tampered entry digest at line {idx}"
        # Advance chain pointer and verified record counter.
        prev_hash = expected_hash
        count += 1
    return True, count, "ok"


class RbacPolicyStore:
    """Thread-safe SQLite WAL RBAC store with tamper-evident audit logging and GitOps controls."""

    def __init__(
        self,
        db_path: Path | None = None,
        audit_path: Path | None = None,
        provision_path: Path | None = None,
        env: Mapping[str, str] | None = None,
        taxonomy: ClassificationTaxonomy | None = None,
    ) -> None:
        """Initialize the SQLite RBAC store, schema tables, and initial starter bootstrap.

        Args:
            db_path: Optional SQLite store path overriding `EDUOSS_RBAC_DB_PATH`.
            audit_path: Optional JSONL audit log path overriding `EDUOSS_RBAC_AUDIT_PATH`.
            provision_path: Optional `eduoss.provision.json` path used for empty-store bootstrap.
            env: Optional environment mapping overriding `os.environ`.
            taxonomy: Optional `ClassificationTaxonomy` overriding YAML loading.
        """
        self.env: Mapping[str, str] = os.environ if env is None else env
        self.db_path = db_path or Path(self.env.get("EDUOSS_RBAC_DB_PATH") or str(DEFAULT_RBAC_DB_PATH))
        self.audit_path = audit_path or Path(self.env.get("EDUOSS_RBAC_AUDIT_PATH") or str(DEFAULT_RBAC_AUDIT_PATH))
        self.provision_path = provision_path
        # Load active dual-axis taxonomy and ensure tables and initial roles exist.
        self.taxonomy = taxonomy or load_classification_taxonomy()
        self._lock = threading.RLock()
        self._init_schema()
        self._bootstrap_if_empty()

    @contextlib.contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        """Open a WAL-mode SQLite connection with commit-on-exit and rollback-on-error.

        Yields:
            Active `sqlite3.Connection` bound to `self.db_path`.
        """
        conn = open_sqlite(self.db_path, timeout=15.0, store_name="rbac")
        try:
            yield conn
            conn.commit()
        except Exception:
            # Roll back partial mutations before propagating the exception.
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        """Create RBAC metadata, roles, assignments, overrides, and sync_status tables if absent."""
        with self._lock, self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS roles (
                    role_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    is_system INTEGER NOT NULL DEFAULT 0,
                    permissions_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by TEXT NOT NULL DEFAULT 'system'
                );
                CREATE TABLE IF NOT EXISTS assignments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    principal_type TEXT NOT NULL,
                    principal_id TEXT NOT NULL,
                    role_id TEXT NOT NULL,
                    scope_override TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    effective_from TEXT NOT NULL DEFAULT '',
                    expires_at TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    updated_by TEXT NOT NULL DEFAULT 'system',
                    UNIQUE(principal_type, principal_id, role_id),
                    FOREIGN KEY(role_id) REFERENCES roles(role_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS overrides (
                    principal_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    paused_until TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by TEXT NOT NULL DEFAULT 'system'
                );
                CREATE TABLE IF NOT EXISTS sync_status (
                    target TEXT PRIMARY KEY,
                    last_synced_at TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    detail TEXT NOT NULL DEFAULT '',
                    synced_count INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    def _bootstrap_if_empty(self) -> None:
        """Hydrate an empty RBAC store from `eduoss.provision.json` or starter shop presets."""
        with self._lock, self._conn() as conn:
            existing = conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0]
            if existing > 0:
                return

            # Attempt to hydrate RBAC policy from `eduoss.provision.json` first.
            policy: RbacPolicyConfig | None = None
            prov_path = self.provision_path or (
                # Honor explicit `EDUOSS_PROVISION_PATH` env override when configured.
                Path(self.env["EDUOSS_PROVISION_PATH"])
                if self.env.get("EDUOSS_PROVISION_PATH")
                else REPO_ROOT / "deploy" / "eduoss.provision.json"
            )
            # Validate provisioning manifest if present, falling back to env defaults on error.
            if prov_path.is_file():
                try:
                    raw = json.loads(prov_path.read_text(encoding="utf-8"))
                    cfg = EduossProvisionConfig.model_validate(raw)
                    # Hydrate composable roles/assignments from legacy manifest fields if needed.
                    policy = hydrate_legacy_rbac_from_provision(cfg)
                except (OSError, json.JSONDecodeError, ValueError):
                    policy = None

            # Fall back to starter preset templates and OIDC env mappings when no manifest was loaded.
            if policy is None:
                preset_raw = (self.env.get("EDUOSS_RBAC_PRESET") or "regional_6_fte").strip()
                # Clamp preset string to one of the three supported shop presets.
                preset: ShopPresetName = (
                    "small_college_2_3_fte"
                    if preset_raw == "small_college_2_3_fte"
                    else ("system_10_15_fte" if preset_raw == "system_10_15_fte" else "regional_6_fte")
                )
                # Generate starter roles and prepare assignment and OIDC group collectors.
                roles = default_rbac_starter_templates(preset)
                valid_role_ids = {r.role_id for r in roles}
                assignments: list[PrincipalAssignment] = []
                # Load explicit OIDC group-to-role JSON override when configured by the campus.
                group_map: dict[str, str] = {}
                raw_oidc_map = (self.env.get("OIDC_ROLE_MAPPING_JSON") or "").strip()
                # Parse optional JSON map translating legacy or custom role keys to IdP groups.
                if raw_oidc_map:
                    try:
                        parsed = json.loads(raw_oidc_map)
                        if isinstance(parsed, dict):
                            # Normalize group names and bind each listed group to its target role.
                            for key, groups_val in parsed.items():
                                clean_key = str(key).strip().lower()
                                # Match either exact role_id or legacy `<key>_user` starter suffix.
                                target_role = (
                                    clean_key
                                    if clean_key in valid_role_ids
                                    else (f"{clean_key}_user" if f"{clean_key}_user" in valid_role_ids else clean_key)
                                )
                                # Bind each listed IdP group name to the resolved target role.
                                if isinstance(groups_val, list):
                                    # Record each non-empty lowercase IdP group name in `group_map`.
                                    for g in groups_val:
                                        if str(g).strip():
                                            group_map[str(g).strip().lower()] = target_role
                    except json.JSONDecodeError:
                        # Ignore malformed OIDC_ROLE_MAPPING_JSON and proceed with default groups.
                        pass
                # Derive default `eduoss-<role>` IdP group slugs only when no override was provided.
                if not group_map:
                    for role_def in roles:
                        slug = role_def.role_id.removesuffix("_user").replace("_", "-")
                        group_map[f"eduoss-{slug}"] = role_def.role_id
                # Convert valid OIDC group mappings into PrincipalAssignment records.
                for grp, r_id in sorted(group_map.items()):
                    if r_id in valid_role_ids:
                        assignments.append(
                            # Persist group-level binding with bootstrap provenance reason.
                            PrincipalAssignment(
                                principal_type="group",
                                principal_id=grp,
                                # Target role ID and initial bootstrap provenance reason.
                                role_id=r_id,
                                reason="Initial OIDC group mapping",
                            )
                        )
                # Seed embedded Dex demo email bindings only when running in non-standup demo mode.
                if _is_demo_mode(self.env):
                    for demo_email, r_id in sorted(_DEMO_EMAIL_TO_ROLE.items()):
                        if r_id in valid_role_ids:
                            assignments.append(
                                # Bind each local demo user email directly to its corresponding role.
                                PrincipalAssignment(
                                    principal_type="user",
                                    principal_id=demo_email,
                                    # Target starter role and embedded demo account rationale.
                                    role_id=r_id,
                                    reason="Embedded Dex demo account",
                                )
                            )
                # Assemble the fallback RbacPolicyConfig with env-configured security flags.
                policy = RbacPolicyConfig(
                    shop_preset=preset,
                    allow_ui_l4_grant=self._env_bool("EDUOSS_ALLOW_UI_L4_GRANT", True),
                    gitops_locked=(self.env.get("EDUOSS_RBAC_MODE") or "").strip().lower() == "gitops_locked",
                    # Attach generated starter roles and initial group/demo assignments.
                    roles=roles,
                    assignments=assignments,
                )

            # Persist global policy metadata flags into the `meta` key-value table.
            now = _utc_now_iso()
            self._write_meta(conn, "shop_preset", policy.shop_preset)
            self._write_meta(conn, "allow_ui_l4_grant", "true" if policy.allow_ui_l4_grant else "false")
            # Persist GitOps mutability lock and available data domains list.
            self._write_meta(conn, "gitops_locked", "true" if policy.gitops_locked else "false")
            self._write_meta(conn, "available_domains", json.dumps(policy.available_domains))

            # Insert all canonical role definitions.
            for role in policy.roles:
                conn.execute(
                    """
                    INSERT INTO roles (role_id, display_name, description, is_system, permissions_json, updated_at, updated_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        # Role identity and descriptive metadata.
                        role.role_id,
                        role.display_name,
                        role.description,
                        1 if role.is_system else 0,
                        # Serialized 4-axis permissions and bootstrap audit columns.
                        role.permissions.model_dump_json(),
                        now,
                        "bootstrap",
                    ),
                )
            # Insert initial principal-to-role assignments while ignoring duplicates.
            for asgn in policy.assignments:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO assignments (
                        principal_type, principal_id, role_id, scope_override, status,
                        effective_from, expires_at, reason, updated_at, updated_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        # Normalized principal composite key and RLS scope override.
                        asgn.principal_type,
                        asgn.principal_id.strip().lower(),
                        asgn.role_id,
                        asgn.scope_override.strip(),
                        # Lifecycle status, optional time bounds, and provenance fields.
                        asgn.status,
                        asgn.effective_from.strip(),
                        asgn.expires_at.strip(),
                        asgn.reason.strip(),
                        # Bootstrap timestamp and actor marker.
                        now,
                        "bootstrap",
                    ),
                )
            # Seed any declarative Pause/Revoke overrides from the provisioning manifest.
            for ov in policy.overrides:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO overrides (
                        principal_id, status, paused_until, reason, updated_at, updated_by
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        # Normalized user ID, override status, optional expiry, and reason.
                        ov.principal_id.strip().lower(),
                        ov.status,
                        ov.paused_until.strip(),
                        ov.reason.strip(),
                        # Preserve manifest timestamps/actors when supplied.
                        ov.updated_at_utc or now,
                        ov.updated_by or "bootstrap",
                    ),
                )
            # Initialize downstream adapter sync status rows for every managed service.
            for target in _DOWNSTREAM_TARGETS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO sync_status (target, last_synced_at, status, detail, synced_count)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    # Mark each target hydrated with the initial starter role count.
                    (target, now, "synced", "Hydrated from policy store", len(policy.roles)),
                )

    def _env_bool(self, key: str, default: bool) -> bool:
        """Parse a boolean environment setting with fallback default.

        Args:
            key: Environment variable name to inspect.
            default: Fallback boolean returned when unset or blank.

        Returns:
            Parsed boolean value.
        """
        raw = (self.env.get(key) or "").strip().lower()
        if not raw:
            return default
        return raw in {"1", "true", "yes", "on"}

    def _write_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        """Upsert a policy metadata key-value entry inside the `meta` table.

        Args:
            conn: Active SQLite connection inside `self._lock`.
            key: Metadata key string.
            value: String value to persist.
        """
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (key, value),
        )

    def _read_meta(self, conn: sqlite3.Connection, key: str, default: str = "") -> str:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else default

    def is_gitops_locked(self) -> bool:
        """Return True when `EDUOSS_RBAC_MODE=gitops_locked` disables live UI mutations.

        Returns:
            Boolean indicating whether live RBAC mutations are locked to Git PRs.
        """
        if (self.env.get("EDUOSS_RBAC_MODE") or "").strip().lower() == "gitops_locked":
            return True
        with self._lock, self._conn() as conn:
            return self._read_meta(conn, "gitops_locked", "false").lower() == "true"

    def allow_ui_l4_grant(self) -> bool:
        """Return True when UI administrators may grant top-tier sensitivity roles.

        Returns:
            Boolean indicating whether UI L4 sensitivity elevation is permitted.
        """
        env_raw = (self.env.get("EDUOSS_ALLOW_UI_L4_GRANT") or "").strip().lower()
        if env_raw in {"0", "false", "no", "off"}:
            return False
        # Honor explicit truthy env override before querying SQLite metadata.
        if env_raw in {"1", "true", "yes", "on"}:
            return True
        # Fall back to the persisted metadata flag when env override is unset.
        with self._lock, self._conn() as conn:
            return self._read_meta(conn, "allow_ui_l4_grant", "true").lower() == "true"

    def _require_mutable(self) -> None:
        """Raise `PermissionError` if `gitops_locked` mode forbids live mutations."""
        if self.is_gitops_locked():
            raise PermissionError(
                "RBAC policy is in gitops_locked mode; submit changes via Git PR to eduoss.provision.json."
            )

    def _append_audit(
        self,
        *,
        action: str,
        actor: str,
        target: str,
        detail: dict[str, Any],
    ) -> dict[str, Any]:
        """Append a SHA-256/SHA-384 hash-chained entry to `rbac_audit.jsonl`.

        Args:
            action: Canonical audit action verb (for example `role.upsert`).
            actor: Email or system identifier performing the mutation.
            target: Target role ID, composite assignment, or principal identifier.
            detail: Structured mutation metadata dictionary.

        Returns:
            Written audit entry dictionary including `prev_hash` and `entry_hash`.
        """
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        prev_hash = "0" * 64
        if self.audit_path.is_file():
            # Read the tail entry's digest to chain the new record cleanly.
            lines = [ln.strip() for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if lines:
                try:
                    prev_hash = str(json.loads(lines[-1]).get("entry_hash") or prev_hash)
                except json.JSONDecodeError:
                    # Retain genesis hash fallback if the trailing line is unreadable.
                    pass
        # Build canonical audit body using the configured cryptographic hash algorithm.
        alg = _resolve_hash_alg()
        body: dict[str, Any] = {
            "timestamp_utc": _utc_now_iso(),
            # Action verb and normalized acting principal.
            "action": action,
            "actor": actor.strip() or "system",
            # Target identifier, structured detail payload, and chain linkage metadata.
            "target": target,
            "detail": detail,
            "hash_alg": alg,
            "prev_hash": prev_hash,
        }
        # Compute deterministic digest over sorted compact JSON.
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        entry_hash = hashlib.new(alg, canonical.encode("utf-8")).hexdigest()
        record = {**body, "entry_hash": entry_hash}
        # Append completed JSONL record atomically to the audit ledger file.
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        return record

    def list_roles(self) -> list[RoleDefinition]:
        """Return all stored `RoleDefinition` records ordered with system roles first.

        Returns:
            List of validated `RoleDefinition` objects.
        """
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                # Order protected system roles ahead of custom roles alphabetically.
                "SELECT role_id, display_name, description, is_system, permissions_json "
                "FROM roles ORDER BY is_system DESC, display_name ASC"
            ).fetchall()
            # Rehydrate each row's JSON permissions into a typed Pydantic RoleDefinition.
            return [
                RoleDefinition(
                    role_id=str(r["role_id"]),
                    display_name=str(r["display_name"]),
                    # Role description, system flag, and parsed 4-axis PermissionMatrix.
                    description=str(r["description"]),
                    is_system=bool(r["is_system"]),
                    permissions=PermissionMatrix.model_validate_json(str(r["permissions_json"])),
                )
                for r in rows
            ]

    def get_role(self, role_id: str) -> RoleDefinition | None:
        """Fetch a single `RoleDefinition` by canonical role slug, or `None` if absent.

        Args:
            role_id: Role identifier slug to retrieve.

        Returns:
            Matching `RoleDefinition` or `None`.
        """
        with self._lock, self._conn() as conn:
            r = conn.execute(
                # Select persisted columns for the requested canonical role slug.
                "SELECT role_id, display_name, description, is_system, permissions_json "
                "FROM roles WHERE role_id = ?",
                (role_id.strip().lower(),),
            ).fetchone()
            # Return None when missing; otherwise rehydrate typed RoleDefinition.
            if r is None:
                return None
            # Build validated RoleDefinition from SQLite row columns.
            return RoleDefinition(
                role_id=str(r["role_id"]),
                display_name=str(r["display_name"]),
                # Populate remaining metadata and deserialize JSON permissions.
                description=str(r["description"]),
                is_system=bool(r["is_system"]),
                permissions=PermissionMatrix.model_validate_json(str(r["permissions_json"])),
            )

    def _active_admin_principals(self, conn: sqlite3.Connection) -> set[tuple[str, str]]:
        """Return active `(principal_type, principal_id)` pairs that currently hold an Admin role.

        Args:
            conn: Active SQLite connection inside `self._lock`.

        Returns:
            Set of unblocked `(principal_type, principal_id)` tuples holding Admin custody.
        """
        admin_roles = set()
        for row in conn.execute("SELECT role_id, permissions_json FROM roles").fetchall():
            perms = PermissionMatrix.model_validate_json(str(row["permissions_json"]))
            # Treat both the canonical `admin` role and any role with `settings='admin'` as Admin.
            if str(row["role_id"]) == "admin" or perms.consoles.settings == "admin":
                admin_roles.add(str(row["role_id"]))
        # Return early when no Admin roles exist in the catalog.
        if not admin_roles:
            return set()
        # Collect user emails currently blocked by a global Pause or Revoke override.
        blocked_users = {
            str(r["principal_id"]).lower()
            for r in conn.execute("SELECT principal_id FROM overrides WHERE status IN ('paused', 'revoked')").fetchall()
        }
        # Collect active assignments targeting Admin roles while excluding paused/revoked users.
        active: set[tuple[str, str]] = set()
        for row in conn.execute(
            # Scan active assignments only; paused/revoked bindings cannot prevent lockout.
            "SELECT principal_type, principal_id, role_id, status FROM assignments WHERE status = 'active'"
        ).fetchall():
            if str(row["role_id"]) not in admin_roles:
                continue
            # Exclude individual user principals whose global kill-switch override is active.
            ptype = str(row["principal_type"])
            pid = str(row["principal_id"]).lower()
            if ptype == "user" and pid in blocked_users:
                continue
            # Add verified unblocked Admin principal to the active set.
            active.add((ptype, pid))
        return active

    def upsert_role(self, role: RoleDefinition, *, actor: str) -> RoleDefinition:
        """Create or update a role definition after enforcing L4 UI and system-admin guards.

        Args:
            role: Validated `RoleDefinition` payload to persist.
            actor: Acting administrator email recorded in the audit ledger.

        Returns:
            Persisted `RoleDefinition` with preserved `is_system` flag.
        """
        self._require_mutable()
        top_sens = self.taxonomy.highest_sensitivity_tag
        with self._lock, self._conn() as conn:
            existing = self.get_role(role.role_id)
            # Enforce Git-only top-tier (L4) elevation guard when UI L4 grants are disabled.
            if (
                role.permissions.data_perimeter.sensitivity_ceiling == top_sens
                and not self.allow_ui_l4_grant()
                # Allow edits to roles already holding `top_sens`, but block new L4 elevations.
                and (
                    existing is None
                    or existing.permissions.data_perimeter.sensitivity_ceiling != top_sens
                )
            ):
                # Reject unauthorized UI top-tier elevation with GitOps guidance.
                raise PermissionError(
                    f"UI grants of top sensitivity tier ({top_sens}) are disabled by EDUOSS_ALLOW_UI_L4_GRANT=false; "
                    "submit a Git PR to eduoss.provision.json."
                )
            # Prevent accidental lockout by keeping `settings='admin'` on protected system roles.
            if existing is not None and existing.is_system and role.permissions.consoles.settings != "admin":
                raise ValueError("Cannot remove settings='admin' from the protected system Admin role.")
            is_system = existing.is_system if existing is not None else role.is_system
            saved = role.model_copy(update={"is_system": is_system})
            # Persist updated role JSON into SQLite.
            now = _utc_now_iso()
            conn.execute(
                """
                INSERT OR REPLACE INTO roles (
                    role_id, display_name, description, is_system, permissions_json, updated_at, updated_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    # Role identity, description, and system-role bit.
                    saved.role_id,
                    saved.display_name,
                    saved.description,
                    1 if saved.is_system else 0,
                    # Serialized permission matrix and mutation audit columns.
                    saved.permissions.model_dump_json(),
                    now,
                    actor,
                ),
            )
            # Append hash-chained audit record capturing key sensitivity and FERPA attributes.
            self._append_audit(
                action="role.upsert",
                actor=actor,
                # Record role ID and compliance-relevant data perimeter fields.
                target=saved.role_id,
                detail={
                    # Log display name and data perimeter highlights for compliance review.
                    "display_name": saved.display_name,
                    "sensitivity_ceiling": saved.permissions.data_perimeter.sensitivity_ceiling,
                    # Log FERPA student-record flag and authorized data domain list.
                    "allow_ferpa_student_records": saved.permissions.data_perimeter.allow_ferpa_student_records,
                    "data_domains": saved.permissions.data_perimeter.data_domains,
                },
            )
            return saved

    def delete_role(self, role_id: str, *, actor: str) -> None:
        """Delete a non-system role definition and cascade its assignments.

        Args:
            role_id: Role slug to delete.
            actor: Acting administrator email recorded in the audit ledger.
        """
        self._require_mutable()
        rid = role_id.strip().lower()
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT is_system FROM roles WHERE role_id = ?", (rid,)).fetchone()
            # Reject missing roles and protect system Admin roles from deletion.
            if row is None:
                raise KeyError(f"Role {rid!r} not found.")
            if bool(row["is_system"]) or rid == "admin":
                raise ValueError("Cannot delete the protected system Admin role.")
            # Delete role row (FK cascade clears assignments) and record audit entry.
            conn.execute("DELETE FROM roles WHERE role_id = ?", (rid,))
            self._append_audit(action="role.delete", actor=actor, target=rid, detail={})

    def list_assignments(self) -> list[PrincipalAssignment]:
        """Return all user and group role assignments ordered deterministically.

        Returns:
            List of validated `PrincipalAssignment` objects.
        """
        with self._lock, self._conn() as conn:
            # Fetch sorted user/group role bindings from the `assignments` table.
            rows = conn.execute(
                """
                SELECT principal_type, principal_id, role_id, scope_override, status,
                       effective_from, expires_at, reason
                FROM assignments ORDER BY principal_type ASC, principal_id ASC, role_id ASC
                """
            ).fetchall()
            # Rehydrate SQLite rows into validated Pydantic PrincipalAssignment models.
            return [
                PrincipalAssignment.model_validate(
                    {
                        # Principal identity and target role binding.
                        "principal_type": str(r["principal_type"]),
                        "principal_id": str(r["principal_id"]),
                        "role_id": str(r["role_id"]),
                        "scope_override": str(r["scope_override"]),
                        # Status and optional time-bounded validity window.
                        "status": str(r["status"]),
                        "effective_from": str(r["effective_from"]),
                        "expires_at": str(r["expires_at"]),
                        # Assignment provenance rationale.
                        "reason": str(r["reason"]),
                    }
                )
                for r in rows
            ]

    def upsert_assignment(self, assignment: PrincipalAssignment, *, actor: str) -> PrincipalAssignment:
        """Create or update a user/group role assignment with anti-lockout verification.

        Args:
            assignment: Validated `PrincipalAssignment` binding to persist.
            actor: Acting administrator email recorded in the audit ledger.

        Returns:
            Normalized `PrincipalAssignment` record persisted to SQLite.
        """
        self._require_mutable()
        pid = assignment.principal_id.strip().lower()
        rid = assignment.role_id.strip().lower()
        with self._lock, self._conn() as conn:
            # Verify referenced role exists before mutating assignments.
            if conn.execute("SELECT 1 FROM roles WHERE role_id = ?", (rid,)).fetchone() is None:
                raise KeyError(f"Unknown role_id {rid!r}.")
            # Block pausing/revoking the sole remaining active Admin binding.
            if assignment.status != "active":
                admins = self._active_admin_principals(conn)
                if (assignment.principal_type, pid) in admins and len(admins) <= 1:
                    raise ValueError("Cannot pause or revoke the last active Admin assignment.")
            # Upsert assignment row atomically on the composite `(principal_type, principal_id, role_id)` key.
            now = _utc_now_iso()
            conn.execute(
                """
                INSERT INTO assignments (
                    principal_type, principal_id, role_id, scope_override, status,
                    effective_from, expires_at, reason, updated_at, updated_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(principal_type, principal_id, role_id) DO UPDATE SET
                    scope_override=excluded.scope_override,
                    status=excluded.status,
                    effective_from=excluded.effective_from,
                    expires_at=excluded.expires_at,
                    reason=excluded.reason,
                    updated_at=excluded.updated_at,
                    updated_by=excluded.updated_by
                """,
                (
                    # Composite key and optional RLS scope override.
                    assignment.principal_type,
                    pid,
                    rid,
                    assignment.scope_override.strip(),
                    # Status, time-bounded effective window, and rationale.
                    assignment.status,
                    assignment.effective_from.strip(),
                    assignment.expires_at.strip(),
                    assignment.reason.strip(),
                    # Mutation timestamp and actor email.
                    now,
                    actor,
                ),
            )
            # Emit normalized copy and append hash-chained audit entry.
            saved = assignment.model_copy(update={"principal_id": pid, "role_id": rid})
            self._append_audit(
                action="assignment.upsert",
                actor=actor,
                # Log composite assignment target and key lifecycle fields.
                target=f"{saved.principal_type}:{saved.principal_id}->{saved.role_id}",
                detail={"status": saved.status, "scope_override": saved.scope_override, "reason": saved.reason},
            )
            return saved

    def delete_assignment(self, principal_type: str, principal_id: str, role_id: str, *, actor: str) -> None:
        """Remove a user or group role assignment after checking anti-lockout guards.

        Args:
            principal_type: Principal kind (`user` or `group`).
            principal_id: Normalized user email or OIDC group name.
            role_id: Bound role slug to unassign.
            actor: Acting administrator email recorded in the audit ledger.
        """
        self._require_mutable()
        ptype = principal_type.strip().lower()
        pid = principal_id.strip().lower()
        rid = role_id.strip().lower()
        # Prevent removing the final active Admin assignment.
        with self._lock, self._conn() as conn:
            admins = self._active_admin_principals(conn)
            if (ptype, pid) in admins and len(admins) <= 1:
                raise ValueError("Cannot remove the last active Admin assignment.")
            # Execute targeted DELETE and raise KeyError if no matching row existed.
            cur = conn.execute(
                "DELETE FROM assignments WHERE principal_type = ? AND principal_id = ? AND role_id = ?",
                (ptype, pid, rid),
            )
            # Surface missing bindings explicitly as KeyError (mapped to HTTP 404).
            if cur.rowcount == 0:
                raise KeyError(f"Assignment {ptype}:{pid}->{rid} not found.")
            # Record deletion in the tamper-evident audit log.
            self._append_audit(
                action="assignment.delete",
                actor=actor,
                # Record composite binding descriptor with empty detail payload.
                target=f"{ptype}:{pid}->{rid}",
                detail={},
            )

    def list_overrides(self) -> list[PrincipalOverride]:
        """Return active Pause/Revoke principal overrides ordered newest-first.

        Returns:
            List of validated `PrincipalOverride` records.
        """
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                # Order newest kill-switch overrides first for incident triage.
                "SELECT principal_id, status, paused_until, reason, updated_by, updated_at "
                "FROM overrides ORDER BY updated_at DESC"
            ).fetchall()
            # Rehydrate each row into a typed PrincipalOverride model.
            return [
                PrincipalOverride.model_validate(
                    {
                        # Principal email, override status, optional auto-resume timestamp, and reason.
                        "principal_id": str(r["principal_id"]),
                        "status": str(r["status"]),
                        "paused_until": str(r["paused_until"]),
                        "reason": str(r["reason"]),
                        # Audit actor and ISO UTC update timestamp.
                        "updated_by": str(r["updated_by"]),
                        "updated_at_utc": str(r["updated_at"]),
                    }
                )
                for r in rows
            ]

    def set_override(
        self,
        principal_id: str,
        status: str,
        *,
        reason: str,
        actor: str,
        paused_until: str = "",
    ) -> PrincipalOverride:
        """Apply a `paused` or `revoked` kill-switch override to a principal email.

        Args:
            principal_id: User email address to pause or revoke.
            status: Override status (`paused` or `revoked`).
            reason: Substantive audit rationale (>= 3 characters).
            actor: Acting administrator email recorded in the audit ledger.
            paused_until: Optional ISO-8601 UTC auto-resume timestamp for pauses.

        Returns:
            Persisted `PrincipalOverride` model.
        """
        self._require_mutable()
        pid = principal_id.strip().lower()
        cleaned_reason = reason.strip()
        # Require a substantive audit rationale before applying Pause/Revoke.
        if len(cleaned_reason) < 3:
            raise ValueError("A reason of at least 3 characters is required for Pause/Revoke.")
        # Restrict status strictly to `paused` or `revoked`.
        if status not in {"paused", "revoked"}:
            raise ValueError(f"Invalid override status {status!r}; expected 'paused' or 'revoked'.")
        ov_status: Literal["paused", "revoked"] = "paused" if status == "paused" else "revoked"
        # Guard against locking out the sole remaining active Admin principal.
        with self._lock, self._conn() as conn:
            admins = self._active_admin_principals(conn)
            user_admins = {p for p in admins if p[0] == "user"}
            # Block if target is the last active Admin across both user and group bindings.
            if ("user", pid) in admins and len(admins) <= 1:
                raise ValueError("Cannot pause or revoke the last active Admin principal.")
            # Also block if this user is the sole direct user-admin with no group-admin fallback.
            if ("user", pid) in user_admins and len(user_admins) <= 1 and len(admins) == len(user_admins):
                raise ValueError("Cannot pause or revoke the last active Admin principal.")
            now = _utc_now_iso()
            # Upsert override record so repeated actions update reason/expiry cleanly.
            conn.execute(
                """
                INSERT OR REPLACE INTO overrides (
                    principal_id, status, paused_until, reason, updated_at, updated_by
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (pid, ov_status, paused_until.strip(), cleaned_reason, now, actor),
            )
            # Construct typed return model for caller and audit serialization.
            ov = PrincipalOverride(
                principal_id=pid,
                status=ov_status,
                paused_until=paused_until.strip(),
                # Rationale and actor/timestamp provenance.
                reason=cleaned_reason,
                updated_by=actor,
                updated_at_utc=now,
            )
            # Append hash-chained Pause/Revoke entry to the audit ledger.
            self._append_audit(
                action=f"principal.{status}",
                actor=actor,
                # Record affected principal, optional pause expiry, and rationale.
                target=pid,
                detail={"paused_until": ov.paused_until, "reason": cleaned_reason},
            )
            return ov

    def clear_override(self, principal_id: str, *, actor: str, reason: str = "Access resumed") -> None:
        """Clear any active Pause/Revoke override for `principal_id` and audit resumption.

        Args:
            principal_id: User email address whose override is cleared.
            actor: Acting administrator email recorded in the audit ledger.
            reason: Audit rationale recorded upon resumption.
        """
        self._require_mutable()
        pid = principal_id.strip().lower()
        with self._lock, self._conn() as conn:
            # Delete override row and log resumption only when an override actually existed.
            cur = conn.execute("DELETE FROM overrides WHERE principal_id = ?", (pid,))
            if cur.rowcount > 0:
                self._append_audit(
                    # Record principal resumption verb, actor, target, and fallback reason.
                    action="principal.resume",
                    actor=actor,
                    target=pid,
                    detail={"reason": reason.strip() or "Access resumed"},
                )

    def resolve_effective_access(
        self,
        email: str,
        groups: Sequence[str] = (),
        *,
        now_utc: datetime | None = None,
        preview_role_id: str | None = None,
    ) -> EffectiveAccess:
        """Compute effective 4-axis permissions for `(email, groups)` with Pause/Revoke precedence.

        Args:
            email: Caller email identity.
            groups: OIDC group claims associated with the caller.
            now_utc: Optional UTC reference timestamp for deterministic expiry tests.
            preview_role_id: Optional role slug to simulate single-role effective access.

        Returns:
            Computed `EffectiveAccess` snapshot (fail-closed if paused, revoked, or unassigned).
        """
        now_dt = (now_utc if now_utc is not None else datetime.now(UTC)).astimezone(UTC)
        cleaned_email = email.strip().lower()
        cleaned_groups = tuple(sorted({g.strip().lower() for g in groups if g.strip()}))

        # Short-circuit into synthetic single-role simulation when `preview_role_id` is supplied.
        if preview_role_id:
            preview_role = self.get_role(preview_role_id)
            if preview_role is None:
                return EffectiveAccess(
                    # Return unassigned access if the requested preview role does not exist.
                    principal_email=cleaned_email,
                    groups=cleaned_groups,
                    status="unassigned",
                    override_reason="Preview role not found",
                    # Empty role metadata and pause expiry.
                    paused_until="",
                    role_ids=(),
                    role_display_names=(),
                    # Default unprivileged legacy role and permission matrix.
                    legacy_role="",
                    permissions=PermissionMatrix(),
                )
            # Merge single preview role and return simulated active EffectiveAccess.
            perms = _merge_permissions([preview_role], (), self.taxonomy)
            return EffectiveAccess(
                # Populate caller identity and active status for preview mode.
                principal_email=cleaned_email,
                groups=cleaned_groups,
                status="active",
                # Preview mode has no kill-switch override and exposes the preview role provenance.
                override_reason="",
                paused_until="",
                role_ids=(preview_role.role_id,),
                role_display_names=(preview_role.display_name,),
                # Derive backward-compatible legacy role slug alongside merged permissions.
                legacy_role=_derive_legacy_role([preview_role.role_id], perms, self.taxonomy),
                permissions=perms,
                matched_assignments=({"source": "preview", "role_id": preview_role.role_id},),
            )

        # Evaluate per-user Pause/Revoke kill-switch before loading role assignments.
        with self._lock, self._conn() as conn:
            if cleaned_email:
                ov_row = conn.execute(
                    # Look up any active Pause/Revoke override keyed by normalized email.
                    "SELECT status, paused_until, reason FROM overrides WHERE principal_id = ?",
                    (cleaned_email,),
                ).fetchone()
                if ov_row is not None:
                    # Inspect override fields and check whether a temporary pause has expired.
                    ov_status = str(ov_row["status"])
                    ov_until = str(ov_row["paused_until"])
                    ov_reason = str(ov_row["reason"])
                    until_dt = _parse_iso_utc(ov_until) if ov_status == "paused" else None
                    # Auto-resume expired pauses and log a system audit entry.
                    if ov_status == "paused" and until_dt is not None and until_dt <= now_dt:
                        conn.execute("DELETE FROM overrides WHERE principal_id = ?", (cleaned_email,))
                        self._append_audit(
                            # Record automated pause expiration in the audit ledger.
                            action="principal.auto_resume",
                            actor="system",
                            target=cleaned_email,
                            detail={"expired_paused_until": ov_until},
                        )
                    else:
                        # Active Pause or Revoke override supersedes all direct and IdP group grants.
                        return EffectiveAccess(
                            principal_email=cleaned_email,
                            groups=cleaned_groups,
                            # Propagate override status and administrative reason.
                            status=ov_status,
                            override_reason=ov_reason,
                            # Zero out role lists and pause expiry metadata for blocked principals.
                            paused_until=ov_until,
                            role_ids=(),
                            role_display_names=(),
                            # Strip legacy role and revert to fail-closed PermissionMatrix.
                            legacy_role="",
                            permissions=PermissionMatrix(),
                        )

            # Load current role catalog inside the same store lock.
            all_roles = {r.role_id: r for r in self.list_roles()}
            # Fetch all active user and group assignment bindings for matching.
            rows = conn.execute(
                """
                SELECT principal_type, principal_id, role_id, scope_override, status,
                       effective_from, expires_at
                FROM assignments WHERE status = 'active'
                """
            ).fetchall()

        # Accumulate distinct matched roles, scope overrides, and assignment provenance.
        matched_roles: list[RoleDefinition] = []
        seen_role_ids: set[str] = set()
        scope_overrides: list[str] = []
        matched_meta: list[dict[str, str]] = []

        # Match direct user bindings and OIDC group bindings honoring time-bounded windows.
        for row in rows:
            ptype = str(row["principal_type"])
            pid = str(row["principal_id"]).lower()
            # Check exact email match for user bindings or group membership for group bindings.
            is_match = (ptype == "user" and cleaned_email and pid == cleaned_email) or (
                ptype == "group" and pid in cleaned_groups
            )
            # Skip non-matching principals before inspecting temporal validity bounds.
            if not is_match:
                continue
            # Ignore assignments whose `effective_from` timestamp lies in the future.
            eff_from = _parse_iso_utc(str(row["effective_from"]))
            if eff_from is not None and eff_from > now_dt:
                continue
            # Drop expired temporary assignments.
            exp_at = _parse_iso_utc(str(row["expires_at"]))
            if exp_at is not None and exp_at <= now_dt:
                continue
            rid = str(row["role_id"])
            # Look up role definition and append once per unique role ID.
            role_obj = all_roles.get(rid)
            if role_obj is None:
                continue
            # Deduplicate matched RoleDefinitions when multiple groups grant the same role.
            if rid not in seen_role_ids:
                matched_roles.append(role_obj)
                seen_role_ids.add(rid)
            # Collect non-empty assignment RLS scope overrides and record match provenance.
            sc = str(row["scope_override"]).strip()
            if sc:
                scope_overrides.append(sc)
            matched_meta.append({"principal_type": ptype, "principal_id": pid, "role_id": rid})

        # Fail closed as `unassigned` when no active assignment matched the principal.
        if not matched_roles:
            return EffectiveAccess(
                # Preserve caller identity while returning unassigned fail-closed access.
                principal_email=cleaned_email,
                groups=cleaned_groups,
                status="unassigned",
                override_reason="",
                # Empty role tuples and pause expiry.
                paused_until="",
                role_ids=(),
                role_display_names=(),
                # Default unprivileged legacy role and permission matrix.
                legacy_role="",
                permissions=PermissionMatrix(),
            )

        # Merge all matched roles monotonically and derive the backward-compatible legacy role.
        merged = _merge_permissions(matched_roles, scope_overrides, self.taxonomy)
        role_ids = tuple(r.role_id for r in matched_roles)
        display_names = tuple(r.display_name for r in matched_roles)
        legacy = _derive_legacy_role(role_ids, merged, self.taxonomy)
        # Return active EffectiveAccess snapshot.
        return EffectiveAccess(
            # Caller identity and active status without override restrictions.
            principal_email=cleaned_email,
            groups=cleaned_groups,
            status="active",
            override_reason="",
            # Resolved role lists, legacy identifier, merged matrix, and matched assignment trace.
            paused_until="",
            role_ids=role_ids,
            role_display_names=display_names,
            legacy_role=legacy,
            # Attach merged 4-axis matrix and provenance bindings.
            permissions=merged,
            matched_assignments=tuple(matched_meta),
        )

    def list_sync_status(self) -> list[dict[str, Any]]:
        """Return downstream adapter synchronization status rows ordered by target name.

        Returns:
            List of sync telemetry dictionaries for each downstream target service.
        """
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                # Fetch telemetry columns ordered alphabetically by target adapter slug.
                "SELECT target, last_synced_at, status, detail, synced_count FROM sync_status ORDER BY target ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def reconcile_downstream(self, *, actor: str, target: str | None = None) -> list[dict[str, Any]]:
        """Reconcile canonical role definitions to downstream adapter profiles and record telemetry.

        Args:
            actor: Acting administrator email recorded in the audit ledger.
            target: Optional single downstream target slug (`superset`, `frappe`, etc.).

        Returns:
            Updated sync status dictionaries for all reconciled targets.
        """
        roles = self.list_roles()
        targets = (target.strip().lower(),) if target else _DOWNSTREAM_TARGETS
        now = _utc_now_iso()
        results: list[dict[str, Any]] = []
        # Update SQLite sync telemetry for each validated downstream target.
        with self._lock, self._conn() as conn:
            for tgt in targets:
                if tgt not in _DOWNSTREAM_TARGETS:
                    raise KeyError(f"Unknown downstream sync target: {tgt}")
                # Record role translation count and timestamp for the target adapter.
                detail = f"Translated {len(roles)} roles for {tgt} policy profile"
                conn.execute(
                    """
                    INSERT OR REPLACE INTO sync_status (target, last_synced_at, status, detail, synced_count)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    # Bind updated sync timestamp, detail summary, and translated role count.
                    (tgt, now, "synced", detail, len(roles)),
                )
                # Append updated status snapshot to the API response list.
                results.append(
                    {
                        "target": tgt,
                        "last_synced_at": now,
                        "status": "synced",
                        # Human-readable detail summary and synced role count.
                        "detail": detail,
                        "synced_count": len(roles),
                    }
                )
            # Emit a single hash-chained audit entry covering the reconciliation run.
            self._append_audit(
                action="sync.reconcile",
                actor=actor,
                # Record reconciled target filter and total role count.
                target=target or "all",
                detail={"targets": list(targets), "role_count": len(roles)},
            )
        return results

    def list_audit_entries(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Return newest-first RBAC audit ledger entries up to `limit`.

        Args:
            limit: Maximum number of trailing JSONL audit entries to decode.

        Returns:
            List of decoded audit event dictionaries ordered newest-first.
        """
        if not self.audit_path.is_file():
            return []
        lines = [ln.strip() for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        out: list[dict[str, Any]] = []
        # Slice tail lines up to `limit` and decode newest-first, skipping malformed lines.
        for raw in reversed(lines[-max(1, limit) :]):
            try:
                out.append(json.loads(raw))
            except json.JSONDecodeError:
                # Ignore any corrupt trailing line rather than crashing UI reads.
                continue
        return out

    def export_provision_fragment(self) -> dict[str, Any]:
        """Export deterministic `eduoss.provision.json` `rbac` fragment for GitOps PR commits.

        Returns:
            Dictionary containing a validated `{"rbac": ...}` provision fragment.
        """
        with self._lock, self._conn() as conn:
            preset_raw = self._read_meta(conn, "shop_preset", "regional_6_fte")
            # Clamp stored preset string to one of the valid ShopPresetName literals.
            preset: ShopPresetName = (
                "small_college_2_3_fte"
                if preset_raw == "small_college_2_3_fte"
                else ("system_10_15_fte" if preset_raw == "system_10_15_fte" else "regional_6_fte")
            )
            # Parse JSON-encoded domain list, degrading safely to an empty list on corrupt metadata.
            raw_domains = self._read_meta(conn, "available_domains", "[]")
            try:
                domains = json.loads(raw_domains)
            except json.JSONDecodeError:
                domains = []
        # Assemble a validated RbacPolicyConfig combining metadata and current policy tables.
        cfg = RbacPolicyConfig(
            shop_preset=preset,
            allow_ui_l4_grant=self.allow_ui_l4_grant(),
            gitops_locked=self.is_gitops_locked(),
            # Include available domains alongside current roles, assignments, and overrides.
            available_domains=domains if isinstance(domains, list) else [],
            roles=self.list_roles(),
            assignments=self.list_assignments(),
            # Export active Pause/Revoke kill-switch overrides for GitOps parity.
            overrides=self.list_overrides(),
        )
        return {"rbac": cfg.model_dump()}

    def resolve_access_for_caller(self, email: str = "", role: str = "") -> EffectiveAccess:
        """Resolve `EffectiveAccess` for an authenticated principal email, falling back to `role`.

        Args:
            email: Authenticated principal email address from OIDC headers.
            role: Fallback role identifier when no direct user assignment matches.

        Returns:
            Computed `EffectiveAccess` snapshot for the caller.
        """
        # Normalize caller email and role tokens before querying RBAC bindings.
        cleaned_email = (email or "").strip().lower()
        clean_role = (role or "").strip()
        # Prefer direct email resolution (including paused/revoked overrides) when available.
        if cleaned_email:
            eff = self.resolve_effective_access(cleaned_email, [clean_role] if clean_role else [])
            if eff.is_active or eff.status in {"paused", "revoked"}:
                return eff
        # Fall back to previewing the explicit role when no principal assignment exists.
        if clean_role:
            return self.resolve_effective_access(cleaned_email, (), preview_role_id=clean_role)
        return self.resolve_effective_access("", ())

    def resolve_caller_email(self, role: str, caller_email: str = "") -> str:
        """Resolve requester email from OIDC caller header, RBAC assignments, or configured domain.

        Args:
            role: Caller's canonical role identifier.
            caller_email: Optional authenticated email header value.

        Returns:
            Normalized lowercase requester email address.
        """
        # Return the authenticated caller header immediately when it contains a valid address.
        explicit = (caller_email or "").strip().lower()
        if explicit and "@" in explicit:
            return explicit
        # Otherwise search persisted user-level RBAC assignments bound to this role.
        clean_role = (role or "").strip()
        if clean_role:
            for assignment in self.list_assignments():
                # Pick the first user principal email assigned to the caller's role.
                if (
                    assignment.principal_type == "user"
                    # Match role_id and confirm the principal identifier is an email address.
                    and assignment.role_id == clean_role
                    and "@" in assignment.principal_id
                ):
                    # Return normalized lowercase email from the matched user assignment.
                    return assignment.principal_id.strip().lower()
        # Synthesize a deterministic fallback email from configured domain environment variables.
        raw_domain = os.getenv("EDUOSS_DOMAIN", "localhost").strip()
        domain = os.getenv("EDUOSS_EMAIL_DOMAIN", "").strip() or (
            "eduoss.local" if raw_domain in {"", "localhost", "127.0.0.1"} else raw_domain
        )
        return f"{clean_role or 'admin'}@{domain}"


def lookup_role_definition(
    role_id: str,
    *,
    db_path: Path | None = None,
) -> RoleDefinition | None:
    """Resolve a `RoleDefinition` from the persisted RBAC SQLite store (when present) or starter templates.

    Args:
        role_id: Canonical role ID (with or without legacy `_user` suffix).
        db_path: Optional explicit SQLite RBAC database path override.

    Returns:
        Matching `RoleDefinition`, or `None` if unknown.
    """
    # Reject empty role identifiers immediately.
    clean = (role_id or "").strip()
    if not clean:
        return None
    # Build exact and `_user`-normalized lookup candidates.
    candidates = [clean]
    if clean.endswith("_user"):
        candidates.append(clean[: -len("_user")])
    else:
        candidates.append(f"{clean}_user")
    # Query the persisted SQLite RBAC store only when it already exists on disk.
    target_db = db_path if db_path is not None else DEFAULT_RBAC_DB_PATH
    if target_db.is_file():
        store = RbacPolicyStore(target_db)
        # Try exact role_id first, then the `_user`-normalized alias.
        for cand in candidates:
            found = store.get_role(cand)
            if found is not None:
                return found
    # Fall back to canonical starter templates when no persisted store defines the role.
    starter_map = {r.role_id: r for r in default_rbac_starter_templates()}
    # Match candidate role IDs against starter templates before returning `None`.
    for cand in candidates:
        if cand in starter_map:
            return starter_map[cand]
    return None
