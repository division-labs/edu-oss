#!/usr/bin/env python3
"""Scoped credential, Docker _FILE secret, and DB TLS helper for edu-oss (Issue #20)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from minio import Minio


class PgConnectKwargs(TypedDict, total=False):
    """Typed psycopg2 connection arguments returned by `get_pg_connect_kwargs`."""

    host: str
    port: int
    dbname: str
    user: str
    password: str
    sslmode: str
    sslrootcert: str

MINIO_SERVICE_ACCOUNT_ENV_MAP: dict[str, tuple[str, str]] = {
    "bronze-writer": ("MINIO_BRONZE_WRITER_ACCESS_KEY", "MINIO_BRONZE_WRITER_SECRET_KEY"),
    "gold-reader": ("MINIO_GOLD_READER_ACCESS_KEY", "MINIO_GOLD_READER_SECRET_KEY"),
    "gold-writer": ("MINIO_GOLD_WRITER_ACCESS_KEY", "MINIO_GOLD_WRITER_SECRET_KEY"),
    "backup-writer": ("MINIO_BACKUP_WRITER_ACCESS_KEY", "MINIO_BACKUP_WRITER_SECRET_KEY"),
    "ml-pipeline-rw": ("MINIO_ML_PIPELINE_ACCESS_KEY", "MINIO_ML_PIPELINE_SECRET_KEY"),
    "admin": ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"),
}


def get_secret(key: str, default: str = "") -> str:
    """Resolve secret from `<KEY>_FILE` if mounted, else `<KEY>` env var, else `default`."""
    file_path = os.getenv(f"{key}_FILE", "").strip()
    if file_path:
        p = Path(file_path)
        if p.is_file():
            return p.read_text(encoding="utf-8").strip()
    val = os.getenv(key, "").strip()
    return val if val else default


def get_pg_connect_kwargs(port: int | None = None) -> PgConnectKwargs:
    """Return psycopg2 connection kwargs honoring Docker _FILE secrets and production TLS."""
    eduoss_env = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    default_ssl = "require" if eduoss_env == "production" else "prefer"
    kwargs: PgConnectKwargs = {
        "host": os.getenv("SIS_POSTGRES_HOST", "127.0.0.1"),
        "port": port or int(os.getenv("SIS_POSTGRES_PORT", "5432")),
        "dbname": os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
        "user": os.getenv("SIS_POSTGRES_USER", "sis_admin"),
        "password": get_secret("SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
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

    eduoss_env = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    if eduoss_env == "production" and account_role != "admin":
        raise RuntimeError(
            f"EDUOSS_ENV=production requires scoped MinIO credentials ({ak_var}/{sk_var}) "
            "and prohibits falling back to MINIO_ROOT_USER."
        )
    return (
        get_secret("MINIO_ROOT_USER", "minioadmin"),
        get_secret("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
    )


def get_minio_client(account_role: str = "admin") -> Minio:
    """Construct a Minio client using scoped IAM service account credentials."""
    from minio import Minio

    raw_ep = os.getenv("MINIO_ENDPOINT", "http://127.0.0.1:9000").strip()
    secure = raw_ep.startswith("https://")
    endpoint = raw_ep.replace("http://", "").replace("https://", "").rstrip("/")
    ak, sk = get_minio_credentials(account_role=account_role)
    return Minio(endpoint, access_key=ak, secret_key=sk, secure=secure)
