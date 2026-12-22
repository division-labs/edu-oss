#!/usr/bin/env python3
"""Pydantic environment validator for edu-oss dev vs. production preflight checks (Issue #7)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError, model_validator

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


REPO_ROOT = Path(__file__).resolve().parents[1]
VALID_EDUOSS_ENVS = ("dev", "demo", "sandbox", "production")


class EduossRuntimeConfig(BaseModel):
    """Typed runtime configuration validating environment modes, non-mixing, and OIDC readiness."""

    eduoss_env: str = Field(default="dev", pattern="^(dev|demo|sandbox|production)$")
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
    ingestion_target: str = Field(default="lakehouse", pattern="^(lakehouse|postgres_ods)$")
    ingestion_tier: int = Field(default=3, ge=1, le=3)
    campus_marker_exists: bool = False
    synthetic_marker_exists: bool = False
    demo_auth_enabled: bool = False
    mail_demo_enabled: bool = False
    email_mode: str = Field(default="disabled", pattern="^(disabled|mailpit_demo|campus_relay)$")
    ml_profile_enabled: bool = False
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
        """Enforce synthetic-vs-campus isolation, standup secret hygiene, and OIDC/TLS gates.

        Returns:
            Validated ``EduossRuntimeConfig`` instance.

        Raises:
            ValueError: If source modes mix, markers conflict, or production secrets/OIDC fail.
        """
        # Enforce strict separation between synthetic SIS and real campus ERP ingestion.
        if self.source_mode == "campus" and self.source_erp == "synthetic":
            raise ValueError(
                "SOURCE_MODE=campus requires SOURCE_ERP in {banner, ethos, peoplesoft, jenzabar, csv}."
            )
        # Reject non-synthetic ERP identifiers when running in synthetic mode.
        if self.source_mode == "synthetic" and self.source_erp != "synthetic":
            raise ValueError(
                f"SOURCE_MODE=synthetic does not permit SOURCE_ERP={self.source_erp!r}."
            )
        # Protect real campus lakehouse files from accidental synthetic re-initialization.
        if self.campus_marker_exists and self.source_mode == "synthetic":
            raise ValueError(
                "Campus data marker (.campus_initialized) detected; SOURCE_MODE=synthetic is blocked to protect campus records."
            )
        # Block campus mode in sandbox/production until synthetic data has been purged.
        if self.eduoss_env in {"production", "sandbox"} and self.source_mode == "campus" and self.synthetic_marker_exists:
            raise ValueError(
                f"Synthetic data marker (.synthetic_initialized) detected under EDUOSS_ENV={self.eduoss_env} + "
                "SOURCE_MODE=campus. Run 'make purge-synthetic' before loading campus data."
            )
        # Skip standup-only credential and OIDC strictness checks in dev/demo modes.
        if self.eduoss_env != "production" and self.security_profile != "standup":
            return self
        if self.eduoss_env == "production" and self.security_profile != "standup":
            raise ValueError("EDUOSS_ENV=production requires EDUOSS_SECURITY_PROFILE=standup.")

        # Reject demo-only Dex OIDC and Mailpit profiles in production/standup environments.
        issuer_lower = self.oidc_issuer_url.strip().rstrip("/").lower()
        if self.demo_auth_enabled or issuer_lower.endswith("/dex") or "://dex:" in issuer_lower:
            raise ValueError(
                "EDUOSS_ENV=production / standup forbids --profile demo-auth or embedded Dex local OIDC issuers; "
                "configure your campus OIDC_ISSUER_URL (Entra ID, Okta, Shibboleth) instead."
            )
        # Reject local Mailpit relay in production/standup environments.
        if self.mail_demo_enabled or self.email_mode == "mailpit_demo":
            raise ValueError(
                "EDUOSS_ENV=production / standup forbids --profile mail-demo or EDUOSS_EMAIL_MODE=mailpit_demo; "
                "configure EDUOSS_EMAIL_MODE=campus_relay or disabled."
            )

        # Verify all required platform passwords and signing secrets are non-placeholder >=12 chars.
        secret_fields = {
            "SIS_POSTGRES_PASSWORD": self.sis_postgres_password,
            "MINIO_ROOT_PASSWORD": self.minio_root_password,
            # Check Superset and Frappe secrets.
            "SUPERSET_SECRET_KEY": self.superset_secret_key,
            "SUPERSET_PASSWORD": self.superset_password,
            "SUPERSET_DB_PASSWORD": self.superset_db_password,
            "FRAPPE_PASSWORD": self.frappe_password,
            # Check OpenMetadata, Tabularis, backup GPG, and OIDC secrets.
            "OM_DB_PASSWORD": self.om_db_password,
            "TABULARIS_WEB_PROXY_SECRET": self.tabularis_web_proxy_secret,
            "TABULARIS_SECRET_KEY": self.tabularis_secret_key,
            # Require strong passphrase and OIDC signing secrets.
            "BACKUP_GPG_PASSPHRASE": self.backup_gpg_passphrase,
            "OIDC_CLIENT_SECRET": self.oidc_client_secret,
            "OAUTH2_PROXY_COOKIE_SECRET": self.oauth2_proxy_cookie_secret,
        }
        # Include MLflow database password whenever ML profile or password is configured.
        if self.ml_profile_enabled or self.mlflow_db_password:
            secret_fields["MLFLOW_DB_PASSWORD"] = self.mlflow_db_password
        # Reject any weak, empty, or placeholder secrets in production/standup mode.
        weak = [k for k, v in secret_fields.items() if _is_weak_or_placeholder(v)]
        if weak:
            raise ValueError(
                f"EDUOSS_ENV=production rejected placeholder, default, or <12-char secrets: {', '.join(weak)}"
            )
        # Validate cookie secret AES key length, HTTPS OIDC issuer, and client ID.
        if not _is_valid_cookie_secret(self.oauth2_proxy_cookie_secret):
            raise ValueError(
                "OAUTH2_PROXY_COOKIE_SECRET must decode to 16, 24, or 32 bytes for oauth2-proxy AES cipher."
            )
        # Require HTTPS scheme on external OIDC issuer and non-empty client identifier.
        if not self.oidc_issuer_url.startswith("https://"):
            raise ValueError("EDUOSS_ENV=production requires OIDC_ISSUER_URL starting with 'https://'.")
        if not self.oidc_client_id.strip():
            raise ValueError("EDUOSS_ENV=production requires a non-empty OIDC_CLIENT_ID.")
        # Permit OpenMetadata basic auth fallback unless OIDC domain strictness is enforced.
        if self.security_profile == "standup" and self.eduoss_env == "production" and self.om_auth_provider == "basic":
            # Allow explicit override only when OIDC is not used for OpenMetadata, otherwise warn/enforce via OIDC_ALLOWED_DOMAINS
            pass
        # Enforce domain allowlist and file-backed secret requirements when strict flags are set.
        if self.oidc_allowed_domains.strip() == "*" and self.security_profile == "standup" and os.getenv("EDUOSS_STRICT_STANDUP_DOMAINS", "").strip().lower() in {"1", "true", "yes"}:
            raise ValueError("EDUOSS_SECURITY_PROFILE=standup forbids wildcard OIDC_ALLOWED_DOMAINS='*'.")
        # Disallow inline plaintext secret keys when Docker `*_FILE` secrets are mandated.
        if self.require_file_secrets and self.inline_secret_keys:
            raise ValueError(
                "EDUOSS_REQUIRE_FILE_SECRETS=true forbids inline plaintext secrets without *_FILE: "
                # List offending inline secret variable names alphabetically.
                + ", ".join(sorted(self.inline_secret_keys))
            )
        return self


def validate_environment(
    env: dict[str, str] | None = None,
    data_dir: Path | None = None,
) -> EduossRuntimeConfig:
    """Validate the provided (or ``os.environ``) dictionary against ``EduossRuntimeConfig``.

    Args:
        env: Optional environment mapping overriding ``os.environ``.
        data_dir: Optional data directory override for marker detection.

    Returns:
        Validated ``EduossRuntimeConfig`` instance.

    Raises:
        pydantic.ValidationError: If any field or production constraint fails validation.
    """
    # Resolve data directory markers and normalized ingestion routing defaults.
    src = dict(os.environ) if env is None else env
    resolved_data = data_dir if data_dir is not None else Path(src.get("EDUOSS_DATA_DIR", str(REPO_ROOT / "data")))
    campus_marker = (resolved_data / ".campus_initialized").exists()
    synthetic_marker = (resolved_data / ".synthetic_initialized").exists()
    # Default SOURCE_ERP and INGESTION_TIER according to synthetic vs campus mode.
    source_mode = src.get("SOURCE_MODE", "synthetic").strip().lower() or "synthetic"
    default_erp = "synthetic" if source_mode == "synthetic" else "banner"
    source_erp = src.get("SOURCE_ERP", "").strip().lower() or default_erp
    # Resolve storage target and default progressive tier (3 for synthetic, 1 for campus).
    ingestion_target = src.get("INGESTION_TARGET", "lakehouse").strip().lower() or "lakehouse"
    default_tier = "3" if source_mode == "synthetic" else "1"
    tier_raw = src.get("INGESTION_TIER", "").strip() or default_tier
    # Parse INGESTION_TIER cleanly into Pydantic ValidationError on non-numeric strings.
    try:
        tier_val = int(tier_raw)
    except ValueError as exc:
        # Raise structured Pydantic ValidationError matching `ingestion_tier` field location.
        raise ValidationError.from_exception_data(
            "EduossRuntimeConfig",
            [{"type": "int_parsing", "loc": ("ingestion_tier",), "input": tier_raw}],
        ) from exc
    # Parse Compose profiles and security posture flags from environment strings.
    compose_profiles = {
        p.strip().lower()
        for p in src.get("COMPOSE_PROFILES", "").split(",")
        # Exclude empty profile tokens from trailing or repeated commas.
        if p.strip()
    }
    demo_auth_flag = src.get("EDUOSS_DEMO_AUTH", "").strip().lower() in {"1", "true", "yes"}
    # Derive security profile (`standup` in production, `demo` otherwise) and MFA default.
    env_mode = src.get("EDUOSS_ENV", "dev").strip().lower() or "dev"
    sec_profile = src.get("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    raw_mfa = src.get("EDUOSS_REQUIRE_MFA", "").strip().lower()
    # Default MFA enforcement to True under `standup` when `EDUOSS_REQUIRE_MFA` is unset.
    mfa_req = raw_mfa in {"1", "true", "yes"} if raw_mfa else (sec_profile == "standup")
    # Flag whether inline secrets without `*_FILE` must be rejected at validation time.
    req_file_secrets = src.get("EDUOSS_REQUIRE_FILE_SECRETS", "").strip().lower() in {"1", "true", "yes"}
    # Track any inline plaintext secrets provided alongside `EDUOSS_REQUIRE_FILE_SECRETS`.
    tracked_secret_keys = (
        "SIS_POSTGRES_PASSWORD",
        "MINIO_ROOT_PASSWORD",
        # Superset & Frappe credential keys.
        "SUPERSET_SECRET_KEY",
        "SUPERSET_PASSWORD",
        "SUPERSET_DB_PASSWORD",
        "FRAPPE_PASSWORD",
        # OpenMetadata, Tabularis, backup GPG, and OIDC secret keys.
        "OM_DB_PASSWORD",
        "TABULARIS_WEB_PROXY_SECRET",
        "TABULARIS_SECRET_KEY",
        # Backup passphrase and OIDC secret keys.
        "BACKUP_GPG_PASSPHRASE",
        "OIDC_CLIENT_SECRET",
        "OAUTH2_PROXY_COOKIE_SECRET",
    )
    inline_keys = tuple(k for k in tracked_secret_keys if src.get(k, "").strip())
    # Instantiate and validate full `EduossRuntimeConfig` Pydantic model.
    return EduossRuntimeConfig(
        eduoss_env=env_mode,
        security_profile=sec_profile,
        crypto_profile=src.get("EDUOSS_CRYPTO_PROFILE", "classical_modern").strip().lower() or "classical_modern",
        # Populate file-secret policy, MFA, OIDC domain allowlist, and OpenMetadata auth mode.
        require_file_secrets=req_file_secrets,
        inline_secret_keys=inline_keys,
        mfa_required=mfa_req,
        oidc_allowed_domains=src.get("OIDC_ALLOWED_DOMAINS", "*").strip() or "*",
        # Populate ingestion routing, markers, and active Compose profile booleans.
        om_auth_provider=src.get("OM_AUTH_PROVIDER", "basic").strip().lower() or "basic",
        source_mode=source_mode,
        source_erp=source_erp,
        ingestion_target=ingestion_target,
        # Populate tier, initialization markers, and demo/mail/ML flags.
        ingestion_tier=tier_val,
        campus_marker_exists=campus_marker,
        synthetic_marker_exists=synthetic_marker,
        demo_auth_enabled=("demo-auth" in compose_profiles) or demo_auth_flag,
        # Resolve service passwords from `<KEY>_FILE` Docker secrets or inline env vars.
        mail_demo_enabled=("mail-demo" in compose_profiles),
        email_mode=src.get("EDUOSS_EMAIL_MODE", "disabled").strip().lower() or "disabled",
        ml_profile_enabled="ml" in compose_profiles,
        sis_postgres_password=resolve_secret(src, "SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
        # Resolve MinIO, Superset, and Frappe passwords.
        minio_root_password=resolve_secret(src, "MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        superset_secret_key=resolve_secret(src, "SUPERSET_SECRET_KEY", "change_me_superset_secret_key"),
        superset_password=resolve_secret(src, "SUPERSET_PASSWORD", "admin"),
        superset_db_password=resolve_secret(src, "SUPERSET_DB_PASSWORD", "change_me_superset_db"),
        # Resolve Frappe, OpenMetadata, Tabularis, and backup encryption secrets.
        frappe_password=resolve_secret(src, "FRAPPE_PASSWORD", "admin"),
        om_db_password=resolve_secret(src, "OM_DB_PASSWORD", "openmetadata_local_pw"),
        tabularis_web_proxy_secret=resolve_secret(src, "TABULARIS_WEB_PROXY_SECRET", "change_me_tabularis_proxy_secret_32chars"),
        tabularis_secret_key=resolve_secret(src, "TABULARIS_SECRET_KEY", "change_me_tabularis_secret_key_16"),
        # Resolve GPG passphrase, MLflow DB password, and external OIDC credentials.
        backup_gpg_passphrase=resolve_secret(src, "BACKUP_GPG_PASSPHRASE", "change_me_backup_gpg_passphrase"),
        mlflow_db_password=resolve_secret(src, "MLFLOW_DB_PASSWORD", ""),
        oidc_issuer_url=src.get("OIDC_ISSUER_URL", "").strip(),
        oidc_client_id=src.get("OIDC_CLIENT_ID", "").strip(),
        # Resolve OIDC client secret and oauth2-proxy AES cookie secret.
        oidc_client_secret=resolve_secret(src, "OIDC_CLIENT_SECRET", ""),
        oauth2_proxy_cookie_secret=resolve_secret(src, "OAUTH2_PROXY_COOKIE_SECRET", ""),
    )


def main() -> int:
    """CLI entry point for validating ``.env`` secrets and OIDC preflight constraints.

    Returns:
        ``0`` when validation succeeds, ``1`` on validation failure.
    """
    # Parse `--quiet` flag and load `.env` variables before running Pydantic validation.
    parser = argparse.ArgumentParser(description="Validate edu-oss environment secrets and OIDC preflight.")
    parser.add_argument("--quiet", action="store_true", help="Suppress OK status output")
    args = parser.parse_args()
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
