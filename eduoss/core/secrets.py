#!/usr/bin/env python3
"""Scoped credential, Docker _FILE secret, and DB TLS helper for edu-oss (Issue #20)."""

from __future__ import annotations

from eduoss.core.urls import resolve_internal_service_url

import os
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from typing import NotRequired

    from minio import Minio


class PgConnectKwargs(TypedDict):
    """Typed psycopg2 connection arguments returned by `get_pg_connect_kwargs`."""

    host: str
    port: int
    dbname: str
    user: str
    password: str
    sslmode: str
    sslrootcert: NotRequired[str]

MINIO_SERVICE_ACCOUNT_ENV_MAP: dict[str, tuple[str, str]] = {
    "bronze-writer": ("MINIO_BRONZE_WRITER_ACCESS_KEY", "MINIO_BRONZE_WRITER_SECRET_KEY"),
    "gold-reader": ("MINIO_GOLD_READER_ACCESS_KEY", "MINIO_GOLD_READER_SECRET_KEY"),
    "gold-writer": ("MINIO_GOLD_WRITER_ACCESS_KEY", "MINIO_GOLD_WRITER_SECRET_KEY"),
    "statutory-reader": ("MINIO_STATUTORY_READER_ACCESS_KEY", "MINIO_STATUTORY_READER_SECRET_KEY"),
    "backup-writer": ("MINIO_BACKUP_WRITER_ACCESS_KEY", "MINIO_BACKUP_WRITER_SECRET_KEY"),
    "ml-pipeline-rw": ("MINIO_ML_PIPELINE_ACCESS_KEY", "MINIO_ML_PIPELINE_SECRET_KEY"),
    "admin": ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"),
}


def get_secret(key: str, default: str = "") -> str:
    """Resolve secret from `<KEY>_FILE` if configured (fail-closed), else `<KEY>` env var, else `default`."""
    file_path = os.getenv(f"{key}_FILE", "").strip()
    if file_path:
        p = Path(file_path)
        if not p.is_file():
            raise FileNotFoundError(f"{key}_FILE points to missing or unreadable file: {file_path}")
        secret_val = p.read_text(encoding="utf-8").strip()
        if not secret_val:
            raise ValueError(f"{key}_FILE is empty: {file_path}")
        return secret_val
    val = os.getenv(key, "").strip()
    return val if val else default


def get_pg_connect_kwargs(port: int | None = None) -> PgConnectKwargs:
    """Return psycopg2 connection kwargs honoring Docker _FILE secrets and production TLS."""
    eduoss_env = os.getenv("EDUOSS_ENV", "demo").strip().lower()
    default_ssl = "require" if eduoss_env == "production" else "prefer"
    default_pw = "" if eduoss_env == "production" else "change_me_local_oltp"
    password = get_secret("SIS_POSTGRES_PASSWORD", default_pw)
    if eduoss_env == "production" and not password:
        raise RuntimeError("EDUOSS_ENV=production requires SIS_POSTGRES_PASSWORD or SIS_POSTGRES_PASSWORD_FILE.")
    kwargs: PgConnectKwargs = {
        "host": os.getenv("SIS_POSTGRES_HOST", "127.0.0.1"),
        "port": port or int(os.getenv("SIS_POSTGRES_PORT", "5432")),
        "dbname": os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
        "user": os.getenv("SIS_POSTGRES_USER", "sis_admin"),
        "password": password,
        "sslmode": os.getenv("SIS_POSTGRES_SSLMODE", default_ssl),
    }
    ssl_root = os.getenv("SIS_POSTGRES_SSLROOTCERT", "").strip()
    if ssl_root:
        kwargs["sslrootcert"] = ssl_root
    return kwargs


def get_minio_credentials(account_role: str = "admin") -> tuple[str, str]:
    """Return scoped (access_key, secret_key) for MinIO service account roles.

    In `EDUOSS_ENV=production`, pipeline roles (`bronze-writer`, `gold-reader`,
    `gold-writer`, `backup-writer`) must be provisioned and refuse root fallback.
    """
    if account_role not in MINIO_SERVICE_ACCOUNT_ENV_MAP:
        raise ValueError(f"Unknown MinIO service account role: {account_role}")
    ak_var, sk_var = MINIO_SERVICE_ACCOUNT_ENV_MAP[account_role]
    ak = get_secret(ak_var, "")
    sk = get_secret(sk_var, "")
    if ak and sk:
        return ak, sk

    eduoss_env = os.getenv("EDUOSS_ENV", "demo").strip().lower()
    if eduoss_env == "production":
        if account_role != "admin":
            raise RuntimeError(
                f"EDUOSS_ENV=production requires scoped MinIO credentials ({ak_var}/{sk_var}) "
                "and prohibits falling back to MINIO_ROOT_USER."
            )
        root_ak = get_secret("MINIO_ROOT_USER", "")
        root_sk = get_secret("MINIO_ROOT_PASSWORD", "")
        if not root_ak or not root_sk:
            raise RuntimeError("EDUOSS_ENV=production requires MINIO_ROOT_USER and MINIO_ROOT_PASSWORD(_FILE).")
        return root_ak, root_sk
    return (
        get_secret("MINIO_ROOT_USER", "minioadmin"),
        get_secret("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
    )


def get_s3_client_config(account_role: str = "admin") -> dict[str, object]:
    """Resolve cloud-pluggable S3/MinIO endpoint, IAM/IRSA mode, SSE-KMS, and credentials (#141)."""
    raw_ep = (
        os.getenv("EDUOSS_S3_ENDPOINT", "").strip()
        or resolve_internal_service_url("minio")
    )
    secure = raw_ep.startswith("https://")
    endpoint = raw_ep.replace("http://", "").replace("https://", "").rstrip("/")
    use_iam = os.getenv("EDUOSS_S3_USE_IAM_ROLE", "").strip().lower() in {"1", "true", "yes"}
    ak, sk = ("", "") if use_iam else get_minio_credentials(account_role=account_role)
    return {
        "endpoint": endpoint,
        "secure": secure,
        "region": os.getenv("EDUOSS_S3_REGION", os.getenv("AWS_DEFAULT_REGION", "us-east-1")).strip() or "us-east-1",
        "use_iam_role": use_iam,
        "access_key": ak,
        "secret_key": sk,
        "sse_mode": os.getenv("MINIO_SSE_MODE", "").strip().upper(),
        "kms_key_id": get_secret("KMS_KEY_ID", ""),
    }


def get_minio_client(account_role: str = "admin") -> Minio:
    """Construct a Minio client using scoped IAM service account credentials or IAM/IRSA provider."""
    from minio import Minio

    cfg = get_s3_client_config(account_role=account_role)
    if cfg["use_iam_role"]:
        from minio.credentials.providers import IamAwsProvider

        return Minio(
            str(cfg["endpoint"]),
            credentials=IamAwsProvider(),
            region=str(cfg["region"]),
            secure=bool(cfg["secure"]),
        )
    return Minio(
        str(cfg["endpoint"]),
        access_key=str(cfg["access_key"]),
        secret_key=str(cfg["secret_key"]),
        region=str(cfg["region"]),
        secure=bool(cfg["secure"]),
    )
