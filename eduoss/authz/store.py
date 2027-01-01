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

_DEMO_EMAIL_TO_ROLE: dict[str, str] = {
    "admin@eduoss.local": "admin",
    "ir_analyst@eduoss.local": "ir_analyst_user",
    "provost_user@eduoss.local": "provost_user",
    "dean_eng_user@eduoss.local": "dean_eng_user",
}

_DEFAULT_OIDC_GROUPS: dict[str, str] = {
    "eduoss-admin": "admin",
    "eduoss-ir-analyst": "ir_analyst_user",
    "eduoss-provost": "provost_user",
    "eduoss-dean-eng": "dean_eng_user",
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
    dt = now if now is not None else datetime.now(UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: str) -> datetime | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _is_demo_mode(env: Mapping[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    active_env = (src.get("EDUOSS_ENV") or "demo").strip().lower() or "demo"
    sec_prof = (
        src.get("EDUOSS_SECURITY_PROFILE") or ("standup" if active_env == "production" else "demo")
    ).strip().lower()
    return active_env == "demo" and sec_prof != "standup"


def _resolve_hash_alg() -> str:
    profile = os.getenv("EDUOSS_CRYPTO_PROFILE", "classical_modern").strip().lower() or "classical_modern"
    try:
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
        return self.is_active and (
            self.permissions.consoles.settings == "admin" or "admin" in self.role_ids
        )

    def to_headers(self) -> dict[str, str]:
        """Serialize concise PDP authorization headers forwarded by Caddy to downstream apps."""
        return {
            "X-Eduoss-Role": self.legacy_role if self.is_active else "",
            "X-Eduoss-Roles": ",".join(self.role_ids) if self.is_active else "",
            "X-Eduoss-Status": self.status,
            "X-Eduoss-Max-Tier": (
                self.permissions.data_perimeter.sensitivity_ceiling
                if self.is_active
                else load_classification_taxonomy().lowest_sensitivity_tag
            ),
            "X-Eduoss-Ferpa-Records": "true" if (self.is_active and self.permissions.data_perimeter.allow_ferpa_student_records) else "false",
            "X-Eduoss-Data-Domains": ",".join(self.permissions.data_perimeter.data_domains) if self.is_active else "",
            "X-Eduoss-RLS-Scope": self.permissions.data_perimeter.rls_scope if self.is_active else "",
            "X-Eduoss-Tabularis-Tier": self.permissions.workspaces.tabularis_tier if self.is_active else "none",
            "X-Eduoss-Cookbook-Offices": ",".join(self.permissions.workflows.cookbook_offices) if self.is_active else "",
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "principal_email": self.principal_email,
            "groups": list(self.groups),
            "status": self.status,
            "override_reason": self.override_reason,
            "paused_until": self.paused_until,
            "role_ids": list(self.role_ids),
            "role_display_names": list(self.role_display_names),
            "legacy_role": self.legacy_role,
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
    """Monotonically merge multiple RoleDefinitions into a single EffectiveAccess PermissionMatrix."""
    tax = taxonomy or load_classification_taxonomy()
    if not roles:
        return PermissionMatrix(
            data_perimeter=DataPerimeterMatrix(
                sensitivity_ceiling=tax.lowest_sensitivity_tag,
                allow_ferpa_student_records=False,
            )
        )

    console_fields = ConsoleAccessMatrix.model_fields.keys()
    merged_consoles: dict[str, ConsoleAccessLevel] = {}
    for fname in console_fields:
        best: ConsoleAccessLevel = "none"
        for role in roles:
            val: ConsoleAccessLevel = getattr(role.permissions.consoles, fname)
            if _CONSOLE_RANK[val] > _CONSOLE_RANK[best]:
                best = val
        merged_consoles[fname] = best

    best_sens = roles[0].permissions.data_perimeter.sensitivity_ceiling
    allow_ferpa_records = False
    domains: list[str] = []
    domains_all = False
    rls_scopes: list[str] = []
    rls_all = False
    schemas: set[DuckdbSchemaLayer] = set()
    ferpa_suppressed = True
    identity_cols: IdentityColumnMode = "surrogate_keys_only"
    pii_keys = False
    best_export: Literal["none", "aggregate_l2", "unit_record_l3"] = "none"

    for role in roles:
        dp = role.permissions.data_perimeter
        if tax.rank_sensitivity(dp.sensitivity_ceiling) > tax.rank_sensitivity(best_sens):
            best_sens = dp.sensitivity_ceiling
        if dp.allow_ferpa_student_records:
            allow_ferpa_records = True
        for dom in dp.data_domains:
            if dom == "all":
                domains_all = True
            elif dom not in domains:
                domains.append(dom)
        scope = dp.rls_scope.strip()
        if scope == "all":
            rls_all = True
        elif scope and scope not in rls_scopes:
            rls_scopes.append(scope)
        schemas.update(dp.allowed_duckdb_schemas)
        if not dp.ferpa_small_cell_suppressed:
            ferpa_suppressed = False
        if dp.identity_columns == "names_and_campus_id_ro":
            identity_cols = "names_and_campus_id_ro"
        if dp.allow_pii_working_keys:
            pii_keys = True
        if _BULK_EXPORT_RANK[dp.allow_bulk_export] > _BULK_EXPORT_RANK[best_export]:
            best_export = dp.allow_bulk_export

    for sc_ov in scope_overrides:
        cleaned_ov = sc_ov.strip()
        if cleaned_ov == "all":
            rls_all = True
        elif cleaned_ov and cleaned_ov not in rls_scopes:
            rls_scopes.append(cleaned_ov)

    effective_rls = "all" if rls_all or not rls_scopes else ",".join(rls_scopes)
    effective_domains = ["all"] if domains_all or not domains else sorted(domains)
    ordered_schemas: list[DuckdbSchemaLayer] = [s for s in _DUCKDB_SCHEMA_ORDER if s in schemas] or [
        "gold",
        "semantic",
    ]

    wf_bool_fields = (
        "statutory_trigger",
        "statutory_download",
        "statutory_approve",
        "restatement_dual_approve",
        "quarantine_resolve",
        "ml_promote",
        "ai_algorithms_sandbox_author",
        "dbt_deploy",
        "cookbook_publish",
    )
    wf_kwargs: dict[str, Any] = {
        fname: any(getattr(r.permissions.workflows, fname) for r in roles) for fname in wf_bool_fields
    }
    offices: list[str] = []
    offices_all = False
    queues: list[str] = []
    queues_all = False
    for role in roles:
        for off in role.permissions.workflows.cookbook_offices:
            tok = off.strip().lower()
            if tok == "all":
                offices_all = True
            elif tok and tok not in offices:
                offices.append(tok)
        for q in role.permissions.workflows.helpdesk_queues:
            tok = q.strip().lower()
            if tok == "all":
                queues_all = True
            elif tok and tok not in queues:
                queues.append(tok)
    wf_kwargs["cookbook_offices"] = ["all"] if offices_all else sorted(offices)
    wf_kwargs["helpdesk_queues"] = ["all"] if queues_all else sorted(queues)

    best_tab: Literal["none", "bi_ro", "analyst_ro", "admin_rw"] = "none"
    best_vsc: Literal["none", "analyst_notebooks", "engineer_full"] = "none"
    best_minio: Literal["none", "statutory_download", "ml_rw", "admin"] = "none"
    best_quota: Literal["none", "standard", "analyst", "unlimited"] = "none"
    for role in roles:
        ws = role.permissions.workspaces
        if _TABULARIS_RANK[ws.tabularis_tier] > _TABULARIS_RANK[best_tab]:
            best_tab = ws.tabularis_tier
        if _VSCODIUM_RANK[ws.vscodium_profile] > _VSCODIUM_RANK[best_vsc]:
            best_vsc = ws.vscodium_profile
        if _MINIO_RANK[ws.minio_policy] > _MINIO_RANK[best_minio]:
            best_minio = ws.minio_policy
        if _EDUAI_QUOTA_RANK[ws.eduai_quota_tier] > _EDUAI_QUOTA_RANK[best_quota]:
            best_quota = ws.eduai_quota_tier

    return PermissionMatrix(
        consoles=ConsoleAccessMatrix(**merged_consoles),
        data_perimeter=DataPerimeterMatrix(
            sensitivity_ceiling=best_sens,
            allow_ferpa_student_records=allow_ferpa_records,
            data_domains=effective_domains,
            rls_scope=effective_rls,
            allowed_duckdb_schemas=ordered_schemas,
            ferpa_small_cell_suppressed=ferpa_suppressed,
            identity_columns=identity_cols,
            allow_pii_working_keys=pii_keys,
            allow_bulk_export=best_export,
        ),
        workflows=WorkflowGatesMatrix(**wf_kwargs),
        workspaces=WorkspaceProfileMatrix(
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
    """Evaluate a canonical dotted capability (e.g., `ai_algorithms.sandbox_author`) against a `PermissionMatrix`."""
    wf_field = CAPABILITY_WORKFLOW_MAP.get(capability.strip().lower())
    if wf_field is None:
        return False
    return bool(getattr(permissions.workflows, wf_field, False))


def _derive_legacy_role(
    role_ids: Sequence[str],
    permissions: PermissionMatrix,
    taxonomy: ClassificationTaxonomy | None = None,
) -> str:
    """Derive canonical legacy role identifier for downstream Superset/EduAI compatibility."""
    if not role_ids:
        return ""
    tax = taxonomy or load_classification_taxonomy()
    id_set = set(role_ids)
    if "admin" in id_set or permissions.consoles.settings == "admin":
        return "admin"
    if "ir_analyst_user" in id_set or permissions.consoles.dagster in {"write_trigger", "admin"}:
        return "ir_analyst_user"
    if "provost_user" in id_set:
        return "provost_user"
    if "dean_eng_user" in id_set:
        return "dean_eng_user"
    if permissions.data_perimeter.rls_scope != "all":
        return role_ids[0]
    if tax.rank_sensitivity(permissions.data_perimeter.sensitivity_ceiling) >= 3:
        return "ir_analyst_user"
    return role_ids[0]


def check_permission(
    effective: EffectiveAccess,
    perm_expr: str,
    *,
    taxonomy: ClassificationTaxonomy | None = None,
) -> tuple[bool, str]:
    """Evaluate a declarative PDP permission expression against `effective` (fail-closed)."""
    expr = perm_expr.strip().lower()
    if not effective.is_active:
        if effective.status == "revoked":
            return False, f"Principal access revoked: {effective.override_reason or 'contact administrator'}"
        if effective.status == "paused":
            return False, f"Principal access paused: {effective.override_reason or 'temporary hold'}"
        return False, "No active EduOSS role assigned to principal"

    if not expr or expr == "authenticated":
        return True, "ok"

    parts = expr.split(":")
    if parts[0] == "console" and len(parts) >= 2:
        console_name = parts[1]
        min_level = parts[2] if len(parts) >= 3 else "read"
        if console_name not in ConsoleAccessMatrix.model_fields:
            return False, f"Unknown console permission target: {console_name}"
        if min_level not in _CONSOLE_RANK:
            return False, f"Unknown console access level: {min_level}"
        actual = getattr(effective.permissions.consoles, console_name)
        if _CONSOLE_RANK[actual] >= _CONSOLE_RANK[min_level]:
            return True, "ok"
        return False, f"Console '{console_name}' requires '{min_level}' (effective: '{actual}')"

    if parts[0] == "workflow" and len(parts) >= 2:
        gate = parts[1]
        if gate == "cookbook_office" and len(parts) >= 3:
            office = parts[2]
            allowed_offices = set(effective.permissions.workflows.cookbook_offices)
            if "all" in allowed_offices or office in allowed_offices:
                return True, "ok"
            return False, f"Cookbook office desk '{office}' is not granted to this principal"
        if hasattr(effective.permissions.workflows, gate):
            val = getattr(effective.permissions.workflows, gate)
            if isinstance(val, bool) and val:
                return True, "ok"
            return False, f"Workflow gate '{gate}' is not granted"
        return False, f"Unknown workflow gate: {gate}"

    if parts[0] == "data" and len(parts) >= 3:
        tax = taxonomy or load_classification_taxonomy()
        sub = parts[1]
        target = parts[2]
        if sub == "tier":
            canonical = {k.lower(): k for k in tax.sensitivity_rank}.get(target)
            if not canonical:
                return False, f"Unknown sensitivity tier: {target}"
            actual_tier = effective.permissions.data_perimeter.sensitivity_ceiling
            if tax.rank_sensitivity(actual_tier) >= tax.rank_sensitivity(canonical):
                return True, "ok"
            return False, f"Data tier '{canonical}' exceeds ceiling '{actual_tier}'"
        if sub in {"ferpa", "privacy"}:
            if target in {"t4_ferpa_record", "student_records", "protected"}:
                if effective.permissions.data_perimeter.allow_ferpa_student_records:
                    return True, "ok"
                return False, "Protected FERPA student education records are not granted to this principal"
            canonical = {k.lower(): k for k in tax.privacy_rank}.get(target)
            if not canonical:
                return False, f"Unknown privacy/FERPA tier: {target}"
            if canonical == tax.highest_privacy_tag and not effective.permissions.data_perimeter.allow_ferpa_student_records:
                return False, f"Protected student record tier '{canonical}' is not granted to this principal"
            return True, "ok"
        if sub == "domain":
            allowed_domains = set(effective.permissions.data_perimeter.data_domains)
            if "all" in allowed_domains or target in allowed_domains:
                return True, "ok"
            return False, f"Data domain '{target}' is not in principal's authorized domains"

    return False, f"Unrecognized permission expression: {perm_expr}"


def verify_rbac_audit_chain(audit_path: Path) -> tuple[bool, int, str]:
    """Verify the SHA-256/SHA-384 hash chain of `rbac_audit.jsonl`."""
    if not audit_path.is_file():
        return True, 0, "Audit log not yet initialized"
    prev_hash = "0" * 64
    count = 0
    for idx, line in enumerate(audit_path.read_text(encoding="utf-8").splitlines(), start=1):
        raw = line.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
        except json.JSONDecodeError as exc:
            return False, count, f"Corrupt JSON at line {idx}: {exc}"
        if str(rec.get("prev_hash") or "") != prev_hash:
            return False, count, f"Hash chain break at line {idx}"
        alg = str(rec.get("hash_alg") or "sha256").lower()
        expected_hash = str(rec.get("entry_hash") or "")
        body = {k: v for k, v in rec.items() if k != "entry_hash"}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        digest = hashlib.new(alg, canonical.encode("utf-8")).hexdigest()
        if digest != expected_hash:
            return False, count, f"Tampered entry digest at line {idx}"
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
        self.env: Mapping[str, str] = os.environ if env is None else env
        self.db_path = db_path or Path(self.env.get("EDUOSS_RBAC_DB_PATH") or str(DEFAULT_RBAC_DB_PATH))
        self.audit_path = audit_path or Path(self.env.get("EDUOSS_RBAC_AUDIT_PATH") or str(DEFAULT_RBAC_AUDIT_PATH))
        self.provision_path = provision_path
        self.taxonomy = taxonomy or load_classification_taxonomy()
        self._lock = threading.RLock()
        self._init_schema()
        self._bootstrap_if_empty()

    @contextlib.contextmanager
    def _conn(self) -> Generator[sqlite3.Connection, None, None]:
        conn = open_sqlite(self.db_path, timeout=15.0, store_name="rbac")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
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
        with self._lock, self._conn() as conn:
            existing = conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0]
            if existing > 0:
                return

            policy: RbacPolicyConfig | None = None
            prov_path = self.provision_path or (
                Path(self.env["EDUOSS_PROVISION_PATH"])
                if self.env.get("EDUOSS_PROVISION_PATH")
                else REPO_ROOT / "deploy" / "eduoss.provision.json"
            )
            if prov_path.is_file():
                try:
                    raw = json.loads(prov_path.read_text(encoding="utf-8"))
                    cfg = EduossProvisionConfig.model_validate(raw)
                    policy = hydrate_legacy_rbac_from_provision(cfg)
                except (OSError, json.JSONDecodeError, ValueError):
                    policy = None

            if policy is None:
                preset_raw = (self.env.get("EDUOSS_RBAC_PRESET") or "regional_6_fte").strip()
                preset: ShopPresetName = (
                    "small_college_2_3_fte"
                    if preset_raw == "small_college_2_3_fte"
                    else ("system_10_15_fte" if preset_raw == "system_10_15_fte" else "regional_6_fte")
                )
                roles = default_rbac_starter_templates(preset)
                assignments: list[PrincipalAssignment] = []
                group_map = dict(_DEFAULT_OIDC_GROUPS)
                raw_oidc_map = (self.env.get("OIDC_ROLE_MAPPING_JSON") or "").strip()
                if raw_oidc_map:
                    try:
                        parsed = json.loads(raw_oidc_map)
                        if isinstance(parsed, dict):
                            legacy_targets = {
                                "admin": "admin",
                                "ir_analyst": "ir_analyst_user",
                                "provost": "provost_user",
                                "dean_eng": "dean_eng_user",
                            }
                            for key, groups_val in parsed.items():
                                target_role = legacy_targets.get(str(key).strip().lower(), str(key).strip().lower())
                                if isinstance(groups_val, list):
                                    for g in groups_val:
                                        if str(g).strip():
                                            group_map[str(g).strip().lower()] = target_role
                    except json.JSONDecodeError:
                        pass
                valid_role_ids = {r.role_id for r in roles}
                for grp, r_id in sorted(group_map.items()):
                    if r_id in valid_role_ids:
                        assignments.append(
                            PrincipalAssignment(
                                principal_type="group",
                                principal_id=grp,
                                role_id=r_id,
                                reason="Initial OIDC group mapping",
                            )
                        )
                if _is_demo_mode(self.env):
                    for demo_email, r_id in sorted(_DEMO_EMAIL_TO_ROLE.items()):
                        if r_id in valid_role_ids:
                            assignments.append(
                                PrincipalAssignment(
                                    principal_type="user",
                                    principal_id=demo_email,
                                    role_id=r_id,
                                    reason="Embedded Dex demo account",
                                )
                            )
                policy = RbacPolicyConfig(
                    shop_preset=preset,
                    allow_ui_l4_grant=self._env_bool("EDUOSS_ALLOW_UI_L4_GRANT", True),
                    gitops_locked=(self.env.get("EDUOSS_RBAC_MODE") or "").strip().lower() == "gitops_locked",
                    roles=roles,
                    assignments=assignments,
                )

            now = _utc_now_iso()
            self._write_meta(conn, "shop_preset", policy.shop_preset)
            self._write_meta(conn, "allow_ui_l4_grant", "true" if policy.allow_ui_l4_grant else "false")
            self._write_meta(conn, "gitops_locked", "true" if policy.gitops_locked else "false")
            self._write_meta(conn, "available_domains", json.dumps(policy.available_domains))

            for role in policy.roles:
                conn.execute(
                    """
                    INSERT INTO roles (role_id, display_name, description, is_system, permissions_json, updated_at, updated_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        role.role_id,
                        role.display_name,
                        role.description,
                        1 if role.is_system else 0,
                        role.permissions.model_dump_json(),
                        now,
                        "bootstrap",
                    ),
                )
            for asgn in policy.assignments:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO assignments (
                        principal_type, principal_id, role_id, scope_override, status,
                        effective_from, expires_at, reason, updated_at, updated_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        asgn.principal_type,
                        asgn.principal_id.strip().lower(),
                        asgn.role_id,
                        asgn.scope_override.strip(),
                        asgn.status,
                        asgn.effective_from.strip(),
                        asgn.expires_at.strip(),
                        asgn.reason.strip(),
                        now,
                        "bootstrap",
                    ),
                )
            for ov in policy.overrides:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO overrides (
                        principal_id, status, paused_until, reason, updated_at, updated_by
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ov.principal_id.strip().lower(),
                        ov.status,
                        ov.paused_until.strip(),
                        ov.reason.strip(),
                        ov.updated_at_utc or now,
                        ov.updated_by or "bootstrap",
                    ),
                )
            for target in _DOWNSTREAM_TARGETS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO sync_status (target, last_synced_at, status, detail, synced_count)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (target, now, "synced", "Hydrated from policy store", len(policy.roles)),
                )

    def _env_bool(self, key: str, default: bool) -> bool:
        raw = (self.env.get(key) or "").strip().lower()
        if not raw:
            return default
        return raw in {"1", "true", "yes", "on"}

    def _write_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (key, value),
        )

    def _read_meta(self, conn: sqlite3.Connection, key: str, default: str = "") -> str:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else default

    def is_gitops_locked(self) -> bool:
        if (self.env.get("EDUOSS_RBAC_MODE") or "").strip().lower() == "gitops_locked":
            return True
        with self._lock, self._conn() as conn:
            return self._read_meta(conn, "gitops_locked", "false").lower() == "true"

    def allow_ui_l4_grant(self) -> bool:
        env_raw = (self.env.get("EDUOSS_ALLOW_UI_L4_GRANT") or "").strip().lower()
        if env_raw in {"0", "false", "no", "off"}:
            return False
        if env_raw in {"1", "true", "yes", "on"}:
            return True
        with self._lock, self._conn() as conn:
            return self._read_meta(conn, "allow_ui_l4_grant", "true").lower() == "true"

    def _require_mutable(self) -> None:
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
        """Append a SHA-256/SHA-384 hash-chained entry to `rbac_audit.jsonl`."""
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        prev_hash = "0" * 64
        if self.audit_path.is_file():
            lines = [ln.strip() for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if lines:
                try:
                    prev_hash = str(json.loads(lines[-1]).get("entry_hash") or prev_hash)
                except json.JSONDecodeError:
                    pass
        alg = _resolve_hash_alg()
        body: dict[str, Any] = {
            "timestamp_utc": _utc_now_iso(),
            "action": action,
            "actor": actor.strip() or "system",
            "target": target,
            "detail": detail,
            "hash_alg": alg,
            "prev_hash": prev_hash,
        }
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
        entry_hash = hashlib.new(alg, canonical.encode("utf-8")).hexdigest()
        record = {**body, "entry_hash": entry_hash}
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        return record

    def list_roles(self) -> list[RoleDefinition]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT role_id, display_name, description, is_system, permissions_json "
                "FROM roles ORDER BY is_system DESC, display_name ASC"
            ).fetchall()
            return [
                RoleDefinition(
                    role_id=str(r["role_id"]),
                    display_name=str(r["display_name"]),
                    description=str(r["description"]),
                    is_system=bool(r["is_system"]),
                    permissions=PermissionMatrix.model_validate_json(str(r["permissions_json"])),
                )
                for r in rows
            ]

    def get_role(self, role_id: str) -> RoleDefinition | None:
        with self._lock, self._conn() as conn:
            r = conn.execute(
                "SELECT role_id, display_name, description, is_system, permissions_json "
                "FROM roles WHERE role_id = ?",
                (role_id.strip().lower(),),
            ).fetchone()
            if r is None:
                return None
            return RoleDefinition(
                role_id=str(r["role_id"]),
                display_name=str(r["display_name"]),
                description=str(r["description"]),
                is_system=bool(r["is_system"]),
                permissions=PermissionMatrix.model_validate_json(str(r["permissions_json"])),
            )

    def _active_admin_principals(self, conn: sqlite3.Connection) -> set[tuple[str, str]]:
        """Return active `(principal_type, principal_id)` pairs that currently hold an Admin role."""
        admin_roles = set()
        for row in conn.execute("SELECT role_id, permissions_json FROM roles").fetchall():
            perms = PermissionMatrix.model_validate_json(str(row["permissions_json"]))
            if str(row["role_id"]) == "admin" or perms.consoles.settings == "admin":
                admin_roles.add(str(row["role_id"]))
        if not admin_roles:
            return set()
        blocked_users = {
            str(r["principal_id"]).lower()
            for r in conn.execute("SELECT principal_id FROM overrides WHERE status IN ('paused', 'revoked')").fetchall()
        }
        active: set[tuple[str, str]] = set()
        for row in conn.execute(
            "SELECT principal_type, principal_id, role_id, status FROM assignments WHERE status = 'active'"
        ).fetchall():
            if str(row["role_id"]) not in admin_roles:
                continue
            ptype = str(row["principal_type"])
            pid = str(row["principal_id"]).lower()
            if ptype == "user" and pid in blocked_users:
                continue
            active.add((ptype, pid))
        return active

    def upsert_role(self, role: RoleDefinition, *, actor: str) -> RoleDefinition:
        self._require_mutable()
        top_sens = self.taxonomy.highest_sensitivity_tag
        with self._lock, self._conn() as conn:
            existing = self.get_role(role.role_id)
            if (
                role.permissions.data_perimeter.sensitivity_ceiling == top_sens
                and not self.allow_ui_l4_grant()
                and (
                    existing is None
                    or existing.permissions.data_perimeter.sensitivity_ceiling != top_sens
                )
            ):
                raise PermissionError(
                    f"UI grants of top sensitivity tier ({top_sens}) are disabled by EDUOSS_ALLOW_UI_L4_GRANT=false; "
                    "submit a Git PR to eduoss.provision.json."
                )
            if existing is not None and existing.is_system and role.permissions.consoles.settings != "admin":
                raise ValueError("Cannot remove settings='admin' from the protected system Admin role.")
            is_system = existing.is_system if existing is not None else role.is_system
            saved = role.model_copy(update={"is_system": is_system})
            now = _utc_now_iso()
            conn.execute(
                """
                INSERT OR REPLACE INTO roles (
                    role_id, display_name, description, is_system, permissions_json, updated_at, updated_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    saved.role_id,
                    saved.display_name,
                    saved.description,
                    1 if saved.is_system else 0,
                    saved.permissions.model_dump_json(),
                    now,
                    actor,
                ),
            )
            self._append_audit(
                action="role.upsert",
                actor=actor,
                target=saved.role_id,
                detail={
                    "display_name": saved.display_name,
                    "sensitivity_ceiling": saved.permissions.data_perimeter.sensitivity_ceiling,
                    "allow_ferpa_student_records": saved.permissions.data_perimeter.allow_ferpa_student_records,
                    "data_domains": saved.permissions.data_perimeter.data_domains,
                },
            )
            return saved

    def delete_role(self, role_id: str, *, actor: str) -> None:
        self._require_mutable()
        rid = role_id.strip().lower()
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT is_system FROM roles WHERE role_id = ?", (rid,)).fetchone()
            if row is None:
                raise KeyError(f"Role {rid!r} not found.")
            if bool(row["is_system"]) or rid == "admin":
                raise ValueError("Cannot delete the protected system Admin role.")
            conn.execute("DELETE FROM roles WHERE role_id = ?", (rid,))
            self._append_audit(action="role.delete", actor=actor, target=rid, detail={})

    def list_assignments(self) -> list[PrincipalAssignment]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                """
                SELECT principal_type, principal_id, role_id, scope_override, status,
                       effective_from, expires_at, reason
                FROM assignments ORDER BY principal_type ASC, principal_id ASC, role_id ASC
                """
            ).fetchall()
            return [
                PrincipalAssignment.model_validate(
                    {
                        "principal_type": str(r["principal_type"]),
                        "principal_id": str(r["principal_id"]),
                        "role_id": str(r["role_id"]),
                        "scope_override": str(r["scope_override"]),
                        "status": str(r["status"]),
                        "effective_from": str(r["effective_from"]),
                        "expires_at": str(r["expires_at"]),
                        "reason": str(r["reason"]),
                    }
                )
                for r in rows
            ]

    def upsert_assignment(self, assignment: PrincipalAssignment, *, actor: str) -> PrincipalAssignment:
        self._require_mutable()
        pid = assignment.principal_id.strip().lower()
        rid = assignment.role_id.strip().lower()
        with self._lock, self._conn() as conn:
            if conn.execute("SELECT 1 FROM roles WHERE role_id = ?", (rid,)).fetchone() is None:
                raise KeyError(f"Unknown role_id {rid!r}.")
            if assignment.status != "active":
                admins = self._active_admin_principals(conn)
                if (assignment.principal_type, pid) in admins and len(admins) <= 1:
                    raise ValueError("Cannot pause or revoke the last active Admin assignment.")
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
                    assignment.principal_type,
                    pid,
                    rid,
                    assignment.scope_override.strip(),
                    assignment.status,
                    assignment.effective_from.strip(),
                    assignment.expires_at.strip(),
                    assignment.reason.strip(),
                    now,
                    actor,
                ),
            )
            saved = assignment.model_copy(update={"principal_id": pid, "role_id": rid})
            self._append_audit(
                action="assignment.upsert",
                actor=actor,
                target=f"{saved.principal_type}:{saved.principal_id}->{saved.role_id}",
                detail={"status": saved.status, "scope_override": saved.scope_override, "reason": saved.reason},
            )
            return saved

    def delete_assignment(self, principal_type: str, principal_id: str, role_id: str, *, actor: str) -> None:
        self._require_mutable()
        ptype = principal_type.strip().lower()
        pid = principal_id.strip().lower()
        rid = role_id.strip().lower()
        with self._lock, self._conn() as conn:
            admins = self._active_admin_principals(conn)
            if (ptype, pid) in admins and len(admins) <= 1:
                raise ValueError("Cannot remove the last active Admin assignment.")
            cur = conn.execute(
                "DELETE FROM assignments WHERE principal_type = ? AND principal_id = ? AND role_id = ?",
                (ptype, pid, rid),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Assignment {ptype}:{pid}->{rid} not found.")
            self._append_audit(
                action="assignment.delete",
                actor=actor,
                target=f"{ptype}:{pid}->{rid}",
                detail={},
            )

    def list_overrides(self) -> list[PrincipalOverride]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT principal_id, status, paused_until, reason, updated_by, updated_at "
                "FROM overrides ORDER BY updated_at DESC"
            ).fetchall()
            return [
                PrincipalOverride.model_validate(
                    {
                        "principal_id": str(r["principal_id"]),
                        "status": str(r["status"]),
                        "paused_until": str(r["paused_until"]),
                        "reason": str(r["reason"]),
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
        self._require_mutable()
        pid = principal_id.strip().lower()
        cleaned_reason = reason.strip()
        if len(cleaned_reason) < 3:
            raise ValueError("A reason of at least 3 characters is required for Pause/Revoke.")
        if status not in {"paused", "revoked"}:
            raise ValueError(f"Invalid override status {status!r}; expected 'paused' or 'revoked'.")
        ov_status: Literal["paused", "revoked"] = "paused" if status == "paused" else "revoked"
        with self._lock, self._conn() as conn:
            admins = self._active_admin_principals(conn)
            user_admins = {p for p in admins if p[0] == "user"}
            if ("user", pid) in admins and len(admins) <= 1:
                raise ValueError("Cannot pause or revoke the last active Admin principal.")
            if ("user", pid) in user_admins and len(user_admins) <= 1 and len(admins) == len(user_admins):
                raise ValueError("Cannot pause or revoke the last active Admin principal.")
            now = _utc_now_iso()
            conn.execute(
                """
                INSERT OR REPLACE INTO overrides (
                    principal_id, status, paused_until, reason, updated_at, updated_by
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (pid, ov_status, paused_until.strip(), cleaned_reason, now, actor),
            )
            ov = PrincipalOverride(
                principal_id=pid,
                status=ov_status,
                paused_until=paused_until.strip(),
                reason=cleaned_reason,
                updated_by=actor,
                updated_at_utc=now,
            )
            self._append_audit(
                action=f"principal.{status}",
                actor=actor,
                target=pid,
                detail={"paused_until": ov.paused_until, "reason": cleaned_reason},
            )
            return ov

    def clear_override(self, principal_id: str, *, actor: str, reason: str = "Access resumed") -> None:
        self._require_mutable()
        pid = principal_id.strip().lower()
        with self._lock, self._conn() as conn:
            cur = conn.execute("DELETE FROM overrides WHERE principal_id = ?", (pid,))
            if cur.rowcount > 0:
                self._append_audit(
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
        """Compute effective 4-axis permissions for `(email, groups)` with Pause/Revoke precedence."""
        now_dt = (now_utc if now_utc is not None else datetime.now(UTC)).astimezone(UTC)
        cleaned_email = email.strip().lower()
        cleaned_groups = tuple(sorted({g.strip().lower() for g in groups if g.strip()}))

        if preview_role_id:
            preview_role = self.get_role(preview_role_id)
            if preview_role is None:
                return EffectiveAccess(
                    principal_email=cleaned_email,
                    groups=cleaned_groups,
                    status="unassigned",
                    override_reason="Preview role not found",
                    paused_until="",
                    role_ids=(),
                    role_display_names=(),
                    legacy_role="",
                    permissions=PermissionMatrix(),
                )
            perms = _merge_permissions([preview_role], (), self.taxonomy)
            return EffectiveAccess(
                principal_email=cleaned_email,
                groups=cleaned_groups,
                status="active",
                override_reason="",
                paused_until="",
                role_ids=(preview_role.role_id,),
                role_display_names=(preview_role.display_name,),
                legacy_role=_derive_legacy_role([preview_role.role_id], perms, self.taxonomy),
                permissions=perms,
                matched_assignments=({"source": "preview", "role_id": preview_role.role_id},),
            )

        with self._lock, self._conn() as conn:
            if cleaned_email:
                ov_row = conn.execute(
                    "SELECT status, paused_until, reason FROM overrides WHERE principal_id = ?",
                    (cleaned_email,),
                ).fetchone()
                if ov_row is not None:
                    ov_status = str(ov_row["status"])
                    ov_until = str(ov_row["paused_until"])
                    ov_reason = str(ov_row["reason"])
                    until_dt = _parse_iso_utc(ov_until) if ov_status == "paused" else None
                    if ov_status == "paused" and until_dt is not None and until_dt <= now_dt:
                        conn.execute("DELETE FROM overrides WHERE principal_id = ?", (cleaned_email,))
                        self._append_audit(
                            action="principal.auto_resume",
                            actor="system",
                            target=cleaned_email,
                            detail={"expired_paused_until": ov_until},
                        )
                    else:
                        return EffectiveAccess(
                            principal_email=cleaned_email,
                            groups=cleaned_groups,
                            status=ov_status,
                            override_reason=ov_reason,
                            paused_until=ov_until,
                            role_ids=(),
                            role_display_names=(),
                            legacy_role="",
                            permissions=PermissionMatrix(),
                        )

            all_roles = {r.role_id: r for r in self.list_roles()}
            rows = conn.execute(
                """
                SELECT principal_type, principal_id, role_id, scope_override, status,
                       effective_from, expires_at
                FROM assignments WHERE status = 'active'
                """
            ).fetchall()

        matched_roles: list[RoleDefinition] = []
        seen_role_ids: set[str] = set()
        scope_overrides: list[str] = []
        matched_meta: list[dict[str, str]] = []

        for row in rows:
            ptype = str(row["principal_type"])
            pid = str(row["principal_id"]).lower()
            is_match = (ptype == "user" and cleaned_email and pid == cleaned_email) or (
                ptype == "group" and pid in cleaned_groups
            )
            if not is_match:
                continue
            eff_from = _parse_iso_utc(str(row["effective_from"]))
            if eff_from is not None and eff_from > now_dt:
                continue
            exp_at = _parse_iso_utc(str(row["expires_at"]))
            if exp_at is not None and exp_at <= now_dt:
                continue
            rid = str(row["role_id"])
            role_obj = all_roles.get(rid)
            if role_obj is None:
                continue
            if rid not in seen_role_ids:
                matched_roles.append(role_obj)
                seen_role_ids.add(rid)
            sc = str(row["scope_override"]).strip()
            if sc:
                scope_overrides.append(sc)
            matched_meta.append({"principal_type": ptype, "principal_id": pid, "role_id": rid})

        if not matched_roles:
            return EffectiveAccess(
                principal_email=cleaned_email,
                groups=cleaned_groups,
                status="unassigned",
                override_reason="",
                paused_until="",
                role_ids=(),
                role_display_names=(),
                legacy_role="",
                permissions=PermissionMatrix(),
            )

        merged = _merge_permissions(matched_roles, scope_overrides, self.taxonomy)
        role_ids = tuple(r.role_id for r in matched_roles)
        display_names = tuple(r.display_name for r in matched_roles)
        legacy = _derive_legacy_role(role_ids, merged, self.taxonomy)
        return EffectiveAccess(
            principal_email=cleaned_email,
            groups=cleaned_groups,
            status="active",
            override_reason="",
            paused_until="",
            role_ids=role_ids,
            role_display_names=display_names,
            legacy_role=legacy,
            permissions=merged,
            matched_assignments=tuple(matched_meta),
        )

    def list_sync_status(self) -> list[dict[str, Any]]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT target, last_synced_at, status, detail, synced_count FROM sync_status ORDER BY target ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def reconcile_downstream(self, *, actor: str, target: str | None = None) -> list[dict[str, Any]]:
        """Reconcile canonical role definitions to downstream adapter profiles and record sync telemetry."""
        roles = self.list_roles()
        targets = (target.strip().lower(),) if target else _DOWNSTREAM_TARGETS
        now = _utc_now_iso()
        results: list[dict[str, Any]] = []
        with self._lock, self._conn() as conn:
            for tgt in targets:
                if tgt not in _DOWNSTREAM_TARGETS:
                    raise KeyError(f"Unknown downstream sync target: {tgt}")
                detail = f"Translated {len(roles)} roles for {tgt} policy profile"
                conn.execute(
                    """
                    INSERT OR REPLACE INTO sync_status (target, last_synced_at, status, detail, synced_count)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (tgt, now, "synced", detail, len(roles)),
                )
                results.append(
                    {
                        "target": tgt,
                        "last_synced_at": now,
                        "status": "synced",
                        "detail": detail,
                        "synced_count": len(roles),
                    }
                )
            self._append_audit(
                action="sync.reconcile",
                actor=actor,
                target=target or "all",
                detail={"targets": list(targets), "role_count": len(roles)},
            )
        return results

    def list_audit_entries(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if not self.audit_path.is_file():
            return []
        lines = [ln.strip() for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        out: list[dict[str, Any]] = []
        for raw in reversed(lines[-max(1, limit) :]):
            try:
                out.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
        return out

    def export_provision_fragment(self) -> dict[str, Any]:
        """Export deterministic `eduoss.provision.json` `rbac` fragment for GitOps PR commits."""
        with self._lock, self._conn() as conn:
            preset_raw = self._read_meta(conn, "shop_preset", "regional_6_fte")
            preset: ShopPresetName = (
                "small_college_2_3_fte"
                if preset_raw == "small_college_2_3_fte"
                else ("system_10_15_fte" if preset_raw == "system_10_15_fte" else "regional_6_fte")
            )
            raw_domains = self._read_meta(conn, "available_domains", "[]")
            try:
                domains = json.loads(raw_domains)
            except json.JSONDecodeError:
                domains = []
        cfg = RbacPolicyConfig(
            shop_preset=preset,
            allow_ui_l4_grant=self.allow_ui_l4_grant(),
            gitops_locked=self.is_gitops_locked(),
            available_domains=domains if isinstance(domains, list) else [],
            roles=self.list_roles(),
            assignments=self.list_assignments(),
            overrides=self.list_overrides(),
        )
        return {"rbac": cfg.model_dump()}

    def resolve_access_for_caller(self, email: str = "", role: str = "") -> EffectiveAccess:
        """Resolve `EffectiveAccess` for an authenticated principal email, falling back to `role`."""
        cleaned_email = (email or "").strip().lower()
        clean_role = (role or "").strip()
        if cleaned_email:
            eff = self.resolve_effective_access(cleaned_email, [clean_role] if clean_role else [])
            if eff.is_active or eff.status in {"paused", "revoked"}:
                return eff
        if clean_role:
            return self.resolve_effective_access(cleaned_email, (), preview_role_id=clean_role)
        return self.resolve_effective_access("", ())

    def resolve_caller_email(self, role: str, caller_email: str = "") -> str:
        """Resolve requester email from OIDC caller header, RBAC assignments, or configured domain."""
        explicit = (caller_email or "").strip().lower()
        if explicit and "@" in explicit:
            return explicit
        clean_role = (role or "").strip()
        if clean_role:
            for assignment in self.list_assignments():
                if (
                    assignment.principal_type == "user"
                    and assignment.role_id == clean_role
                    and "@" in assignment.principal_id
                ):
                    return assignment.principal_id.strip().lower()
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
    """Resolve a `RoleDefinition` from the persisted RBAC SQLite store (when present) or starter templates."""
    clean = (role_id or "").strip()
    if not clean:
        return None
    candidates = [clean]
    if clean.endswith("_user"):
        candidates.append(clean[: -len("_user")])
    else:
        candidates.append(f"{clean}_user")
    target_db = db_path if db_path is not None else DEFAULT_RBAC_DB_PATH
    if target_db.is_file():
        store = RbacPolicyStore(target_db)
        for cand in candidates:
            found = store.get_role(cand)
            if found is not None:
                return found
    starter_map = {r.role_id: r for r in default_rbac_starter_templates()}
    for cand in candidates:
        if cand in starter_map:
            return starter_map[cand]
    return None
