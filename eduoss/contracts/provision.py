r"""Declarative Pydantic JSON provisioning schema for edu-oss demo & multi-campus deployments (#117)."""

from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

_REPO_ROOT = Path(__file__).resolve().parents[2]

from eduoss.contracts.schema_discovery import SchemaDiscoveryMode
from eduoss.core.env import DEFAULT_EMBED_MODEL, DEFAULT_GEMMA_GPU_MODEL, uses_local_postgres_ods

ProfileName = Literal["ods", "demo-auth", "idp-mfa", "mail-demo", "admin", "ide", "multiuser", "ml", "gpu", "decider"]
SecurityProfile = Literal["demo", "standup"]
SystemRole = Literal["sis_erp", "lms", "crm", "aid", "clearinghouse", "finance_gl", "advancement"]
AuthMode = Literal["none", "env_secret", "docker_secret_file", "oauth2_client_credentials", "sftp_key"]
_SECRET_REF_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$|^/run/secrets/[A-Za-z0-9._-]+$")


def _validate_secret_ref(val: str) -> str:
    cleaned = val.strip()
    if not cleaned:
        return ""
    if not _SECRET_REF_RE.fullmatch(cleaned):
        raise ValueError(
            f"secret_ref {val!r} must be an uppercase env var name (e.g. 'BANNER_DB_PASSWORD') "
            "or '/run/secrets/<name>' path, never a plaintext credential or DSN."
        )
    return cleaned


class AiRuntimeConfig(BaseModel):
    """Conservative single-residency AI defaults, scale-up/down pool sizing, and 5-layer load throttling config."""

    ai_enabled: bool = True
    residency_policy: Literal["single_residency", "pinned_warm"] = "single_residency"
    max_loaded_models: int = Field(default=1, ge=1, le=8)
    num_parallel: int = Field(default=1, ge=1, le=32)
    responder_max_workers: int = Field(default=1, ge=1, le=16)
    keep_alive: str = "0"
    min_ram_for_pinned_gb: float = Field(default=48.0, ge=16.0, le=1024.0)
    ide_ollama_host: str = ""
    ide_ollama_model: str = ""
    ide_num_parallel: int = Field(default=1, ge=1, le=32)
    ide_fim_model: str = ""
    ide_schema_discovery_mode: SchemaDiscoveryMode = "mcp_single"
    embed_model: str = DEFAULT_EMBED_MODEL
    min_ram_per_parallel_slot_gb: float = Field(default=8.0, ge=2.0, le=128.0)
    max_concurrent_per_user: int = Field(default=2, ge=1, le=16)
    rpm_per_user: int = Field(default=12, ge=1, le=600)
    daily_budget_per_user: int = Field(default=200, ge=1, le=10000)
    max_prompt_chars: int = Field(default=2000, ge=64, le=32000)
    cooldown_seconds: float = Field(default=0.0, ge=0.0, le=60.0)
    num_predict: int = Field(default=512, ge=64, le=8192)
    num_ctx: int = Field(default=8192, ge=1024, le=131072)
    ollama_timeout_s: int = Field(default=120, ge=5, le=600)
    duckdb_timeout_s: int = Field(default=15, ge=1, le=120)
    queue_wait_circuit_breaker_s: int = Field(default=180, ge=10, le=3600)


class RuntimeSizingConfig(BaseModel):
    r"""Hardware & runtime sizing parameters for Docker VM, dlt/DuckDB, and Ollama."""

    cpu: int = Field(default=4, ge=2, le=128)
    memory_gb: float = Field(default=12.0, ge=2.0, le=1024.0)
    duckdb_memory_limit: str | None = Field(default=None)
    duckdb_threads: int = Field(default=2, ge=1, le=32)
    dlt_workers: int = Field(default=1, ge=1, le=8)
    seed_scale: Literal["ci", "full"] = "full"
    profiles: list[ProfileName] = Field(default_factory=lambda: ["ods", "demo-auth", "admin", "ide", "mail-demo"])
    pull_policy: Literal["missing", "always", "never"] = "missing"
    ollama_host: str = "http://host.docker.internal:11434"
    ollama_upstream: str = ""
    ollama_model: str = DEFAULT_GEMMA_GPU_MODEL
    allow_cpu_fallback: bool = True
    ai: AiRuntimeConfig = Field(default_factory=AiRuntimeConfig)

    @field_validator("duckdb_memory_limit")
    @classmethod
    def _validate_mem_limit(cls, val: str | None) -> str | None:
        if val is None:
            return None
        cleaned = val.strip().upper()
        if not re.fullmatch(r"\d+(MB|GB|MIB|GIB)", cleaned):
            raise ValueError(f"Invalid duckdb_memory_limit {val!r}; expected e.g. '1200MB' or '2GB'.")
        return cleaned


class CampusEntry(BaseModel):
    r"""Institutional campus entry synchronized to `seed_campuses.csv`."""

    campus_code: str = Field(pattern=r"^[A-Z0-9_]+$")
    campus_name: str = Field(min_length=1)
    institution_code: str = Field(default="INST_01", pattern=r"^[A-Z0-9_]+$")
    ipeds_unitid: str = Field(pattern=r"^\d{6}$")
    opeid: str = Field(pattern=r"^\d{8}$")
    state_campus_code: str = Field(default="ST01", min_length=1)
    is_main_campus: bool = False
    is_online_campus: bool = False
    is_active: bool = True


class SystemConnectorSpec(BaseModel):
    """Declarative upstream campus system connector entry (references secret names, never plaintext)."""

    system_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    system_role: SystemRole
    vendor: str = Field(min_length=1)
    ingestion_target: Literal["lakehouse", "postgres_ods"] = "postgres_ods"
    ingestion_tier: Literal[1, 2, 3] = 3
    host_or_url: str = ""
    auth_mode: AuthMode = "env_secret"
    secret_ref: str = ""
    blackout_windows: list[str] = Field(default_factory=list)
    enabled: bool = True

    @field_validator("secret_ref")
    @classmethod
    def _reject_plaintext_secrets(cls, val: str) -> str:
        return _validate_secret_ref(val)


class IdentityConfig(BaseModel):
    """OIDC / SSO identity provider, MFA enforcement, session store, and RBAC group mapping."""

    issuer_url: str = ""
    client_id: str = "eduoss-portal"
    client_secret_ref: str = "OIDC_CLIENT_SECRET"
    cookie_secret_ref: str = "OAUTH2_PROXY_COOKIE_SECRET"
    group_claim: str = "groups"
    mfa_required: bool = False
    acr_values: str = ""
    allowed_email_domains: list[str] = Field(default_factory=lambda: ["*"])
    session_expire_hours: int = Field(default=8, ge=1, le=72)
    cookie_refresh_minutes: int = Field(default=15, ge=1, le=120)
    backend_logout_url: str = ""
    admin_principals: list[str] = Field(default_factory=lambda: ["admin"])
    role_mappings: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "admin": ["eduoss-admin"],
            "ir_analyst": ["eduoss-ir-analyst"],
            "provost": ["eduoss-provost"],
            "dean_eng": ["eduoss-dean-eng"],
        }
    )

    @field_validator("client_secret_ref", "cookie_secret_ref")
    @classmethod
    def _validate_refs(cls, val: str) -> str:
        return _validate_secret_ref(val)


class BackupStorageConfig(BaseModel):
    """Object storage, backup cadence, cloud S3/IRSA, and asymmetric/KMS encryption settings."""

    cron_expression: str = "0 2 * * *"
    retention_days: int = Field(default=14, ge=1, le=3650)
    gpg_passphrase_secret_ref: str = "BACKUP_GPG_PASSPHRASE"
    s3_endpoint: str = "http://minio:9000"
    s3_use_iam_role: bool = False
    s3_region: str = "us-east-1"
    sse_mode: Literal["", "SSE-S3", "SSE-KMS"] = ""
    bucket_bronze: str = "lakehouse-bronze"
    bucket_silver: str = "lakehouse-silver"
    bucket_gold: str = "lakehouse-gold"
    bucket_backup: str = "lakehouse-backups"
    bucket_ml_features: str = "lakehouse-ml-features"
    bucket_ml_models: str = "lakehouse-ml-models"

    @field_validator("gpg_passphrase_secret_ref")
    @classmethod
    def _validate_gpg_ref(cls, val: str) -> str:
        return _validate_secret_ref(val)


EgressPosture = Literal["standard", "enclave_strict", "airgapped_vdi"]


class SecurityCryptoConfig(BaseModel):
    """Crypto-agility, PQC readiness, internal TLS, egress posture, audit retention, and KMS envelope configuration."""

    crypto_profile: Literal["classical_modern", "pqc_hybrid", "pqc_strict"] = "classical_modern"
    backup_cipher_backend: Literal["gpg", "age", "kms"] | None = None
    egress_posture: EgressPosture = Field(
        default="standard",
        description=(
            "Declarative download and egress posture: 'standard' (VPN + MDM-encrypted laptops), "
            "'enclave_strict' (VPN + managed browser DLP or VDI enclave restricting browser downloads "
            "and routing deliveries through server-side encrypted exports), or 'airgapped_vdi' "
            "(zero-egress VDI enclave with dual-control encrypted export bundles)."
        ),
    )
    internal_tls_enabled: bool = False
    kms_key_id_secret_ref: str = ""
    require_file_secrets: bool = False
    ai_prompt_retention: Literal["redact_blocked", "hash_only", "full"] = "redact_blocked"
    audit_retention_days: int = Field(default=365, ge=1, le=3650)

    @field_validator("kms_key_id_secret_ref")
    @classmethod
    def _validate_kms_ref(cls, val: str) -> str:
        return _validate_secret_ref(val)


class EmailConfig(BaseModel):
    """Inbound/outbound Email-to-Ticket configuration for Frappe Helpdesk & platform relay (#148)."""

    mode: Literal["disabled", "mailpit_demo", "campus_relay"] = "disabled"
    intake_address: str = "ir-helpdesk@eduoss.local"
    auth_method: Literal["Basic", "OAuth"] = "Basic"
    connected_app: str = ""
    imap_host: str = "mailpit"
    imap_port: int = Field(default=1110, ge=1, le=65535)
    use_imap: bool = False
    imap_use_ssl: bool = False
    smtp_host: str = "mailpit"
    smtp_port: int = Field(default=1025, ge=1, le=65535)
    smtp_user: str = ""
    mail_from: str = ""
    smtp_use_starttls: bool = False
    imap_password_secret_ref: str = "EMAIL_IMAP_PASSWORD"
    smtp_password_secret_ref: str = "EMAIL_SMTP_PASSWORD"

    @field_validator("imap_password_secret_ref", "smtp_password_secret_ref")
    @classmethod
    def _validate_email_refs(cls, val: str) -> str:
        return _validate_secret_ref(val)


class NetworkRoutingConfig(BaseModel):
    """Ingress routing style, trusted proxies, custom CA bundle, and outbound proxy settings."""

    routing_mode: Literal["path", "subdomain"] = "path"
    trusted_proxies: list[str] = Field(
        default_factory=lambda: ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.1/32"]
    )
    custom_ca_bundle_path: str = ""
    http_proxy: str = ""
    https_proxy: str = ""
    no_proxy: str = "localhost,127.0.0.1,sis-postgres,minio,openmetadata-server,superset,frappe-frontend"


class ObservabilityConfig(BaseModel):
    """Structured logging, alerting webhook reference, and governance sync strictness."""

    log_format: Literal["json", "text"] = "json"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    alert_webhook_secret_ref: str = ""
    otlp_endpoint: str = ""
    openmetadata_strict_sync: bool = False

    @field_validator("alert_webhook_secret_ref")
    @classmethod
    def _validate_webhook_ref(cls, val: str) -> str:
        return _validate_secret_ref(val)


class OfficeWorkspaceSpec(BaseModel):
    """Role-scoped shared office workspace configuration for multi-user deployments."""

    office_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,31}$")
    display_name: str = Field(default="", max_length=120)
    oidc_groups: list[str] = Field(min_length=1)
    shared_quota_gb: float = Field(default=25.0, ge=1.0, le=2048.0)
    minio_prefix: str = Field(default="")
    pgbouncer_role: str = Field(default="", pattern=r"^$|^[a-z][a-z0-9_]{1,62}$")

    @field_validator("oidc_groups")
    @classmethod
    def _validate_oidc_groups(cls, val: list[str]) -> list[str]:
        cleaned = [g.strip() for g in val if g.strip()]
        if not cleaned:
            raise ValueError("offices[].oidc_groups must contain at least one non-empty group name.")
        return cleaned

    @field_validator("minio_prefix")
    @classmethod
    def _validate_minio_prefix(cls, val: str) -> str:
        cleaned = val.strip().lstrip("/")
        if ".." in cleaned or "\\" in cleaned:
            raise ValueError(f"Unsafe minio_prefix {val!r}: path traversal is forbidden.")
        return cleaned

    @model_validator(mode="after")
    def _apply_defaults(self) -> OfficeWorkspaceSpec:
        if not self.display_name.strip():
            self.display_name = self.office_id.replace("-", " ").replace("_", " ").title()
        if not self.minio_prefix:
            self.minio_prefix = f"offices/{self.office_id}/"
        elif not self.minio_prefix.endswith("/"):
            self.minio_prefix = f"{self.minio_prefix}/"
        return self


class UserQuotaConfig(BaseModel):
    """Per-user cgroups v2, storage, and idle reaping ceilings for spawned IDE containers."""

    max_cpu: float = Field(default=2.0, ge=0.25, le=64.0)
    max_memory_gb: float = Field(default=2.0, ge=0.5, le=128.0)
    pids_limit: int = Field(default=256, ge=32, le=4096)
    private_storage_gb: float = Field(default=10.0, ge=1.0, le=1024.0)
    idle_timeout_minutes: int = Field(default=45, ge=5, le=1440)


class IacTopologyConfig(BaseModel):
    """Enterprise IaC topology, 4-pool node placement, storage classes, and CIS OS-hardening flags."""

    topology_mode: Literal["single_node", "pooled_cluster"] = "single_node"
    workspace_runtime_class: Literal["", "kata", "gvisor"] = ""
    storage_class_rwo: str = Field(default="local-path", min_length=1)
    storage_class_rwx: str = Field(default="longhorn", min_length=1)
    secret_store_name: str = Field(default="eduoss-vault-store", min_length=1)
    secret_store_kind: Literal["ClusterSecretStore", "SecretStore"] = "ClusterSecretStore"
    enable_luks: bool = True
    enable_nftables: bool = True
    enable_auditd: bool = True
    enable_systemd_creds: bool = True
    k8s_namespace: str = Field(default="eduoss", pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
    external_secret_api_version: Literal["external-secrets.io/v1", "external-secrets.io/v1beta1"] = "external-secrets.io/v1"


class AnalystAccessPolicy(BaseModel):
    """Declarative IR Analyst unit-record data perimeter (Portal Settings UI & Senior Analyst tier ready)."""

    enable_superset_analyst_db: bool = True
    include_snapshots_schema: bool = True
    include_silver_schema: bool = True
    allow_student_names_and_contact: bool = True
    allow_birth_date: bool = True
    allow_ssn_hash_join_key: bool = True
    # Standard IR Analyst excludes L4_Restricted (Title IV FinAid, charges/payments, holds, salary, IRB);
    # future configurable Senior Analyst / FinAid Analyst role overrides can enable audited L4 access.
    allow_l4_restricted_tables: bool = False
    allow_analyst_csv_export: bool = True
    senior_analyst_groups: list[str] = Field(default_factory=list)


ConsoleAccessLevel = Literal["none", "read", "write_trigger", "admin"]
DuckdbSchemaLayer = Literal["gold", "semantic", "snapshots", "silver", "quarantine"]
ShopPresetName = Literal["small_college_2_3_fte", "regional_6_fte", "system_10_15_fte"]
IdentityColumnMode = Literal["surrogate_keys_only", "names_and_campus_id_ro"]
_TAXONOMY_TAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,63}$")


class ConsoleAccessMatrix(BaseModel):
    """Axis 1: Per-console access levels across the EduOSS platform."""

    eduai: ConsoleAccessLevel = "none"
    superset: ConsoleAccessLevel = "none"
    helpdesk: ConsoleAccessLevel = "none"
    kanban: ConsoleAccessLevel = "none"
    hub: ConsoleAccessLevel = "none"
    governance: ConsoleAccessLevel = "none"
    cookbook: ConsoleAccessLevel = "none"
    dagster: ConsoleAccessLevel = "none"
    tabularis: ConsoleAccessLevel = "none"
    vscodium: ConsoleAccessLevel = "none"
    mlflow: ConsoleAccessLevel = "none"
    minio: ConsoleAccessLevel = "none"
    projects: ConsoleAccessLevel = "none"
    settings: ConsoleAccessLevel = "none"


class DataPerimeterMatrix(BaseModel):
    """Axis 2: Read-only sensitivity ceiling, practical FERPA record/masking gates, modular domains, and RLS."""

    sensitivity_ceiling: str = Field(default="L2_Internal", min_length=2, max_length=64)
    allow_ferpa_student_records: bool = False
    data_domains: list[str] = Field(default_factory=lambda: ["all"])
    rls_scope: str = Field(default="all", min_length=1, max_length=96)
    allowed_duckdb_schemas: list[DuckdbSchemaLayer] = Field(
        default_factory=lambda: ["gold", "semantic"]
    )
    ferpa_small_cell_suppressed: bool = True
    identity_columns: IdentityColumnMode = "surrogate_keys_only"
    allow_pii_working_keys: bool = False
    allow_bulk_export: Literal["none", "aggregate_l2", "unit_record_l3"] = "none"

    @field_validator("sensitivity_ceiling")
    @classmethod
    def _validate_taxonomy_tag(cls, val: str) -> str:
        cleaned = val.strip()
        if not _TAXONOMY_TAG_RE.fullmatch(cleaned):
            raise ValueError(
                f"Invalid sensitivity tag {val!r}: must match ^[A-Za-z][A-Za-z0-9_-]{{1,63}}$."
            )
        return cleaned

    @field_validator("data_domains")
    @classmethod
    def _validate_data_domains(cls, val: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in val:
            tok = raw.strip().lower()
            if not tok:
                continue
            if not re.fullmatch(r"all|[a-z][a-z0-9_-]{1,48}", tok):
                raise ValueError(
                    f"Invalid data domain token {raw!r}: must be 'all' or a lowercase slug."
                )
            if tok not in seen:
                cleaned.append(tok)
                seen.add(tok)
        return cleaned or ["all"]


class WorkflowGatesMatrix(BaseModel):
    """Axis 3: Statutory/governance workflow authorities and scoped office desks/queues."""

    statutory_trigger: bool = False
    statutory_download: bool = False
    statutory_approve: bool = False
    restatement_dual_approve: bool = False
    quarantine_resolve: bool = False
    ml_promote: bool = False
    ai_algorithms_sandbox_author: bool = False
    dbt_deploy: bool = False
    cookbook_publish: bool = False
    cookbook_offices: list[str] = Field(default_factory=list)
    helpdesk_queues: list[str] = Field(default_factory=list)


class WorkspaceProfileMatrix(BaseModel):
    """Axis 4: Compute, database studio, S3 IAM, and EduAI quota profiles."""

    tabularis_tier: Literal["none", "bi_ro", "analyst_ro", "admin_rw"] = "none"
    vscodium_profile: Literal["none", "analyst_notebooks", "engineer_full"] = "none"
    minio_policy: Literal["none", "statutory_download", "ml_rw", "admin"] = "none"
    eduai_quota_tier: Literal["none", "standard", "analyst", "unlimited"] = "standard"


class PermissionMatrix(BaseModel):
    """Four orthogonal composable permission axes defining any custom or template platform role."""

    consoles: ConsoleAccessMatrix = Field(default_factory=ConsoleAccessMatrix)
    data_perimeter: DataPerimeterMatrix = Field(default_factory=DataPerimeterMatrix)
    workflows: WorkflowGatesMatrix = Field(default_factory=WorkflowGatesMatrix)
    workspaces: WorkspaceProfileMatrix = Field(default_factory=WorkspaceProfileMatrix)


class RoleDefinition(BaseModel):
    """Canonical platform role definition (single display name translated invisibly to downstream apps)."""

    role_id: str = Field(..., pattern=r"^[a-z][a-z0-9_-]{1,48}$")
    display_name: str = Field(..., min_length=2, max_length=64)
    description: str = ""
    is_system: bool = False
    permissions: PermissionMatrix = Field(default_factory=PermissionMatrix)

    @model_validator(mode="after")
    def _enforce_analyst_l4_readonly(self) -> RoleDefinition:
        if not self.is_system and self.permissions.workspaces.tabularis_tier == "admin_rw":
            raise ValueError(
                f"Role {self.role_id!r} cannot hold tabularis_tier='admin_rw'; "
                "analytical roles are strictly read-only on L3/L4 data (only Dagster ELT and Admin DBA write upstream)."
            )
        return self


class PrincipalAssignment(BaseModel):
    """Many-to-many assignment binding a user email or campus IdP group to a platform role."""

    principal_type: Literal["user", "group"]
    principal_id: str = Field(..., min_length=1, max_length=160)
    role_id: str = Field(..., pattern=r"^[a-z][a-z0-9_-]{1,48}$")
    scope_override: str = ""
    status: Literal["active", "paused", "revoked"] = "active"
    effective_from: str = ""
    expires_at: str = ""
    reason: str = ""


class PrincipalOverride(BaseModel):
    """Global per-user Pause/Revoke kill-switch overriding all direct and IdP group grants."""

    principal_id: str = Field(..., min_length=1, max_length=160)
    status: Literal["paused", "revoked"]
    paused_until: str = ""
    reason: str = Field(..., min_length=3, max_length=320)
    updated_by: str = ""
    updated_at_utc: str = ""


class RbacPolicyConfig(BaseModel):
    """Declarative composable RBAC configuration supporting arbitrary campus roles and modular data domains."""

    shop_preset: ShopPresetName = "regional_6_fte"
    allow_ui_l4_grant: bool = True
    gitops_locked: bool = False
    available_domains: list[str] = Field(default_factory=list)
    roles: list[RoleDefinition] = Field(default_factory=list)
    assignments: list[PrincipalAssignment] = Field(default_factory=list)
    overrides: list[PrincipalOverride] = Field(default_factory=list)


def default_rbac_starter_templates(preset: ShopPresetName = "regional_6_fte") -> list[RoleDefinition]:
    """Return lean canonical starter RoleDefinitions; campuses compose specialized roles via the 4-axis matrix."""
    admin_role = RoleDefinition(
        role_id="admin",
        display_name="Admin",
        description="Platform administration, /settings/ custody, DBA maintenance, and break-glass.",
        is_system=True,
        permissions=PermissionMatrix(
            consoles=ConsoleAccessMatrix(
                eduai="admin", superset="admin", helpdesk="admin", kanban="admin", hub="admin",
                governance="admin", cookbook="admin", dagster="admin", tabularis="admin",
                vscodium="admin", mlflow="admin", minio="admin", projects="admin", settings="admin",
            ),
            data_perimeter=DataPerimeterMatrix(
                sensitivity_ceiling="L4_Restricted",
                allow_ferpa_student_records=True,
                data_domains=["all"],
                rls_scope="all",
                allowed_duckdb_schemas=["gold", "semantic", "snapshots", "silver", "quarantine"],
                ferpa_small_cell_suppressed=False,
                identity_columns="names_and_campus_id_ro",
                allow_pii_working_keys=True,
                allow_bulk_export="unit_record_l3",
            ),
            workflows=WorkflowGatesMatrix(
                statutory_trigger=True, statutory_download=True, statutory_approve=True,
                restatement_dual_approve=True, quarantine_resolve=True, ml_promote=True,
                ai_algorithms_sandbox_author=True, dbt_deploy=True, cookbook_publish=True,
                cookbook_offices=["all"], helpdesk_queues=["all"],
            ),
            workspaces=WorkspaceProfileMatrix(
                tabularis_tier="admin_rw", vscodium_profile="engineer_full",
                minio_policy="admin", eduai_quota_tier="unlimited",
            ),
        ),
    )
    ir_analyst_role = RoleDefinition(
        role_id="ir_analyst_user",
        display_name="IR Analyst",
        description="Read-only unit-record access up to L4 across authorized domains, dbt/Dagster ELT, Tabularis RO, VSCodium, and Cookbook authoring.",
        is_system=False,
        permissions=PermissionMatrix(
            consoles=ConsoleAccessMatrix(
                eduai="write_trigger", superset="write_trigger", helpdesk="write_trigger",
                kanban="write_trigger", hub="write_trigger", governance="write_trigger",
                cookbook="write_trigger", dagster="write_trigger", tabularis="read",
                vscodium="write_trigger", mlflow="write_trigger", minio="none",
                projects="write_trigger", settings="none",
            ),
            data_perimeter=DataPerimeterMatrix(
                sensitivity_ceiling="L4_Restricted",
                allow_ferpa_student_records=True,
                data_domains=["all"],
                rls_scope="all",
                allowed_duckdb_schemas=["gold", "semantic", "snapshots", "silver", "quarantine"],
                ferpa_small_cell_suppressed=False,
                identity_columns="names_and_campus_id_ro",
                allow_pii_working_keys=True,
                allow_bulk_export="unit_record_l3",
            ),
            workflows=WorkflowGatesMatrix(
                statutory_trigger=True, statutory_download=True, statutory_approve=False,
                restatement_dual_approve=True, quarantine_resolve=True, ml_promote=True,
                dbt_deploy=True, cookbook_publish=True, cookbook_offices=["all"],
                helpdesk_queues=["ir-core-analytics"],
            ),
            workspaces=WorkspaceProfileMatrix(
                tabularis_tier="analyst_ro", vscodium_profile="engineer_full",
                minio_policy="ml_rw", eduai_quota_tier="analyst",
            ),
        ),
    )
    provost_role = RoleDefinition(
        role_id="provost_user",
        display_name="Provost",
        description="Executive campus-wide BI dashboards, EduAI, governance glossary, and Cookbook read access.",
        is_system=False,
        permissions=PermissionMatrix(
            consoles=ConsoleAccessMatrix(
                eduai="read", superset="read", helpdesk="write_trigger", kanban="none", hub="none",
                governance="read", cookbook="read", dagster="none", tabularis="none",
                vscodium="none", mlflow="none", minio="none", projects="none", settings="none",
            ),
            data_perimeter=DataPerimeterMatrix(
                sensitivity_ceiling="L2_Internal",
                data_domains=["all"],
                rls_scope="all",
                allowed_duckdb_schemas=["gold", "semantic"],
                ferpa_small_cell_suppressed=True,
                identity_columns="surrogate_keys_only",
                allow_pii_working_keys=False,
                allow_bulk_export="aggregate_l2",
            ),
            workflows=WorkflowGatesMatrix(statutory_approve=True),
            workspaces=WorkspaceProfileMatrix(eduai_quota_tier="standard"),
        ),
    )
    dean_role = RoleDefinition(
        role_id="dean_eng_user",
        display_name="Dean (ENG)",
        description="College-scoped BI and EduAI with automatic RLS (college:ENG) and n < 10 FERPA suppression.",
        is_system=False,
        permissions=PermissionMatrix(
            consoles=ConsoleAccessMatrix(
                eduai="read", superset="read", helpdesk="write_trigger", kanban="none", hub="none",
                governance="none", cookbook="read", dagster="none", tabularis="none",
                vscodium="none", mlflow="none", minio="none", projects="none", settings="none",
            ),
            data_perimeter=DataPerimeterMatrix(
                sensitivity_ceiling="L2_Internal",
                data_domains=["all"],
                rls_scope="college:ENG",
                allowed_duckdb_schemas=["gold", "semantic"],
                ferpa_small_cell_suppressed=True,
                identity_columns="surrogate_keys_only",
                allow_pii_working_keys=False,
                allow_bulk_export="none",
            ),
            workflows=WorkflowGatesMatrix(),
            workspaces=WorkspaceProfileMatrix(eduai_quota_tier="standard"),
        ),
    )
    if preset == "small_college_2_3_fte":
        return [admin_role, ir_analyst_role, provost_role]

    auditor_role = RoleDefinition(
        role_id="internal_auditor",
        display_name="Auditor",
        description="Read-only governance catalog, compliance packets, and tamper-evident audit ledgers.",
        is_system=False,
        permissions=PermissionMatrix(
            consoles=ConsoleAccessMatrix(
                eduai="none", superset="read", helpdesk="read", kanban="none", hub="none",
                governance="read", cookbook="read", dagster="none", tabularis="none",
                vscodium="none", mlflow="none", minio="none", projects="read", settings="none",
            ),
            data_perimeter=DataPerimeterMatrix(
                sensitivity_ceiling="L1_Public",
                data_domains=["all"],
                rls_scope="all",
                allowed_duckdb_schemas=["gold", "semantic"],
                ferpa_small_cell_suppressed=True,
                identity_columns="surrogate_keys_only",
                allow_pii_working_keys=False,
                allow_bulk_export="none",
            ),
            workflows=WorkflowGatesMatrix(),
            workspaces=WorkspaceProfileMatrix(eduai_quota_tier="none"),
        ),
    )
    return [admin_role, ir_analyst_role, provost_role, dean_role, auditor_role]


def hydrate_legacy_rbac_from_provision(cfg: EduossProvisionConfig) -> RbacPolicyConfig:
    """Hydrate composable RbacPolicyConfig automatically from legacy 4-role IdentityConfig if rbac.roles is empty."""
    if cfg.rbac.roles:
        return cfg.rbac
    roles = default_rbac_starter_templates(cfg.rbac.shop_preset)
    legacy_key_map: dict[Literal["admin", "ir_analyst", "provost", "dean_eng"], str] = {
        "admin": "admin",
        "provost": "provost_user",
        "ir_analyst": "ir_analyst_user",
        "dean_eng": "dean_eng_user",
    }
    assignments: list[PrincipalAssignment] = list(cfg.rbac.assignments)
    seen: set[tuple[str, str, str]] = {
        (a.principal_type, a.principal_id.lower(), a.role_id) for a in assignments
    }
    for legacy_key, target_role_id in legacy_key_map.items():
        for grp in cfg.identity.role_mappings.get(legacy_key, []):
            cleaned = grp.strip().lower()
            if cleaned and ("group", cleaned, target_role_id) not in seen:
                assignments.append(
                    PrincipalAssignment(
                        principal_type="group",
                        principal_id=cleaned,
                        role_id=target_role_id,
                    )
                )
                seen.add(("group", cleaned, target_role_id))
    return cfg.rbac.model_copy(update={"roles": roles, "assignments": assignments})


class EduossProvisionConfig(BaseModel):
    """Top-level declarative provisioning manifest (`eduoss.provision.json`)."""

    schema_ref: str | None = Field(default=None, alias="$schema")
    schema_version: Literal["1.0"] = "1.0"
    mode: Literal["demo", "sandbox", "production"] = "demo"
    security_profile: SecurityProfile | None = None
    source_mode: Literal["synthetic", "campus"] = "synthetic"
    calendar_system: Literal["SEMESTER", "QUARTER", "TRIMESTER"] = "SEMESTER"
    fiscal_year_start_month: int = Field(default=7, ge=1, le=12)
    domain: str = Field(default="localhost", min_length=1)
    tls_mode: str = Field(default="internal", min_length=1)
    ingress_mode: Literal["caddy_internal", "caddy_acme", "tailscale"] = "caddy_internal"
    acme_email: str = "admin@eduoss.local"
    runtime: RuntimeSizingConfig = Field(default_factory=RuntimeSizingConfig)
    identity: IdentityConfig = Field(default_factory=IdentityConfig)
    backup: BackupStorageConfig = Field(default_factory=BackupStorageConfig)
    security: SecurityCryptoConfig = Field(default_factory=SecurityCryptoConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    network: NetworkRoutingConfig = Field(default_factory=NetworkRoutingConfig)
    observability: ObservabilityConfig = Field(default_factory=ObservabilityConfig)
    campuses: list[CampusEntry] = Field(default_factory=list)
    systems: list[SystemConnectorSpec] = Field(default_factory=list)
    offices: list[OfficeWorkspaceSpec] = Field(default_factory=list)
    user_quotas: UserQuotaConfig = Field(default_factory=UserQuotaConfig)
    analyst_access: AnalystAccessPolicy = Field(default_factory=AnalystAccessPolicy)
    rbac: RbacPolicyConfig = Field(default_factory=RbacPolicyConfig)
    iac: IacTopologyConfig = Field(default_factory=IacTopologyConfig)

    model_config = {"populate_by_name": True}

    @field_validator("domain")
    @classmethod
    def _normalize_domain(cls, v: str) -> str:
        return v.strip().lower() or "localhost"

    @model_validator(mode="after")
    def _validate_topology(self) -> EduossProvisionConfig:
        if self.mode == "demo" and self.source_mode == "campus":
            raise ValueError(
                "mode='demo' is reserved for source_mode='synthetic'. "
                "Use mode='sandbox' or 'production' for source_mode='campus'."
            )
        effective_sec = self.security_profile or ("standup" if self.mode == "production" else "demo")
        if self.mode == "production" and effective_sec != "standup":
            raise ValueError("mode='production' requires security_profile='standup'.")
        if (self.mode == "production" or effective_sec == "standup") and "demo-auth" in self.runtime.profiles:
            raise ValueError("mode='production' / security_profile='standup' forbids 'demo-auth' in runtime.profiles.")
        if effective_sec == "standup" and "*" in [d.strip() for d in self.identity.allowed_email_domains]:
            raise ValueError("security_profile='standup' forbids wildcard '*' in identity.allowed_email_domains.")
        if (self.mode == "production" or effective_sec == "standup") and (
            self.email.mode == "mailpit_demo" or "mail-demo" in self.runtime.profiles
        ):
            raise ValueError("security_profile='standup' / mode='production' forbids mailpit_demo / mail-demo profile.")
        codes = [c.campus_code for c in self.campuses]
        if len(codes) != len(set(codes)):
            raise ValueError("campuses[].campus_code values must be unique.")
        if sum(1 for c in self.campuses if c.is_main_campus) > 1:
            raise ValueError("At most one campus may set is_main_campus=true.")
        sys_ids = [s.system_id for s in self.systems]
        if len(sys_ids) != len(set(sys_ids)):
            raise ValueError("systems[].system_id values must be unique.")
        office_ids = [o.office_id for o in self.offices]
        if len(office_ids) != len(set(office_ids)):
            raise ValueError("offices[].office_id values must be unique.")
        if self.runtime.ai.residency_policy == "pinned_warm" and self.runtime.memory_gb < self.runtime.ai.min_ram_for_pinned_gb:
            raise ValueError(
                f"runtime.ai.residency_policy='pinned_warm' requires runtime.memory_gb >= {self.runtime.ai.min_ram_for_pinned_gb} "
                f"(got {self.runtime.memory_gb} GB)."
            )
        ai = self.runtime.ai
        total_slots = (
            (ai.responder_max_workers + ai.ide_num_parallel)
            if ai.ide_ollama_host.strip()
            else max(ai.num_parallel, ai.responder_max_workers, ai.ide_num_parallel)
        )
        if ai.ai_enabled and total_slots > 1:
            req_mem = round(total_slots * ai.min_ram_per_parallel_slot_gb, 1)
            if self.runtime.memory_gb < req_mem:
                raise ValueError(
                    f"Concurrent AI slots ({total_slots}) require runtime.memory_gb >= {req_mem} GB "
                    f"at {ai.min_ram_per_parallel_slot_gb} GB/slot (got {self.runtime.memory_gb} GB)."
                )
        if self.source_mode == "campus":
            if not self.campuses:
                raise ValueError("source_mode='campus' requires at least one entry in campuses[].")
            active_sis = [s for s in self.systems if s.enabled and s.system_role == "sis_erp"]
            if not active_sis:
                raise ValueError("source_mode='campus' requires at least one enabled system with system_role='sis_erp'.")
        return self


def recommend_ai_runtime_limits(
    memory_gb: float,
    *,
    min_ram_per_slot_gb: float = 8.0,
    min_ram_for_pinned_gb: float = 48.0,
) -> dict[str, int | str]:
    """Compute conservative hardware-backed AI concurrency ceilings for provisioning and `/settings/`."""
    mem = max(0.0, float(memory_gb))
    slot_ram = max(2.0, float(min_ram_per_slot_gb))
    max_slots = max(1, min(32, int(mem // slot_ram) or 1))
    pinned = mem >= float(min_ram_for_pinned_gb) and max_slots >= 2
    responders = 1 if max_slots < 3 else min(4, max(2, max_slots // 3))
    ide_coders = max(1, max_slots - responders) if max_slots >= 3 else 1
    return {
        "max_total_slots": max_slots,
        "recommended_residency": "pinned_warm" if pinned else "single_residency",
        "recommended_responders": responders,
        "recommended_ide_coders": ide_coders,
    }


def load_provision_config(path: Path) -> EduossProvisionConfig:
    """Load and Pydantic-validate an `eduoss.provision.json` file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return EduossProvisionConfig.model_validate(raw)


def resolve_profiles(
    base_profiles: list[ProfileName],
    detected_mem_gib: float | None = None,
    configured_mem_gb: float | None = None,
) -> tuple[ProfileName, ...]:
    """Resolve effective Compose profiles, auto-enabling `ml` on >=10 GiB hosts when not excluded."""
    ordered: list[ProfileName] = []
    for p in base_profiles:
        if p not in ordered:
            ordered.append(p)
    effective_mem = detected_mem_gib if detected_mem_gib is not None else configured_mem_gb
    if effective_mem is not None and effective_mem >= 10.0 and "ml" not in ordered:
        ordered.append("ml")
    return tuple(ordered)


def provision_to_env_overrides(
    cfg: EduossProvisionConfig,
    detected_mem_gib: float | None = None,
) -> dict[str, str]:
    """Translate a validated `EduossProvisionConfig` into `.env` / Compose environment variables."""
    base_profiles: list[ProfileName] = list(cfg.runtime.profiles)
    if cfg.email.mode == "mailpit_demo" and "mail-demo" not in base_profiles:
        base_profiles.append("mail-demo")
    active_sis = next((s for s in cfg.systems if s.enabled and s.system_role == "sis_erp"), None)
    default_target = active_sis.ingestion_target if active_sis else "postgres_ods"
    source_targets = {
        s.vendor.strip().lower(): s.ingestion_target
        for s in cfg.systems
        if s.enabled and s.vendor.strip()
    }
    need_local_ods = uses_local_postgres_ods(
        {
            "SOURCE_MODE": cfg.source_mode,
            "INGESTION_TARGET": default_target,
            "EDUOSS_SOURCE_TARGETS_JSON": json.dumps(source_targets, sort_keys=True),
        }
    )
    if need_local_ods and "ods" not in base_profiles:
        base_profiles.insert(0, "ods")
    elif not need_local_ods and "ods" in base_profiles:
        base_profiles = [p for p in base_profiles if p != "ods"]

    profiles = resolve_profiles(
        base_profiles,
        detected_mem_gib=detected_mem_gib,
        configured_mem_gb=cfg.runtime.memory_gb,
    )
    all_blackouts: list[str] = []
    for sys_spec in cfg.systems:
        if sys_spec.enabled:
            for bw in sys_spec.blackout_windows:
                if bw and bw not in all_blackouts:
                    all_blackouts.append(bw)

    from eduoss.core.crypto import resolve_crypto_policy

    effective_sec = cfg.security_profile or ("standup" if cfg.mode == "production" else "demo")
    mfa_req = cfg.identity.mfa_required or (effective_sec == "standup")
    crypto_pol = resolve_crypto_policy(cfg.security.crypto_profile)
    backup_cipher = cfg.security.backup_cipher_backend or crypto_pol.backup_cipher_backend
    base_url = f"https://{cfg.domain}"
    sub_mode = cfg.network.routing_mode == "subdomain" and cfg.domain not in {"localhost", "127.0.0.1"}

    def _svc_url(path_suffix: str, sub: str) -> str:
        return f"https://{sub}.{cfg.domain}" if sub_mode else f"{base_url}{path_suffix}"

    allowed_domains = [d.strip() for d in cfg.identity.allowed_email_domains if d.strip()]
    principal_domain = next((d for d in allowed_domains if d != "*"), cfg.domain)
    mail_from_addr = cfg.email.mail_from.strip() or cfg.email.intake_address

    admin_groups = [g.strip() for g in cfg.identity.role_mappings.get("admin", ["eduoss-admin"]) if g.strip()]
    analyst_groups = [g.strip() for g in cfg.identity.role_mappings.get("ir_analyst", ["eduoss-ir-analyst"]) if g.strip()]
    provost_groups = [g.strip() for g in cfg.identity.role_mappings.get("provost", ["eduoss-provost"]) if g.strip()]
    office_groups = [g.strip() for off in cfg.offices for g in off.oidc_groups if g.strip()]
    ide_groups = list(dict.fromkeys([*admin_groups, *analyst_groups, *office_groups]))
    ops_groups = list(dict.fromkeys([*admin_groups, *analyst_groups]))
    gov_groups = list(dict.fromkeys([*admin_groups, *analyst_groups, *provost_groups, *office_groups]))
    ide_group_regex = "(?i)(^|[ ,])(" + "|".join(re.escape(g) for g in ide_groups) + ")([ ,]|$)" if ide_groups else "(?i)(^|[ ,])eduoss-(admin|ir-analyst)([ ,]|$)"
    ops_group_regex = "(?i)(^|[ ,])(" + "|".join(re.escape(g) for g in ops_groups) + ")([ ,]|$)" if ops_groups else "(?i)(^|[ ,])eduoss-(admin|ir-analyst)([ ,]|$)"
    gov_group_regex = "(?i)(^|[ ,])(" + "|".join(re.escape(g) for g in gov_groups) + ")([ ,]|$)" if gov_groups else "(?i)(^|[ ,])eduoss-(admin|ir-analyst|provost)([ ,]|$)"
    analyst_or_office_groups = list(dict.fromkeys([*analyst_groups, *office_groups]))
    analyst_group_regex = (
        "(?i)(^|[ ,])(" + "|".join(re.escape(g) for g in analyst_or_office_groups) + ")([ ,]|$)"
        if analyst_or_office_groups
        else "(?i)(^|[ ,])eduoss-ir-analyst([ ,]|$)"
    )
    admin_group_regex = (
        "(?i)(^|[ ,])(" + "|".join(re.escape(g) for g in admin_groups) + ")([ ,]|$)"
        if admin_groups
        else "(?i)(^|[ ,])eduoss-admin([ ,]|$)"
    )
    is_multiuser = "multiuser" in profiles
    om_admins = [p.strip() for p in cfg.identity.admin_principals if p.strip()] or ["admin"]
    om_admins_str = "[" + ",".join(om_admins) + "]"

    env_map: dict[str, str] = {
        "EDUOSS_ENV": cfg.mode,
        "EDUOSS_SECURITY_PROFILE": effective_sec,
        "EDUOSS_REQUIRE_MFA": "true" if mfa_req else "false",
        "EDUOSS_CRYPTO_PROFILE": crypto_pol.profile,
        "EDUOSS_TLS_MIN_PROTOCOL": crypto_pol.min_tls_protocol,
        "EDUOSS_TLS_CURVES": " ".join(crypto_pol.tls_curves),
        "EDUOSS_BACKUP_CIPHER_BACKEND": backup_cipher,
        "EDUOSS_EGRESS_POSTURE": cfg.security.egress_posture,
        "EDUOSS_AUDIT_HASH_ALG": crypto_pol.audit_hash_algorithm,
        "OM_PREFERRED_JWS": crypto_pol.oidc_jws_algs[0],
        "EDUOSS_INTERNAL_TLS": "true" if cfg.security.internal_tls_enabled else "false",
        "EDUOSS_REQUIRE_FILE_SECRETS": "true" if cfg.security.require_file_secrets else "false",
        "EDUOSS_AI_PROMPT_RETENTION": cfg.security.ai_prompt_retention,
        "EDUOSS_AUDIT_RETENTION_DAYS": str(cfg.security.audit_retention_days),
        "SOURCE_MODE": cfg.source_mode,
        "SOURCE_ERP": active_sis.vendor.lower() if (cfg.source_mode == "campus" and active_sis) else "",
        "INGESTION_TARGET": default_target,
        "EDUOSS_SOURCE_TARGETS_JSON": json.dumps(source_targets, separators=(",", ":"), sort_keys=True) if source_targets else "",
        "INGESTION_TIER": str(active_sis.ingestion_tier if active_sis else 3),
        "EDUOSS_CALENDAR_SYSTEM": cfg.calendar_system,
        "EDUOSS_FISCAL_YEAR_START_MONTH": str(cfg.fiscal_year_start_month),
        "EDUOSS_DOMAIN": cfg.domain,
        "EDUOSS_SITE_ADDRESS": f"{cfg.domain}:443" if cfg.ingress_mode == "tailscale" else cfg.domain,
        "EDUOSS_TLS_MODE": cfg.tls_mode,
        "EDUOSS_INGRESS_MODE": cfg.ingress_mode,
        "EDUOSS_ACME_EMAIL": cfg.acme_email,
        "EDUOSS_BASE_URL": base_url,
        "COOKBOOK_PUBLIC_URL": _svc_url("/cookbook", "cookbook"),
        "SUPERSET_PUBLIC_URL": _svc_url("/superset", "superset"),
        "FRAPPE_PUBLIC_URL": _svc_url("/helpdesk", "helpdesk"),
        "OPENMETADATA_PUBLIC_URL": _svc_url("/governance", "governance"),
        "DAGSTER_PUBLIC_URL": _svc_url("/dagster", "dagster"),
        "EDUAI_PUBLIC_URL": _svc_url("/eduai", "eduai"),
        "MLFLOW_PUBLIC_URL": _svc_url("/mlflow", "mlflow"),
        "TABULARIS_PUBLIC_URL": f"https://dba.{cfg.domain}" if sub_mode else base_url,
        "TABULARIS_ALLOWED_ORIGINS": f"https://dba.{cfg.domain},{base_url}" if sub_mode else base_url,
        "OM_OIDC_CALLBACK_URL": f"{_svc_url('/governance', 'governance')}/callback",
        "OM_PRINCIPAL_DOMAIN": principal_domain,
        "OAUTH2_PROXY_REDIRECT_URL": (
            f"https://auth.{cfg.domain}/oauth2/callback" if sub_mode else f"{base_url}/oauth2/callback"
        ),
        "OAUTH2_PROXY_COOKIE_DOMAINS": f".{cfg.domain}" if sub_mode else "",
        "OAUTH2_PROXY_WHITELIST_DOMAINS": f".{cfg.domain}" if sub_mode else "",
        "OAUTH2_PROXY_SSL_INSECURE_SKIP_VERIFY": "true" if cfg.ingress_mode == "caddy_internal" else "false",
        "EDUOSS_PULL_POLICY": cfg.runtime.pull_policy,
        "COMPOSE_PROFILES": ",".join(profiles),
        "EDUOSS_VM_CPU": str(cfg.runtime.cpu),
        "EDUOSS_VM_MEMORY_GB": str(cfg.runtime.memory_gb),
        "EDUOSS_DUCKDB_THREADS": str(cfg.runtime.duckdb_threads),
        "EDUOSS_DLT_WORKERS": str(cfg.runtime.dlt_workers),
        "OLLAMA_HOST": cfg.runtime.ollama_host,
        "OLLAMA_MODEL": cfg.runtime.ollama_model,
        "EDUOSS_ALLOW_CPU_FALLBACK": "true" if cfg.runtime.allow_cpu_fallback else "false",
        "EDUOSS_ROUTING_MODE": cfg.network.routing_mode,
        "TABULARIS_TRUSTED_PROXIES": ",".join(cfg.network.trusted_proxies),
        "EDUOSS_MULTIUSER_ENABLED": "true" if is_multiuser else "false",
        "EDUOSS_WORKSPACE_BROKER_UPSTREAM": "workspace-broker:8090",
        "EDUOSS_IDE_UPSTREAM": "workspace-broker:8090" if is_multiuser else "vscodium:8080",
        "EDUOSS_DBA_ADMIN_UPSTREAM": "workspace-broker:8091" if is_multiuser else "tabularis:8080",
        "EDUOSS_DBA_ANALYST_UPSTREAM": "workspace-broker:8091" if is_multiuser else "tabularis-analyst:8080",
        "EDUOSS_ADMIN_GROUPS": ",".join(g.lower() for g in admin_groups),
        "EDUOSS_IDE_GROUPS": ",".join(g.lower() for g in ide_groups),
        "EDUOSS_IDE_GROUP_REGEX": ide_group_regex,
        "EDUOSS_OPS_GROUP_REGEX": ops_group_regex,
        "EDUOSS_GOV_GROUP_REGEX": gov_group_regex,
        "EDUOSS_ADMIN_GROUP_REGEX": admin_group_regex,
        "EDUOSS_ANALYST_GROUP_REGEX": analyst_group_regex,
        "OIDC_ROLE_MAPPING_JSON": json.dumps(cfg.identity.role_mappings, separators=(",", ":")),
        "OM_ADMIN_PRINCIPALS": om_admins_str,
        "OM_USE_ROLES_FROM_PROVIDER": "true" if effective_sec == "standup" else "false",
        "EDUOSS_OFFICES_JSON": json.dumps([o.model_dump() for o in cfg.offices], separators=(",", ":")),
        "EDUOSS_USER_MAX_CPU": str(cfg.user_quotas.max_cpu),
        "EDUOSS_USER_MAX_MEMORY_GB": str(cfg.user_quotas.max_memory_gb),
        "EDUOSS_USER_PIDS_LIMIT": str(cfg.user_quotas.pids_limit),
        "EDUOSS_USER_PRIVATE_STORAGE_GB": str(cfg.user_quotas.private_storage_gb),
        "EDUOSS_USER_IDLE_TIMEOUT_MINUTES": str(cfg.user_quotas.idle_timeout_minutes),
        "EDUOSS_TOPOLOGY_MODE": cfg.iac.topology_mode,
        "EDUOSS_WORKSPACE_RUNTIME_CLASS": cfg.iac.workspace_runtime_class,
        "EDUOSS_ENABLE_AI": "true" if cfg.runtime.ai.ai_enabled else "false",
        "EDUOSS_EDUAI_ENABLED": "true" if cfg.runtime.ai.ai_enabled else "false",
        "EDUOSS_AI_RESIDENCY_POLICY": cfg.runtime.ai.residency_policy,
        "OLLAMA_MAX_LOADED_MODELS": str(
            1 if cfg.runtime.ai.residency_policy == "single_residency" else max(2, cfg.runtime.ai.max_loaded_models)
        ),
        "OLLAMA_NUM_PARALLEL": str(
            1 if cfg.runtime.ai.residency_policy == "single_residency" else max(1, cfg.runtime.ai.num_parallel)
        ),
        "OLLAMA_KEEP_ALIVE": "0" if cfg.runtime.ai.residency_policy == "single_residency" else cfg.runtime.ai.keep_alive,
        "EDUOSS_AI_MAX_WORKERS": str(cfg.runtime.ai.responder_max_workers),
        "EDUOSS_IDE_OLLAMA_HOST": cfg.runtime.ai.ide_ollama_host.strip(),
        "EDUOSS_IDE_OLLAMA_MODEL": cfg.runtime.ai.ide_ollama_model.strip(),
        "EDUOSS_IDE_OLLAMA_NUM_PARALLEL": str(cfg.runtime.ai.ide_num_parallel),
        "EDUOSS_IDE_FIM_MODEL": cfg.runtime.ai.ide_fim_model.strip(),
        "EDUOSS_IDE_SCHEMA_DISCOVERY_MODE": cfg.runtime.ai.ide_schema_discovery_mode,
        "EDUOSS_RAG_EMBED_MODEL": cfg.runtime.ai.embed_model.strip() or DEFAULT_EMBED_MODEL,
        "EDUOSS_AI_USER_MAX_CONCURRENT": str(cfg.runtime.ai.max_concurrent_per_user),
        "EDUOSS_AI_USER_RPM": str(cfg.runtime.ai.rpm_per_user),
        "EDUOSS_AI_USER_DAILY_BUDGET": str(cfg.runtime.ai.daily_budget_per_user),
        "EDUOSS_AI_MAX_PROMPT_CHARS": str(cfg.runtime.ai.max_prompt_chars),
        "EDUOSS_AI_COOLDOWN_SECONDS": str(cfg.runtime.ai.cooldown_seconds),
        "EDUOSS_AI_NUM_PREDICT": str(cfg.runtime.ai.num_predict),
        "EDUOSS_AI_NUM_CTX": str(cfg.runtime.ai.num_ctx),
        "EDUOSS_AI_OLLAMA_TIMEOUT_S": str(cfg.runtime.ai.ollama_timeout_s),
        "EDUOSS_AI_DUCKDB_TIMEOUT_S": str(cfg.runtime.ai.duckdb_timeout_s),
        "EDUOSS_AI_QUEUE_WAIT_MAX_SECONDS": str(cfg.runtime.ai.queue_wait_circuit_breaker_s),
        "BACKUP_CRON_EXPRESSION": cfg.backup.cron_expression,
        "BACKUP_RETENTION_DAYS": str(cfg.backup.retention_days),
        "MINIO_ENDPOINT": cfg.backup.s3_endpoint,
        "EDUOSS_S3_ENDPOINT": cfg.backup.s3_endpoint,
        "EDUOSS_S3_REGION": cfg.backup.s3_region,
        "EDUOSS_S3_USE_IAM_ROLE": "true" if cfg.backup.s3_use_iam_role else "false",
        "MINIO_SSE_MODE": cfg.backup.sse_mode,
        "MINIO_BUCKET_BRONZE": cfg.backup.bucket_bronze,
        "MINIO_BUCKET_SILVER": cfg.backup.bucket_silver,
        "MINIO_BUCKET_GOLD": cfg.backup.bucket_gold,
        "MINIO_BUCKET_BACKUP": cfg.backup.bucket_backup,
        "MINIO_BUCKET_ML_FEATURES": cfg.backup.bucket_ml_features,
        "MINIO_BUCKET_ML_MODELS": cfg.backup.bucket_ml_models,
        "EDUOSS_LOG_FORMAT": cfg.observability.log_format,
        "EDUOSS_LOG_LEVEL": cfg.observability.log_level,
        "OTEL_EXPORTER_OTLP_ENDPOINT": cfg.observability.otlp_endpoint,
        "OM_STRICT_SYNC": "true" if cfg.observability.openmetadata_strict_sync else "false",
        "EDUOSS_EMAIL_MODE": cfg.email.mode,
        "EMAIL_INTAKE_ADDRESS": cfg.email.intake_address,
        "EMAIL_AUTH_METHOD": cfg.email.auth_method,
        "EMAIL_CONNECTED_APP": cfg.email.connected_app,
        "EMAIL_IMAP_HOST": cfg.email.imap_host,
        "EMAIL_IMAP_PORT": str(cfg.email.imap_port),
        "EMAIL_USE_IMAP": "true" if cfg.email.use_imap else "false",
        "EMAIL_IMAP_SSL": "true" if cfg.email.imap_use_ssl else "false",
        "EMAIL_SMTP_HOST": cfg.email.smtp_host,
        "EMAIL_SMTP_PORT": str(cfg.email.smtp_port),
        "EMAIL_SMTP_STARTTLS": "true" if cfg.email.smtp_use_starttls else "false",
        "SMTP_HOST": "" if cfg.email.mode == "disabled" else cfg.email.smtp_host,
        "SMTP_PORT": str(cfg.email.smtp_port),
        "SMTP_USER": cfg.email.smtp_user or cfg.email.intake_address,
        "MAIL_FROM": mail_from_addr,
        "SMTP_USE_STARTTLS": "true" if cfg.email.smtp_use_starttls else "false",
        "ALERT_MODE": "live" if effective_sec == "standup" and cfg.mode == "production" else "shadow",
        "EDUOSS_ANALYST_ENABLE_SUPERSET_DB": "true" if cfg.analyst_access.enable_superset_analyst_db else "false",
        "EDUOSS_ANALYST_INCLUDE_SNAPSHOTS": "true" if cfg.analyst_access.include_snapshots_schema else "false",
        "EDUOSS_ANALYST_INCLUDE_SILVER": "true" if cfg.analyst_access.include_silver_schema else "false",
        "EDUOSS_ANALYST_ALLOW_NAMES_CONTACT": "true" if cfg.analyst_access.allow_student_names_and_contact else "false",
        "EDUOSS_ANALYST_ALLOW_DOB": "true" if cfg.analyst_access.allow_birth_date else "false",
        "EDUOSS_ANALYST_ALLOW_SSN_HASH": "true" if cfg.analyst_access.allow_ssn_hash_join_key else "false",
        "EDUOSS_ANALYST_ALLOW_L4": "true" if cfg.analyst_access.allow_l4_restricted_tables else "false",
        "EDUOSS_ANALYST_ALLOW_CSV": "true" if cfg.analyst_access.allow_analyst_csv_export else "false",
    }
    if cfg.identity.issuer_url:
        issuer_clean = cfg.identity.issuer_url.rstrip("/")
        env_map["OIDC_ISSUER_URL"] = issuer_clean
        env_map["OM_OIDC_DISCOVERY_URI"] = f"{issuer_clean}/.well-known/openid-configuration"
    if cfg.identity.client_id:
        env_map["OIDC_CLIENT_ID"] = cfg.identity.client_id
    env_map["OIDC_GROUP_CLAIM"] = cfg.identity.group_claim
    env_map["OIDC_ROLE_MAPPING_JSON"] = json.dumps(cfg.identity.role_mappings)
    env_map["OIDC_ALLOWED_DOMAINS"] = ",".join(cfg.identity.allowed_email_domains)
    env_map["OAUTH2_PROXY_COOKIE_REFRESH"] = f"{cfg.identity.cookie_refresh_minutes}m"
    env_map["OAUTH2_PROXY_COOKIE_EXPIRE"] = f"{cfg.identity.session_expire_hours}h"
    if cfg.identity.acr_values:
        env_map["OAUTH2_PROXY_ACR_VALUES"] = cfg.identity.acr_values
    if cfg.identity.backend_logout_url:
        env_map["OAUTH2_PROXY_BACKEND_LOGOUT_URL"] = cfg.identity.backend_logout_url
    if effective_sec == "standup":
        env_map["OM_AUTH_PROVIDER"] = "customOidc"
        env_map["OM_AUTH_CLIENT_TYPE"] = "confidential"
        env_map["TABULARIS_ANALYST_ALLOW_HIGH_RISK"] = "false"
    if cfg.network.custom_ca_bundle_path:
        env_map["REQUESTS_CA_BUNDLE"] = cfg.network.custom_ca_bundle_path
    if cfg.network.http_proxy:
        env_map["HTTP_PROXY"] = cfg.network.http_proxy
    if cfg.network.https_proxy:
        env_map["HTTPS_PROXY"] = cfg.network.https_proxy
    if cfg.network.no_proxy:
        env_map["NO_PROXY"] = cfg.network.no_proxy
    if cfg.runtime.ollama_upstream.strip():
        env_map["EDUOSS_OLLAMA_UPSTREAM"] = cfg.runtime.ollama_upstream.strip()
    if cfg.runtime.duckdb_memory_limit:
        env_map["EDUOSS_DUCKDB_MEM_LIMIT"] = cfg.runtime.duckdb_memory_limit
    if all_blackouts:
        env_map["EDUOSS_PEAK_BLACKOUT_WINDOWS"] = ",".join(all_blackouts)
    return env_map


def check_secret_refs_present(
    cfg: EduossProvisionConfig,
    env_map: dict[str, str] | None = None,
) -> list[str]:
    r"""Return missing `secret_ref` identifiers without reading or returning any secret values."""
    source_env = dict(os.environ) if env_map is None else env_map
    refs: list[str] = [
        cfg.identity.client_secret_ref,
        cfg.identity.cookie_secret_ref,
        cfg.backup.gpg_passphrase_secret_ref,
        cfg.observability.alert_webhook_secret_ref,
    ]
    for sys_spec in cfg.systems:
        if sys_spec.enabled and sys_spec.auth_mode != "none" and sys_spec.secret_ref:
            refs.append(sys_spec.secret_ref)

    missing: list[str] = []
    for ref in refs:
        if not ref:
            continue
        if ref.startswith("/run/secrets/"):
            if not Path(ref).is_file() and ref not in missing:
                missing.append(ref)
        elif not source_env.get(ref, "").strip() and ref not in missing:
            missing.append(ref)
    return missing


def export_json_schema(out_path: Path) -> Path:
    r"""Export JSON Schema Draft 2020-12 for `EduossProvisionConfig`."""
    schema = EduossProvisionConfig.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
    return out_path


def write_campuses_seed(campuses: list[CampusEntry], seeds_dir: Path) -> Path:
    """Write declarative `campuses[]` entries to `seed_campuses.csv`."""
    if not campuses:
        raise ValueError("Cannot write seed_campuses.csv with an empty campuses list.")
    csv_path = seeds_dir / "seed_campuses.csv"
    fieldnames = [
        "campus_code",
        "campus_name",
        "institution_code",
        "ipeds_unitid",
        "opeid",
        "state_campus_code",
        "is_main_campus",
        "is_online_campus",
        "is_active",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for entry in campuses:
            writer.writerow(
                {
                    "campus_code": entry.campus_code,
                    "campus_name": entry.campus_name,
                    "institution_code": entry.institution_code,
                    "ipeds_unitid": entry.ipeds_unitid,
                    "opeid": entry.opeid,
                    "state_campus_code": entry.state_campus_code,
                    "is_main_campus": "true" if entry.is_main_campus else "false",
                    "is_online_campus": "true" if entry.is_online_campus else "false",
                    "is_active": "true" if entry.is_active else "false",
                }
            )
    return csv_path
