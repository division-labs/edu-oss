#!/usr/bin/env python3
"""Pydantic environment validator for edu-oss demo, sandbox, and production preflight checks (Issue #7)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError, model_validator

_REPO_ROOT = Path(__file__).resolve().parents[2]

from eduoss.core.env import uses_local_postgres_ods

PLACEHOLDER_SECRETS = frozenset(
    {
        "",
        "admin",
        "password",
        "changeme",
        "change_me",
        "change_me_local_oltp",
        "change_me_local_minio",
        "change_me_superset_secret_key",
        "change_me_oidc_client_secret",
        "openmetadata_local_pw",
        "minioadmin",
        "Y2hhbmdlX21lXzMyX2J5dGVfY29va2llX3NlY3JldCE=",
    }
)


def resolve_secret(env: dict[str, str], key: str, default: str = "") -> str:
    """Resolve ``KEY`` from ``<KEY>_FILE`` if mounted, else ``<KEY>``.

    Args:
        env: Environment variable mapping.
        key: Base secret variable name.
        default: Fallback string when neither file nor variable is set.

    Returns:
        Trimmed secret string.
    """
    # Prefer mounted Docker secret file over inline environment variable when present.
    file_path = env.get(f"{key}_FILE", "").strip()
    if file_path:
        # Verify secret file path exists before reading its contents.
        p = Path(file_path)
        if not p.is_file():
            raise ValueError(f"{key}_FILE points to missing or unreadable file: {file_path}")
        # Read secret text and fail closed if the mounted secret file is empty.
        secret_val = p.read_text(encoding="utf-8").strip()
        if not secret_val:
            raise ValueError(f"{key}_FILE is empty: {file_path}")
        return secret_val
    # Fall back to trimmed inline environment variable when `<KEY>_FILE` is unset.
    return env.get(key, default).strip()


def _is_weak_or_placeholder(val: str) -> bool:
    """Return ``True`` when ``val`` is empty, a known placeholder, or shorter than 12 chars.

    Args:
        val: Candidate secret string.

    Returns:
        ``True`` if weak or placeholder, else ``False``.
    """
    low = val.strip().lower()
    if not low or low in PLACEHOLDER_SECRETS or low.startswith("change_me"):
        return True
    return len(val.strip()) < 12


def _is_valid_cookie_secret(val: str) -> bool:
    """Validate oauth2-proxy cookie secret decodes to 16, 24, or 32 bytes (or raw 16/24/32 bytes).

    Args:
        val: Raw or base64-encoded cookie secret value.

    Returns:
        ``True`` if byte length is valid for oauth2-proxy AES encryption.
    """
    import base64

    # Accept raw 16/24/32-byte UTF-8 secrets immediately.
    raw = val.strip()
    if not raw:
        return False
    # Check raw UTF-8 byte length before trying base64 decoders.
    if len(raw.encode("utf-8")) in {16, 24, 32}:
        return True
    # Otherwise test URL-safe and standard base64 decoding for 16/24/32-byte lengths.
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            padded = raw + "=" * ((4 - len(raw) % 4) % 4)
            decoded = decoder(padded.encode("ascii"))
            # Confirm decoded AES key length matches 128, 192, or 256 bits.
            if len(decoded) in {16, 24, 32}:
                return True
        except (ValueError, UnicodeEncodeError):
            # Ignore invalid base64 padding/alphabet and fall back to next decoder.
            continue
    return False


REPO_ROOT = Path(__file__).resolve().parents[2]
VALID_EDUOSS_ENVS = ("demo", "sandbox", "production")


class EduossRuntimeConfig(BaseModel):
    """Typed runtime configuration validating environment modes, non-mixing, and OIDC readiness."""

    eduoss_env: str = Field(default="demo", pattern="^(demo|sandbox|production)$")
    security_profile: str = Field(default="demo", pattern="^(demo|standup)$")
    crypto_profile: str = Field(default="classical_modern", pattern="^(classical_modern|pqc_hybrid|pqc_strict)$")
    require_file_secrets: bool = False
    inline_secret_keys: tuple[str, ...] = ()
    mfa_required: bool = False
    oidc_allowed_domains: str = "*"
    om_auth_provider: str = "basic"
    source_mode: str = Field(default="synthetic", pattern="^(synthetic|campus)$")
    source_erp: str = Field(
        default="synthetic",
        pattern="^(synthetic|banner|ethos|peoplesoft|jenzabar|csv)$",
    )
    ingestion_target: str = Field(default="postgres_ods", pattern="^(lakehouse|postgres_ods)$")
    uses_local_ods: bool = True
    ingestion_tier: int = Field(default=3, ge=1, le=3)
    campus_marker_exists: bool = False
    synthetic_marker_exists: bool = False
    demo_auth_enabled: bool = False
    mail_demo_enabled: bool = False
    email_mode: str = Field(default="disabled", pattern="^(disabled|mailpit_demo|campus_relay)$")
    ml_profile_enabled: bool = False
    ai_residency_policy: str = Field(default="single_residency", pattern="^(single_residency|pinned_warm)$")
    ai_prompt_retention: str = Field(default="redact_blocked", pattern="^(redact_blocked|hash_only|full)$")
    vm_memory_gb: float = 12.0
    ai_min_ram_for_pinned_gb: float = 48.0
    sis_postgres_password: str = ""
    minio_root_password: str = ""
    superset_secret_key: str = ""
    superset_password: str = ""
    superset_db_password: str = ""
    frappe_password: str = ""
    om_db_password: str = ""
    tabularis_web_proxy_secret: str = ""
    tabularis_secret_key: str = ""
    backup_gpg_passphrase: str = ""
    mlflow_db_password: str = ""
    oidc_issuer_url: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oauth2_proxy_cookie_secret: str = ""

    @model_validator(mode="after")
    def validate_production_constraints(self) -> EduossRuntimeConfig:
        """Enforce cross-field campus isolation, AI memory, secret strength, and OIDC invariants.

        Returns:
            The validated ``EduossRuntimeConfig`` instance.

        Raises:
            ValueError: If source/ERP pairing, data markers, memory ceilings, secrets, or OIDC
                settings violate production or standup security constraints.
        """
        # Block real campus sources under demo mode so campus PII never enters demo auth/bridges.
        if self.eduoss_env == "demo" and self.source_mode == "campus":
            raise ValueError(
                "EDUOSS_ENV=demo is reserved for SOURCE_MODE=synthetic. "
                "Use EDUOSS_ENV=sandbox or production for SOURCE_MODE=campus."
            )
        # Enforce strict pairing between SOURCE_MODE and SOURCE_ERP so campus/synthetic never mix.
        if self.source_mode == "campus" and self.source_erp == "synthetic":
            raise ValueError(
                "SOURCE_MODE=campus requires SOURCE_ERP in {banner, ethos, peoplesoft, jenzabar, csv}."
            )
        # Reject non-synthetic ERP adapters when operating in synthetic data mode.
        if self.source_mode == "synthetic" and self.source_erp != "synthetic":
            raise ValueError(
                f"SOURCE_MODE=synthetic does not permit SOURCE_ERP={self.source_erp!r}."
            )
        # Refuse synthetic operations whenever the campus data-protection sentinel marker exists.
        if self.campus_marker_exists and self.source_mode == "synthetic":
            raise ValueError(
                "Campus data marker (.campus_initialized) detected; SOURCE_MODE=synthetic is blocked to protect campus records."
            )
        # Block campus loads in production/sandbox while leftover synthetic demo data remains on disk.
        if self.eduoss_env in {"production", "sandbox"} and self.source_mode == "campus" and self.synthetic_marker_exists:
            raise ValueError(
                f"Synthetic data marker (.synthetic_initialized) detected under EDUOSS_ENV={self.eduoss_env} + "
                "SOURCE_MODE=campus. Run 'make purge-synthetic' before loading campus data."
            )
        # Ensure pinned-warm multi-model AI residency is backed by sufficient VM RAM to avoid OOM.
        if self.ai_residency_policy == "pinned_warm" and self.vm_memory_gb < self.ai_min_ram_for_pinned_gb:
            raise ValueError(
                f"EDUOSS_AI_RESIDENCY_POLICY='pinned_warm' requires EDUOSS_VM_MEMORY_GB >= {self.ai_min_ram_for_pinned_gb} "
                f"(got {self.vm_memory_gb} GB)."
            )
        # Skip strict standup/production secret and IdP gates in local dev/demo profiles.
        if self.eduoss_env != "production" and self.security_profile != "standup":
            return self
        if self.eduoss_env == "production" and self.security_profile != "standup":
            raise ValueError("EDUOSS_ENV=production requires EDUOSS_SECURITY_PROFILE=standup.")

        # Block embedded Dex demo OIDC issuers in production/standup deployments.
        issuer_lower = self.oidc_issuer_url.strip().rstrip("/").lower()
        # Reject demo-auth flags as well as embedded Dex issuer paths or container hostnames.
        if self.demo_auth_enabled or issuer_lower.endswith("/dex") or "://dex:" in issuer_lower:
            raise ValueError(
                "EDUOSS_ENV=production / standup forbids --profile demo-auth or embedded Dex local OIDC issuers; "
                "configure your campus OIDC_ISSUER_URL (Entra ID, Okta, Shibboleth) instead."
            )
        # Block local Mailpit catch-all relay in production/standup deployments.
        if self.mail_demo_enabled or self.email_mode == "mailpit_demo":
            raise ValueError(
                "EDUOSS_ENV=production / standup forbids --profile mail-demo or EDUOSS_EMAIL_MODE=mailpit_demo; "
                "configure EDUOSS_EMAIL_MODE=campus_relay or disabled."
            )

        # Collect all mandatory service secrets to reject placeholders, defaults, and short passwords.
        secret_fields = {
            "MINIO_ROOT_PASSWORD": self.minio_root_password,
            "SUPERSET_SECRET_KEY": self.superset_secret_key,
            # Include Superset admin/DB, Frappe, and OpenMetadata database credentials.
            "SUPERSET_PASSWORD": self.superset_password,
            "SUPERSET_DB_PASSWORD": self.superset_db_password,
            "FRAPPE_PASSWORD": self.frappe_password,
            "OM_DB_PASSWORD": self.om_db_password,
            # Include Tabularis proxy/session keys and encrypted backup passphrase.
            "TABULARIS_WEB_PROXY_SECRET": self.tabularis_web_proxy_secret,
            "TABULARIS_SECRET_KEY": self.tabularis_secret_key,
            "BACKUP_GPG_PASSPHRASE": self.backup_gpg_passphrase,
            # Include OIDC client secret and oauth2-proxy AES session cookie secret.
            "OIDC_CLIENT_SECRET": self.oidc_client_secret,
            "OAUTH2_PROXY_COOKIE_SECRET": self.oauth2_proxy_cookie_secret,
        }
        # Require a strong local Postgres password only when this topology runs local ODS.
        if self.uses_local_ods:
            secret_fields["SIS_POSTGRES_PASSWORD"] = self.sis_postgres_password
        # Enforce strong MLflow DB credentials whenever the ML profile or password is enabled.
        if self.ml_profile_enabled or self.mlflow_db_password:
            secret_fields["MLFLOW_DB_PASSWORD"] = self.mlflow_db_password
        # Reject any placeholder, known default, or insufficiently long production secret.
        weak = [k for k, v in secret_fields.items() if _is_weak_or_placeholder(v)]
        if weak:
            raise ValueError(
                f"EDUOSS_ENV=production rejected placeholder, default, or <12-char secrets: {', '.join(weak)}"
            )
        # Validate oauth2-proxy AES cookie secret byte length (16, 24, or 32 decoded bytes).
        if not _is_valid_cookie_secret(self.oauth2_proxy_cookie_secret):
            raise ValueError(
                "OAUTH2_PROXY_COOKIE_SECRET must decode to 16, 24, or 32 bytes for oauth2-proxy AES cipher."
            )
        # Require HTTPS OIDC issuer URL in production/standup so IdP discovery is TLS-protected.
        if not self.oidc_issuer_url.startswith("https://"):
            raise ValueError("EDUOSS_ENV=production requires OIDC_ISSUER_URL starting with 'https://'.")
        # Require a non-empty OIDC client identifier paired with the campus issuer.
        if not self.oidc_client_id.strip():
            raise ValueError("EDUOSS_ENV=production requires a non-empty OIDC_CLIENT_ID.")
        if self.security_profile == "standup" and self.eduoss_env == "production" and self.om_auth_provider == "basic":
            # Allow explicit override only when OIDC is not used for OpenMetadata, otherwise warn/enforce via OIDC_ALLOWED_DOMAINS
            pass
        # Optionally forbid wildcard OIDC email domain allowances under strict standup enforcement.
        if self.oidc_allowed_domains.strip() == "*" and self.security_profile == "standup" and os.getenv("EDUOSS_STRICT_STANDUP_DOMAINS", "").strip().lower() in {"1", "true", "yes"}:
            raise ValueError("EDUOSS_SECURITY_PROFILE=standup forbids wildcard OIDC_ALLOWED_DOMAINS='*'.")
        # Enforce Docker/K8s mounted *_FILE secrets when inline plaintext secrets are prohibited.
        if self.require_file_secrets and self.inline_secret_keys:
            raise ValueError(
                "EDUOSS_REQUIRE_FILE_SECRETS=true forbids inline plaintext secrets without *_FILE: "
                + ", ".join(sorted(self.inline_secret_keys))
            )
        # Enforce prompt redaction or hashing in production and standup profiles (never verbatim `full`).
        if self.ai_prompt_retention == "full":
            raise ValueError(
                "EDUOSS_ENV=production / standup forbids EDUOSS_AI_PROMPT_RETENTION='full'; "
                "use 'redact_blocked' (default) or 'hash_only'."
            )
        # Return validated configuration after all production and standup invariants pass.
        return self


def validate_environment(
    env: dict[str, str] | None = None,
    data_dir: Path | None = None,
) -> EduossRuntimeConfig:
    """Validate the provided (or ``os.environ``) dictionary against ``EduossRuntimeConfig``.

    Args:
        env: Optional environment variable mapping; defaults to ``os.environ``.
        data_dir: Optional data directory override for detecting ``.campus_initialized`` and
            ``.synthetic_initialized`` markers.

    Returns:
        Validated ``EduossRuntimeConfig`` model instance.

    Raises:
        ValidationError: If environment variables fail type parsing or security constraints.
    """
    # Resolve source mapping and detect campus/synthetic data-protection markers on disk.
    src = dict(os.environ) if env is None else env
    resolved_data = data_dir if data_dir is not None else Path(src.get("EDUOSS_DATA_DIR", str(REPO_ROOT / "data")))
    campus_marker = (resolved_data / ".campus_initialized").exists()
    synthetic_marker = (resolved_data / ".synthetic_initialized").exists()
    # Normalize source mode, ERP adapter, ingestion target, and default ingestion tier.
    source_mode = src.get("SOURCE_MODE", "synthetic").strip().lower() or "synthetic"
    default_erp = "synthetic" if source_mode == "synthetic" else "banner"
    source_erp = src.get("SOURCE_ERP", "").strip().lower() or default_erp
    ingestion_target = src.get("INGESTION_TARGET", "postgres_ods").strip().lower() or "postgres_ods"
    # Resolve whether local Compose PostgreSQL ODS services are active for this environment.
    uses_local_ods = uses_local_postgres_ods(
        {**src, "SOURCE_MODE": source_mode, "INGESTION_TARGET": ingestion_target}
    )
    # Default campus ingestion to Tier 1 and synthetic demo to full Tier 3.
    default_tier = "3" if source_mode == "synthetic" else "1"
    tier_raw = src.get("INGESTION_TIER", "").strip() or default_tier
    try:
        # Coerce the raw string tier into an integer before constructing the Pydantic model.
        tier_val = int(tier_raw)
    except ValueError as exc:
        # Surface non-numeric INGESTION_TIER values as a typed Pydantic field validation error.
        raise ValidationError.from_exception_data(
            "EduossRuntimeConfig",
            [{"type": "int_parsing", "loc": ("ingestion_tier",), "input": tier_raw}],
        ) from exc
    # Parse active Docker Compose profiles from comma-delimited COMPOSE_PROFILES.
    compose_profiles = {
        p.strip().lower()
        for p in src.get("COMPOSE_PROFILES", "").split(",")
        if p.strip()
    }
    # Derive demo-auth toggle, environment mode, and default security profile.
    demo_auth_flag = src.get("EDUOSS_DEMO_AUTH", "").strip().lower() in {"1", "true", "yes"}
    env_mode = src.get("EDUOSS_ENV", "demo").strip().lower() or "demo"
    sec_profile = src.get("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    # Default MFA enforcement on for standup profiles unless explicitly overridden.
    raw_mfa = src.get("EDUOSS_REQUIRE_MFA", "").strip().lower()
    mfa_req = raw_mfa in {"1", "true", "yes"} if raw_mfa else (sec_profile == "standup")
    req_file_secrets = src.get("EDUOSS_REQUIRE_FILE_SECRETS", "").strip().lower() in {"1", "true", "yes"}
    # Track secret keys supplied inline so EDUOSS_REQUIRE_FILE_SECRETS can reject plaintext env vars.
    tracked_secret_keys = (
        "SIS_POSTGRES_PASSWORD",
        "MINIO_ROOT_PASSWORD",
        # Include Superset app secret and admin login password.
        "SUPERSET_SECRET_KEY",
        "SUPERSET_PASSWORD",
        # Continue tracking Superset DB, Frappe, OpenMetadata, and Tabularis secret keys.
        "SUPERSET_DB_PASSWORD",
        "FRAPPE_PASSWORD",
        "OM_DB_PASSWORD",
        "TABULARIS_WEB_PROXY_SECRET",
        # Track remaining Tabularis, backup GPG, OIDC client, and oauth2-proxy cookie keys.
        "TABULARIS_SECRET_KEY",
        "BACKUP_GPG_PASSPHRASE",
        "OIDC_CLIENT_SECRET",
        "OAUTH2_PROXY_COOKIE_SECRET",
    )
    # Record which tracked secret keys were supplied directly via inline environment variables.
    inline_keys = tuple(k for k in tracked_secret_keys if src.get(k, "").strip())
    # Construct and validate the typed runtime configuration model from resolved inputs.
    return EduossRuntimeConfig(
        eduoss_env=env_mode,
        security_profile=sec_profile,
        crypto_profile=src.get("EDUOSS_CRYPTO_PROFILE", "classical_modern").strip().lower() or "classical_modern",
        # Pass file-secret policy, MFA enforcement, and OIDC/OpenMetadata auth settings.
        require_file_secrets=req_file_secrets,
        inline_secret_keys=inline_keys,
        mfa_required=mfa_req,
        oidc_allowed_domains=src.get("OIDC_ALLOWED_DOMAINS", "*").strip() or "*",
        # Bind OpenMetadata auth provider and source/ingestion topology settings.
        om_auth_provider=src.get("OM_AUTH_PROVIDER", "basic").strip().lower() or "basic",
        source_mode=source_mode,
        source_erp=source_erp,
        ingestion_target=ingestion_target,
        # Pass resolved ODS topology flag, tier, and disk data-protection markers.
        uses_local_ods=uses_local_ods,
        ingestion_tier=tier_val,
        campus_marker_exists=campus_marker,
        synthetic_marker_exists=synthetic_marker,
        # Detect whether demo auth profile or flag is active alongside the environment.
        demo_auth_enabled=("demo-auth" in compose_profiles) or demo_auth_flag,
        # Bind email relay mode and AI residency / prompt retention parameters.
        mail_demo_enabled=("mail-demo" in compose_profiles),
        email_mode=src.get("EDUOSS_EMAIL_MODE", "disabled").strip().lower() or "disabled",
        ai_residency_policy=src.get("EDUOSS_AI_RESIDENCY_POLICY", "single_residency").strip().lower() or "single_residency",
        # Bind EduAI prompt retention mode and host VM memory sizing.
        ai_prompt_retention=src.get("EDUOSS_AI_PROMPT_RETENTION", "redact_blocked").strip().lower() or "redact_blocked",
        vm_memory_gb=float(src.get("EDUOSS_VM_MEMORY_GB", "12.0") or "12.0"),
        # Bind pinned-warm RAM floor, ML profile flag, and core DB/MinIO/Superset secrets.
        ai_min_ram_for_pinned_gb=float(src.get("EDUOSS_AI_MIN_RAM_FOR_PINNED_GB", "48.0") or "48.0"),
        ml_profile_enabled="ml" in compose_profiles,
        sis_postgres_password=resolve_secret(src, "SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
        minio_root_password=resolve_secret(src, "MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        # Resolve Superset, Frappe, and OpenMetadata service credentials via *_FILE or env.
        superset_secret_key=resolve_secret(src, "SUPERSET_SECRET_KEY", "change_me_superset_secret_key"),
        superset_password=resolve_secret(src, "SUPERSET_PASSWORD", "admin"),
        superset_db_password=resolve_secret(src, "SUPERSET_DB_PASSWORD", "change_me_superset_db"),
        frappe_password=resolve_secret(src, "FRAPPE_PASSWORD", "admin"),
        # Resolve OpenMetadata, Tabularis, and backup GPG passphrase secrets.
        om_db_password=resolve_secret(src, "OM_DB_PASSWORD", "openmetadata_local_pw"),
        tabularis_web_proxy_secret=resolve_secret(src, "TABULARIS_WEB_PROXY_SECRET", "change_me_tabularis_proxy_secret_32chars"),
        tabularis_secret_key=resolve_secret(src, "TABULARIS_SECRET_KEY", "change_me_tabularis_secret_key_16"),
        backup_gpg_passphrase=resolve_secret(src, "BACKUP_GPG_PASSPHRASE", "change_me_backup_gpg_passphrase"),
        # Resolve optional MLflow password and OIDC / oauth2-proxy federation secrets.
        mlflow_db_password=resolve_secret(src, "MLFLOW_DB_PASSWORD", ""),
        oidc_issuer_url=src.get("OIDC_ISSUER_URL", "").strip(),
        oidc_client_id=src.get("OIDC_CLIENT_ID", "").strip(),
        oidc_client_secret=resolve_secret(src, "OIDC_CLIENT_SECRET", ""),
        # Resolve AES cookie encryption secret for oauth2-proxy session cookies.
        oauth2_proxy_cookie_secret=resolve_secret(src, "OAUTH2_PROXY_COOKIE_SECRET", ""),
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for validating ``.env`` secrets and OIDC preflight constraints.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.

    Returns:
        ``0`` when validation succeeds, ``1`` on validation failure.
    """
    # Parse `--quiet` flag and load `.env` variables before running Pydantic validation.
    parser = argparse.ArgumentParser(description="Validate edu-oss environment secrets and OIDC preflight.")
    parser.add_argument("--quiet", action="store_true", help="Suppress OK status output")
    args = parser.parse_args(argv)
    load_dotenv()
    # Run `validate_environment()` and print actionable failure diagnostics to stderr.
    try:
        cfg = validate_environment()
    except (ValidationError, ValueError, OSError) as exc:
        print(f"[env-preflight] FAILED: {exc}", file=sys.stderr)
        return 1
    # Print short OK status summary unless `--quiet` was specified.
    if not args.quiet:
        print(f"[env-preflight] OK (EDUOSS_ENV={cfg.eduoss_env})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
