r"""Declarative Pydantic JSON provisioning schema for edu-oss demo & multi-campus deployments (#117)."""

from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

ProfileName = Literal["demo-auth", "idp-mfa", "mail-demo", "admin", "ide", "ml", "gpu", "decider"]
SecurityProfile = Literal["demo", "standup"]
SystemRole = Literal["sis_erp", "lms", "crm", "aid", "clearinghouse", "finance_gl", "advancement"]
AuthMode = Literal["none", "env_secret", "docker_secret_file", "oauth2_client_credentials", "sftp_key"]
_SECRET_REF_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$|^/run/secrets/[A-Za-z0-9._-]+$")


def _validate_secret_ref(val: str) -> str:
    """Validate that a secret reference is an env var name or ``/run/secrets/<name>`` path.

    Args:
        val: Raw secret reference string from configuration.

    Returns:
        Validated trimmed secret reference string (or empty string if blank).
    """
    # Reject plaintext passwords or DSNs by matching strictly against allowed ref patterns.
    cleaned = val.strip()
    if not cleaned:
        return ""
    if not _SECRET_REF_RE.fullmatch(cleaned):
        # Surface clear remediation explaining acceptable env-var vs Docker secret-file forms.
        raise ValueError(
            f"secret_ref {val!r} must be an uppercase env var name (e.g. 'BANNER_DB_PASSWORD') "
            "or '/run/secrets/<name>' path, never a plaintext credential or DSN."
        )
    return cleaned


class RuntimeSizingConfig(BaseModel):
    r"""Hardware & runtime sizing parameters for Docker VM, dlt/DuckDB, and Ollama."""

    cpu: int = Field(default=4, ge=2, le=128)
    memory_gb: float = Field(default=12.0, ge=2.0, le=1024.0)
    duckdb_memory_limit: str | None = Field(default=None)
    duckdb_threads: int = Field(default=2, ge=1, le=32)
    dlt_workers: int = Field(default=1, ge=1, le=8)
    seed_scale: Literal["ci", "full"] = "full"
    profiles: list[ProfileName] = Field(default_factory=lambda: ["demo-auth", "admin", "ide"])
    pull_policy: Literal["missing", "always", "never"] = "missing"
    ollama_host: str = "http://host.docker.internal:11434"
    ollama_upstream: str = ""
    ollama_model: str = "gemma4:26b"
    allow_cpu_fallback: bool = True

    @field_validator("duckdb_memory_limit")
    @classmethod
    def _validate_mem_limit(cls, val: str | None) -> str | None:
        """Normalize and validate DuckDB memory limit strings such as ``1200MB`` or ``2GB``.

        Args:
            val: Optional DuckDB memory limit string.

        Returns:
            Uppercased memory limit string or ``None``.
        """
        # Allow unset limit and normalize suffix case (`mb` -> `MB`) before regex check.
        if val is None:
            return None
        cleaned = val.strip().upper()
        # Reject unrecognized size suffixes before passing limit to DuckDB `SET memory_limit`.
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
    ingestion_target: Literal["lakehouse", "postgres_ods"] = "lakehouse"
    ingestion_tier: Literal[1, 2, 3] = 3
    host_or_url: str = ""
    auth_mode: AuthMode = "env_secret"
    secret_ref: str = ""
    blackout_windows: list[str] = Field(default_factory=list)
    enabled: bool = True

    @field_validator("secret_ref")
    @classmethod
    def _reject_plaintext_secrets(cls, val: str) -> str:
        """Validate that connector ``secret_ref`` is an env/secret key name, not plaintext.

        Args:
            val: Candidate secret reference string.

        Returns:
            Validated secret reference name.
        """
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
    role_mappings: dict[Literal["admin", "ir_analyst", "provost", "dean_eng"], list[str]] = Field(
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
        """Validate OIDC client/cookie secret reference names.

        Args:
            val: Candidate secret reference string.

        Returns:
            Validated secret reference name.
        """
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
        """Validate backup GPG passphrase secret reference name.

        Args:
            val: Candidate secret reference string.

        Returns:
            Validated secret reference name.
        """
        return _validate_secret_ref(val)


class SecurityCryptoConfig(BaseModel):
    """Crypto-agility, PQC readiness, internal TLS, and KMS envelope configuration (#141)."""

    crypto_profile: Literal["classical_modern", "pqc_hybrid", "pqc_strict"] = "classical_modern"
    backup_cipher_backend: Literal["gpg", "age", "kms"] | None = None
    internal_tls_enabled: bool = False
    kms_key_id_secret_ref: str = ""
    require_file_secrets: bool = False

    @field_validator("kms_key_id_secret_ref")
    @classmethod
    def _validate_kms_ref(cls, val: str) -> str:
        """Validate KMS key ID secret reference name.

        Args:
            val: Candidate secret reference string.

        Returns:
            Validated secret reference name.
        """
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
        """Validate email IMAP/SMTP secret reference names.

        Args:
            val: Candidate secret reference string.

        Returns:
            Validated secret reference name.
        """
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
        """Validate alerting webhook secret reference name.

        Args:
            val: Candidate secret reference string.

        Returns:
            Validated secret reference name.
        """
        return _validate_secret_ref(val)


class EduossProvisionConfig(BaseModel):
    """Top-level declarative provisioning manifest (`eduoss.provision.json`)."""

    schema_ref: str | None = Field(default=None, alias="$schema")
    schema_version: Literal["1.0"] = "1.0"
    mode: Literal["dev", "demo", "sandbox", "production"] = "demo"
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

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def _validate_topology(self) -> EduossProvisionConfig:
        """Enforce cross-field security, campus, and uniqueness invariants on the manifest.

        Returns:
            Validated ``EduossProvisionConfig`` instance.
        """
        # Derive effective security profile (`standup` required in production mode).
        effective_sec = self.security_profile or ("standup" if self.mode == "production" else "demo")
        if self.mode == "production" and effective_sec != "standup":
            raise ValueError("mode='production' requires security_profile='standup'.")
        # Forbid demo-auth profile and wildcard OIDC domains in production/standup.
        if (self.mode == "production" or effective_sec == "standup") and "demo-auth" in self.runtime.profiles:
            raise ValueError("mode='production' / security_profile='standup' forbids 'demo-auth' in runtime.profiles.")
        if effective_sec == "standup" and "*" in [d.strip() for d in self.identity.allowed_email_domains]:
            raise ValueError("security_profile='standup' forbids wildcard '*' in identity.allowed_email_domains.")
        # Forbid local Mailpit demo relay in production or standup deployments.
        if (self.mode == "production" or effective_sec == "standup") and (
            self.email.mode == "mailpit_demo" or "mail-demo" in self.runtime.profiles
        ):
            raise ValueError("security_profile='standup' / mode='production' forbids mailpit_demo / mail-demo profile.")
        # Enforce unique campus codes and at most one primary (`is_main_campus`) campus.
        codes = [c.campus_code for c in self.campuses]
        if len(codes) != len(set(codes)):
            raise ValueError("campuses[].campus_code values must be unique.")
        # Permit at most one main campus row across multi-campus deployments.
        if sum(1 for c in self.campuses if c.is_main_campus) > 1:
            raise ValueError("At most one campus may set is_main_campus=true.")
        # Enforce unique upstream system IDs and require >=1 campus + active SIS in campus mode.
        sys_ids = [s.system_id for s in self.systems]
        if len(sys_ids) != len(set(sys_ids)):
            raise ValueError("systems[].system_id values must be unique.")
        # Validate required campus and active SIS connector entries when `source_mode='campus'`.
        if self.source_mode == "campus":
            # Require non-empty campus list and an enabled `sis_erp` system connector.
            if not self.campuses:
                raise ValueError("source_mode='campus' requires at least one entry in campuses[].")
            # Confirm at least one enabled `sis_erp` connector is configured for campus mode.
            active_sis = [s for s in self.systems if s.enabled and s.system_role == "sis_erp"]
            if not active_sis:
                raise ValueError("source_mode='campus' requires at least one enabled system with system_role='sis_erp'.")
        return self


def load_provision_config(path: Path) -> EduossProvisionConfig:
    """Load and Pydantic-validate an ``eduoss.provision.json`` file.

    Args:
        path: Path to the declarative ``eduoss.provision.json`` manifest.

    Returns:
        Validated ``EduossProvisionConfig`` model instance.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    return EduossProvisionConfig.model_validate(raw)


def resolve_profiles(
    base_profiles: list[ProfileName],
    detected_mem_gib: float | None = None,
    configured_mem_gb: float | None = None,
) -> tuple[ProfileName, ...]:
    """Resolve effective Compose profiles, auto-enabling ``ml`` on >=10 GiB hosts when not excluded.

    Args:
        base_profiles: Requested Compose profile names from configuration.
        detected_mem_gib: Dynamically probed Docker VM RAM in GiB, if available.
        configured_mem_gb: Fallback configured RAM limit from ``RuntimeSizingConfig``.

    Returns:
        Ordered, deduplicated tuple of active Compose profile names.
    """
    # Deduplicate requested profiles while preserving declaration order.
    ordered: list[ProfileName] = []
    for p in base_profiles:
        if p not in ordered:
            ordered.append(p)
    # Auto-enable `ml` (MLflow) when effective host RAM is at least 10 GiB.
    effective_mem = detected_mem_gib if detected_mem_gib is not None else configured_mem_gb
    if effective_mem is not None and effective_mem >= 10.0 and "ml" not in ordered:
        ordered.append("ml")
    return tuple(ordered)


def provision_to_env_overrides(
    cfg: EduossProvisionConfig,
    detected_mem_gib: float | None = None,
) -> dict[str, str]:
    """Translate a validated ``EduossProvisionConfig`` into ``.env`` / Compose environment variables.

    Args:
        cfg: Validated provisioning manifest.
        detected_mem_gib: Optional detected Docker VM RAM in GiB for profile auto-sizing.

    Returns:
        Dictionary of derived environment variable strings for Compose and services.
    """
    # Auto-include `mail-demo` Compose profile when Mailpit demo intake is enabled.
    base_profiles = list(cfg.runtime.profiles)
    if cfg.email.mode == "mailpit_demo" and "mail-demo" not in base_profiles:
        base_profiles.append("mail-demo")
    # Resolve effective Compose profiles and locate primary enabled `sis_erp` system.
    profiles = resolve_profiles(
        base_profiles,
        # Forward host memory probe alongside configured RAM budget.
        detected_mem_gib=detected_mem_gib,
        configured_mem_gb=cfg.runtime.memory_gb,
    )
    active_sis = next((s for s in cfg.systems if s.enabled and s.system_role == "sis_erp"), None)
    # Aggregate deduplicated maintenance/peak blackout windows from enabled systems.
    all_blackouts: list[str] = []
    for sys_spec in cfg.systems:
        # Only collect blackout windows from enabled upstream system connectors.
        if sys_spec.enabled:
            for bw in sys_spec.blackout_windows:
                if bw and bw not in all_blackouts:
                    all_blackouts.append(bw)

    # Resolve crypto-agility cipher/TLS defaults and public URL routing mode.
    from scripts.crypto_policy import resolve_crypto_policy

    effective_sec = cfg.security_profile or ("standup" if cfg.mode == "production" else "demo")
    mfa_req = cfg.identity.mfa_required or (effective_sec == "standup")
    # Derive TLS protocol, curves, backup cipher, and OIDC JWS defaults from crypto profile.
    crypto_pol = resolve_crypto_policy(cfg.security.crypto_profile)
    backup_cipher = cfg.security.backup_cipher_backend or crypto_pol.backup_cipher_backend
    base_url = f"https://{cfg.domain}"
    sub_mode = cfg.network.routing_mode == "subdomain" and cfg.domain not in {"localhost", "127.0.0.1"}

    def _svc_url(path_suffix: str, sub: str) -> str:
        """Format a public console URL using subdomain vs path-prefix routing.

        Args:
            path_suffix: Path-mode route suffix (e.g. ``"/superset"``).
            sub: Subdomain prefix used when ``routing_mode == "subdomain"``.

        Returns:
            Fully qualified HTTPS console URL.
        """
        return f"https://{sub}.{cfg.domain}" if sub_mode else f"{base_url}{path_suffix}"

    # Resolve primary institutional email domain and Mail-From header address.
    allowed_domains = [d.strip() for d in cfg.identity.allowed_email_domains if d.strip()]
    principal_domain = next((d for d in allowed_domains if d != "*"), cfg.domain)
    mail_from_addr = cfg.email.mail_from.strip() or cfg.email.intake_address

    # Build complete `.env` / Compose override dictionary from manifest sections.
    env_map: dict[str, str] = {
        "EDUOSS_ENV": cfg.mode,
        "EDUOSS_SECURITY_PROFILE": effective_sec,
        # Security posture, MFA, and crypto-agility TLS/JWS policy keys.
        "EDUOSS_REQUIRE_MFA": "true" if mfa_req else "false",
        "EDUOSS_CRYPTO_PROFILE": crypto_pol.profile,
        "EDUOSS_TLS_MIN_PROTOCOL": crypto_pol.min_tls_protocol,
        # Export TLS curve list, cipher backend, audit hash alg, and preferred JWS.
        "EDUOSS_TLS_CURVES": " ".join(crypto_pol.tls_curves),
        "EDUOSS_BACKUP_CIPHER_BACKEND": backup_cipher,
        "EDUOSS_AUDIT_HASH_ALG": crypto_pol.audit_hash_algorithm,
        "OM_PREFERRED_JWS": crypto_pol.oidc_jws_algs[0],
        # Export internal TLS/file-secret enforcement and campus ingestion routing.
        "EDUOSS_INTERNAL_TLS": "true" if cfg.security.internal_tls_enabled else "false",
        "EDUOSS_REQUIRE_FILE_SECRETS": "true" if cfg.security.require_file_secrets else "false",
        "SOURCE_MODE": cfg.source_mode,
        "SOURCE_ERP": active_sis.vendor.lower() if (cfg.source_mode == "campus" and active_sis) else "",
        # Export storage backend, tier, calendar system, and fiscal year boundary.
        "INGESTION_TARGET": active_sis.ingestion_target if active_sis else "lakehouse",
        "INGESTION_TIER": str(active_sis.ingestion_tier if active_sis else 3),
        "EDUOSS_CALENDAR_SYSTEM": cfg.calendar_system,
        "EDUOSS_FISCAL_YEAR_START_MONTH": str(cfg.fiscal_year_start_month),
        # Export Caddy domain, ingress mode, ACME contact email, and base HTTPS origin.
        "EDUOSS_DOMAIN": cfg.domain,
        "EDUOSS_SITE_ADDRESS": f"{cfg.domain}:443" if cfg.ingress_mode == "tailscale" else cfg.domain,
        # Export TLS mode, ingress gateway driver, Let's Encrypt email, and base HTTPS URL.
        "EDUOSS_TLS_MODE": cfg.tls_mode,
        "EDUOSS_INGRESS_MODE": cfg.ingress_mode,
        "EDUOSS_ACME_EMAIL": cfg.acme_email,
        "EDUOSS_BASE_URL": base_url,
        # Export public URLs for Cookbook, Superset, Frappe Helpdesk, and OpenMetadata.
        "COOKBOOK_PUBLIC_URL": _svc_url("/cookbook", "cookbook"),
        "SUPERSET_PUBLIC_URL": _svc_url("/superset", "superset"),
        "FRAPPE_PUBLIC_URL": _svc_url("/helpdesk", "helpdesk"),
        "OPENMETADATA_PUBLIC_URL": _svc_url("/governance", "governance"),
        # Export public URLs for Dagster, EduAI, MLflow, and Tabularis Web + CORS origins.
        "DAGSTER_PUBLIC_URL": _svc_url("/dagster", "dagster"),
        "EDUAI_PUBLIC_URL": _svc_url("/eduai", "eduai"),
        "MLFLOW_PUBLIC_URL": _svc_url("/mlflow", "mlflow"),
        "TABULARIS_PUBLIC_URL": f"https://dba.{cfg.domain}" if sub_mode else base_url,
        # Export Tabularis allowed origins, OpenMetadata OIDC callback, and oauth2-proxy redirect.
        "TABULARIS_ALLOWED_ORIGINS": f"https://dba.{cfg.domain},{base_url}" if sub_mode else base_url,
        "OM_OIDC_CALLBACK_URL": f"{_svc_url('/governance', 'governance')}/callback",
        "OM_PRINCIPAL_DOMAIN": principal_domain,
        # Compute oauth2-proxy callback URL on `auth.` subdomain or root path prefix.
        "OAUTH2_PROXY_REDIRECT_URL": (
            f"https://auth.{cfg.domain}/oauth2/callback" if sub_mode else f"{base_url}/oauth2/callback"
        ),
        # Export oauth2-proxy wildcard cookie domains and TLS verification mode.
        "OAUTH2_PROXY_COOKIE_DOMAINS": f".{cfg.domain}" if sub_mode else "",
        "OAUTH2_PROXY_WHITELIST_DOMAINS": f".{cfg.domain}" if sub_mode else "",
        "OAUTH2_PROXY_SSL_INSECURE_SKIP_VERIFY": "true" if cfg.ingress_mode == "caddy_internal" else "false",
        # Export Compose pull policy, active profiles, VM sizing, and DuckDB/dlt concurrency.
        "EDUOSS_PULL_POLICY": cfg.runtime.pull_policy,
        "COMPOSE_PROFILES": ",".join(profiles),
        # Export VM CPU and memory targets for Colima/Docker preflight reporting.
        "EDUOSS_VM_CPU": str(cfg.runtime.cpu),
        "EDUOSS_VM_MEMORY_GB": str(cfg.runtime.memory_gb),
        # Export DuckDB/dlt worker sizing and local Ollama endpoint/model settings.
        "EDUOSS_DUCKDB_THREADS": str(cfg.runtime.duckdb_threads),
        "EDUOSS_DLT_WORKERS": str(cfg.runtime.dlt_workers),
        "OLLAMA_HOST": cfg.runtime.ollama_host,
        "OLLAMA_MODEL": cfg.runtime.ollama_model,
        # Export CPU fallback flag, routing mode, Tabularis proxies, and backup schedule.
        "EDUOSS_ALLOW_CPU_FALLBACK": "true" if cfg.runtime.allow_cpu_fallback else "false",
        "EDUOSS_ROUTING_MODE": cfg.network.routing_mode,
        "TABULARIS_TRUSTED_PROXIES": ",".join(cfg.network.trusted_proxies),
        "BACKUP_CRON_EXPRESSION": cfg.backup.cron_expression,
        # Export backup retention days and S3/MinIO endpoint, region, IAM, and SSE settings.
        "BACKUP_RETENTION_DAYS": str(cfg.backup.retention_days),
        "MINIO_ENDPOINT": cfg.backup.s3_endpoint,
        "EDUOSS_S3_ENDPOINT": cfg.backup.s3_endpoint,
        "EDUOSS_S3_REGION": cfg.backup.s3_region,
        # Export IRSA/IAM toggle, SSE mode, and Bronze/Silver/Gold/Backup bucket names.
        "EDUOSS_S3_USE_IAM_ROLE": "true" if cfg.backup.s3_use_iam_role else "false",
        "MINIO_SSE_MODE": cfg.backup.sse_mode,
        "MINIO_BUCKET_BRONZE": cfg.backup.bucket_bronze,
        "MINIO_BUCKET_SILVER": cfg.backup.bucket_silver,
        # Export Gold, Backup, and ML bucket names plus structured logging config.
        "MINIO_BUCKET_GOLD": cfg.backup.bucket_gold,
        "MINIO_BUCKET_BACKUP": cfg.backup.bucket_backup,
        "MINIO_BUCKET_ML_FEATURES": cfg.backup.bucket_ml_features,
        "MINIO_BUCKET_ML_MODELS": cfg.backup.bucket_ml_models,
        # Export log formatting, OTLP telemetry endpoint, and OpenMetadata strict sync flag.
        "EDUOSS_LOG_FORMAT": cfg.observability.log_format,
        "EDUOSS_LOG_LEVEL": cfg.observability.log_level,
        "OTEL_EXPORTER_OTLP_ENDPOINT": cfg.observability.otlp_endpoint,
        "OM_STRICT_SYNC": "true" if cfg.observability.openmetadata_strict_sync else "false",
        # Export Frappe Email-to-Ticket IMAP/SMTP relay settings.
        "EDUOSS_EMAIL_MODE": cfg.email.mode,
        "EMAIL_INTAKE_ADDRESS": cfg.email.intake_address,
        "EMAIL_AUTH_METHOD": cfg.email.auth_method,
        "EMAIL_CONNECTED_APP": cfg.email.connected_app,
        # Export IMAP host/port/SSL flags and SMTP host/port/STARTTLS flags.
        "EMAIL_IMAP_HOST": cfg.email.imap_host,
        "EMAIL_IMAP_PORT": str(cfg.email.imap_port),
        "EMAIL_USE_IMAP": "true" if cfg.email.use_imap else "false",
        "EMAIL_IMAP_SSL": "true" if cfg.email.imap_use_ssl else "false",
        # Export platform-wide SMTP relay settings (`SMTP_HOST` cleared when email is disabled).
        "EMAIL_SMTP_HOST": cfg.email.smtp_host,
        "EMAIL_SMTP_PORT": str(cfg.email.smtp_port),
        # Export STARTTLS flag and global `SMTP_HOST` (blank when email mode is disabled).
        "EMAIL_SMTP_STARTTLS": "true" if cfg.email.smtp_use_starttls else "false",
        "SMTP_HOST": "" if cfg.email.mode == "disabled" else cfg.email.smtp_host,
        # Export SMTP port, auth username, Mail-From address, STARTTLS, and alert mode.
        "SMTP_PORT": str(cfg.email.smtp_port),
        "SMTP_USER": cfg.email.smtp_user or cfg.email.intake_address,
        # Default Mail-From address and toggle STARTTLS + live/shadow alerting.
        "MAIL_FROM": mail_from_addr,
        "SMTP_USE_STARTTLS": "true" if cfg.email.smtp_use_starttls else "false",
        "ALERT_MODE": "live" if effective_sec == "standup" and cfg.mode == "production" else "shadow",
    }
    # Add OIDC discovery, client ID, group claim, role mapping, and cookie lifetimes.
    if cfg.identity.issuer_url:
        issuer_clean = cfg.identity.issuer_url.rstrip("/")
        env_map["OIDC_ISSUER_URL"] = issuer_clean
        env_map["OM_OIDC_DISCOVERY_URI"] = f"{issuer_clean}/.well-known/openid-configuration"
    # Export OIDC client identifier when non-empty.
    if cfg.identity.client_id:
        env_map["OIDC_CLIENT_ID"] = cfg.identity.client_id
    # Serialize OIDC group claim, RBAC role mapping JSON, domain allowlist, and cookie TTLs.
    env_map["OIDC_GROUP_CLAIM"] = cfg.identity.group_claim
    env_map["OIDC_ROLE_MAPPING_JSON"] = json.dumps(cfg.identity.role_mappings)
    env_map["OIDC_ALLOWED_DOMAINS"] = ",".join(cfg.identity.allowed_email_domains)
    # Format oauth2-proxy cookie refresh and session expiration durations.
    env_map["OAUTH2_PROXY_COOKIE_REFRESH"] = f"{cfg.identity.cookie_refresh_minutes}m"
    env_map["OAUTH2_PROXY_COOKIE_EXPIRE"] = f"{cfg.identity.session_expire_hours}h"
    # Forward optional ACR MFA claim, IdP logout URL, and standup-hardened OM/Tabularis flags.
    if cfg.identity.acr_values:
        env_map["OAUTH2_PROXY_ACR_VALUES"] = cfg.identity.acr_values
    if cfg.identity.backend_logout_url:
        env_map["OAUTH2_PROXY_BACKEND_LOGOUT_URL"] = cfg.identity.backend_logout_url
    # Enforce confidential OIDC and disable high-risk analyst SQL in `standup` profile.
    if effective_sec == "standup":
        env_map["OM_AUTH_PROVIDER"] = "customOidc"
        env_map["OM_AUTH_CLIENT_TYPE"] = "confidential"
        env_map["TABULARIS_ANALYST_ALLOW_HIGH_RISK"] = "false"
    # Forward optional custom CA bundle, HTTP/HTTPS outbound proxies, Ollama upstream, and blackouts.
    if cfg.network.custom_ca_bundle_path:
        env_map["REQUESTS_CA_BUNDLE"] = cfg.network.custom_ca_bundle_path
    # Forward explicit HTTP proxy URI when institutional firewalling requires it.
    if cfg.network.http_proxy:
        env_map["HTTP_PROXY"] = cfg.network.http_proxy
    # Forward HTTPS proxy URL when institutional egress requires an intercepting proxy.
    if cfg.network.https_proxy:
        env_map["HTTPS_PROXY"] = cfg.network.https_proxy
    # Forward `NO_PROXY`, explicit Ollama upstream, DuckDB memory cap, and blackout windows.
    if cfg.network.no_proxy:
        env_map["NO_PROXY"] = cfg.network.no_proxy
    # Apply explicit Ollama upstream URL when overridden in `RuntimeSizingConfig`.
    if cfg.runtime.ollama_upstream.strip():
        env_map["EDUOSS_OLLAMA_UPSTREAM"] = cfg.runtime.ollama_upstream.strip()
    # Apply explicit DuckDB memory ceiling and aggregated peak blackout windows when set.
    if cfg.runtime.duckdb_memory_limit:
        env_map["EDUOSS_DUCKDB_MEM_LIMIT"] = cfg.runtime.duckdb_memory_limit
    # Serialize peak blackout cron/date windows into comma-separated env var.
    if all_blackouts:
        env_map["EDUOSS_PEAK_BLACKOUT_WINDOWS"] = ",".join(all_blackouts)
    return env_map


def check_secret_refs_present(
    cfg: EduossProvisionConfig,
    env_map: dict[str, str] | None = None,
) -> list[str]:
    r"""Return missing ``secret_ref`` identifiers without reading or returning any secret values.

    Args:
        cfg: Validated provisioning manifest.
        env_map: Optional environment mapping overriding ``os.environ``.

    Returns:
        Deduplicated list of missing env var or ``/run/secrets/<name>`` references.
    """
    # Gather all identity, backup, observability, and enabled system secret references.
    source_env = dict(os.environ) if env_map is None else env_map
    refs: list[str] = [
        cfg.identity.client_secret_ref,
        cfg.identity.cookie_secret_ref,
        # Include backup encryption passphrase and alert webhook secret references.
        cfg.backup.gpg_passphrase_secret_ref,
        cfg.observability.alert_webhook_secret_ref,
    ]
    # Append enabled upstream system secret_ref entries when auth_mode != 'none'.
    for sys_spec in cfg.systems:
        if sys_spec.enabled and sys_spec.auth_mode != "none" and sys_spec.secret_ref:
            refs.append(sys_spec.secret_ref)

    # Check presence of each secret file or non-empty environment variable without reading values.
    missing: list[str] = []
    for ref in refs:
        if not ref:
            continue
        # Verify Docker `/run/secrets/` file existence or non-empty env var presence.
        if ref.startswith("/run/secrets/"):
            if not Path(ref).is_file() and ref not in missing:
                missing.append(ref)
        elif not source_env.get(ref, "").strip() and ref not in missing:
            # Record missing env var secret_ref once.
            missing.append(ref)
    return missing


def export_json_schema(out_path: Path) -> Path:
    r"""Export JSON Schema Draft 2020-12 for ``EduossProvisionConfig``.

    Args:
        out_path: Destination JSON schema file path.

    Returns:
        Path to the written schema file.
    """
    # Generate Pydantic JSON schema, stamp Draft 2020-12 URI, and write formatted JSON.
    schema = EduossProvisionConfig.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    # Ensure parent directory exists and write pretty-printed schema JSON.
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
    return out_path


def write_campuses_seed(campuses: list[CampusEntry], seeds_dir: Path) -> Path:
    """Write declarative ``campuses[]`` entries to ``seed_campuses.csv``.

    Args:
        campuses: Non-empty list of validated ``CampusEntry`` models.
        seeds_dir: Directory containing dbt seed CSVs.

    Returns:
        Path to the written ``seed_campuses.csv`` file.

    Raises:
        ValueError: If ``campuses`` is empty.
    """
    # Reject empty campus lists to avoid clobbering dbt seed tables with zero rows.
    if not campuses:
        raise ValueError("Cannot write seed_campuses.csv with an empty campuses list.")
    csv_path = seeds_dir / "seed_campuses.csv"
    # Ordered header columns matching dbt `seed_campuses.csv` schema.
    fieldnames = [
        "campus_code",
        "campus_name",
        # Institutional code and federal IPEDS / Title IV OPEID columns.
        "institution_code",
        "ipeds_unitid",
        "opeid",
        "state_campus_code",
        # Boolean campus classification flags serialized as lowercase `"true"` / `"false"`.
        "is_main_campus",
        "is_online_campus",
        "is_active",
    ]
    # Write header and serialized campus rows to `seed_campuses.csv`.
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for entry in campuses:
            # Map boolean fields to lowercase string literals expected by dbt seeds.
            writer.writerow(
                {
                    "campus_code": entry.campus_code,
                    "campus_name": entry.campus_name,
                    "institution_code": entry.institution_code,
                    # Federal IPEDS UNITID, OPEID, and state-assigned campus code.
                    "ipeds_unitid": entry.ipeds_unitid,
                    "opeid": entry.opeid,
                    "state_campus_code": entry.state_campus_code,
                    # Lowercase string booleans for `is_main_campus`, `is_online_campus`, `is_active`.
                    "is_main_campus": "true" if entry.is_main_campus else "false",
                    "is_online_campus": "true" if entry.is_online_campus else "false",
                    "is_active": "true" if entry.is_active else "false",
                }
            )
    return csv_path
