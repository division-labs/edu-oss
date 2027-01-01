#!/usr/bin/env python3
"""Generate least-privilege MinIO IAM policy JSONs and service-account provisioning commands (Issue #20)."""

from __future__ import annotations

from eduoss.core.urls import resolve_internal_service_url

import argparse
import json
import os
from pathlib import Path

DEFAULT_SCOPED_ACCOUNTS: tuple[tuple[str, str, str], ...] = (
    ("bronze-writer", "MINIO_BRONZE_WRITER_ACCESS_KEY", "MINIO_BRONZE_WRITER_SECRET_KEY"),
    ("gold-reader", "MINIO_GOLD_READER_ACCESS_KEY", "MINIO_GOLD_READER_SECRET_KEY"),
    ("gold-writer", "MINIO_GOLD_WRITER_ACCESS_KEY", "MINIO_GOLD_WRITER_SECRET_KEY"),
    ("statutory-reader", "MINIO_STATUTORY_READER_ACCESS_KEY", "MINIO_STATUTORY_READER_SECRET_KEY"),
    ("backup-writer", "MINIO_BACKUP_WRITER_ACCESS_KEY", "MINIO_BACKUP_WRITER_SECRET_KEY"),
    ("ml-pipeline-rw", "MINIO_ML_PIPELINE_ACCESS_KEY", "MINIO_ML_PIPELINE_SECRET_KEY"),
)


def build_iam_policies(
    bronze_bucket: str = "lakehouse-bronze",
    gold_bucket: str = "lakehouse-gold",
    backup_bucket: str = "lakehouse-backups",
    ml_features_bucket: str = "lakehouse-ml-features",
    ml_models_bucket: str = "lakehouse-ml-models",
    statutory_bucket: str = "lakehouse-statutory-filings",
) -> dict[str, dict[str, object]]:
    """Return least-privilege S3 IAM policy documents for each edu-oss workload role."""
    return {
        "bronze-writer": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [f"arn:aws:s3:::{bronze_bucket}"],
                },
                {
                    "Effect": "Allow",
                    "Action": ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
                    "Resource": [f"arn:aws:s3:::{bronze_bucket}/*"],
                },
            ],
        },
        "gold-reader": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [f"arn:aws:s3:::{gold_bucket}"],
                },
                {
                    "Effect": "Allow",
                    "Action": ["s3:GetObject"],
                    "Resource": [f"arn:aws:s3:::{gold_bucket}/*"],
                },
            ],
        },
        "gold-writer": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [
                        f"arn:aws:s3:::{gold_bucket}",
                        f"arn:aws:s3:::{statutory_bucket}",
                    ],
                },
                {
                    "Effect": "Allow",
                    "Action": ["s3:PutObject", "s3:GetObject"],
                    "Resource": [
                        f"arn:aws:s3:::{gold_bucket}/*",
                        f"arn:aws:s3:::{statutory_bucket}/*",
                    ],
                },
            ],
        },
        "statutory-reader": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [f"arn:aws:s3:::{statutory_bucket}"],
                },
                {
                    "Effect": "Allow",
                    "Action": ["s3:GetObject"],
                    "Resource": [f"arn:aws:s3:::{statutory_bucket}/*"],
                },
                {
                    "Effect": "Allow",
                    "Action": ["s3:PutObject"],
                    "Resource": [f"arn:aws:s3:::{statutory_bucket}/*/receipts/*"],
                },
            ],
        },
        "backup-writer": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [f"arn:aws:s3:::{backup_bucket}"],
                },
                {
                    "Effect": "Allow",
                    "Action": ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
                    "Resource": [f"arn:aws:s3:::{backup_bucket}/*"],
                },
            ],
        },
        "ml-pipeline-rw": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [
                        f"arn:aws:s3:::{ml_features_bucket}",
                        f"arn:aws:s3:::{ml_models_bucket}",
                    ],
                },
                {
                    "Effect": "Allow",
                    "Action": [
                        "s3:GetObject",
                        "s3:PutObject",
                        "s3:AbortMultipartUpload",
                        "s3:ListMultipartUploadParts",
                    ],
                    "Resource": [
                        f"arn:aws:s3:::{ml_features_bucket}/*",
                        f"arn:aws:s3:::{ml_models_bucket}/*",
                    ],
                },
            ],
        },
    }


def build_office_iam_policy(
    office_id: str,
    minio_prefix: str,
    *,
    workspace_bucket: str = "lakehouse-ml-features",
    gold_bucket: str = "lakehouse-gold",
) -> dict[str, object]:
    """Return a prefix-scoped S3 IAM policy for an authorized office workspace."""
    clean_prefix = minio_prefix.strip().lstrip("/")
    if not clean_prefix or ".." in clean_prefix or "\\" in clean_prefix:
        raise ValueError(f"Invalid office minio_prefix for {office_id!r}: {minio_prefix!r}")
    if not clean_prefix.endswith("/"):
        clean_prefix = f"{clean_prefix}/"
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                "Resource": [f"arn:aws:s3:::{workspace_bucket}"],
                "Condition": {"StringLike": {"s3:prefix": [f"{clean_prefix}*"]}},
            },
            {
                "Effect": "Allow",
                "Action": [
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:DeleteObject",
                    "s3:AbortMultipartUpload",
                    "s3:ListMultipartUploadParts",
                ],
                "Resource": [f"arn:aws:s3:::{workspace_bucket}/{clean_prefix}*"],
            },
            {
                "Effect": "Allow",
                "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                "Resource": [f"arn:aws:s3:::{gold_bucket}"],
            },
            {
                "Effect": "Allow",
                "Action": ["s3:GetObject"],
                "Resource": [f"arn:aws:s3:::{gold_bucket}/*"],
            },
        ],
    }


def provision_office_minio_accounts(
    offices: list[dict[str, object]],
    *,
    endpoint: str | None = None,
    root_user: str | None = None,
    root_password: str | None = None,
    env_map: dict[str, str] | None = None,
) -> dict[str, str]:
    """Idempotently register prefix-scoped MinIO policies & service accounts per office."""
    from minio.credentials.providers import StaticProvider
    from minio.error import MinioAdminException, S3Error
    from minio.minioadmin import MinioAdmin

    src_env = dict(os.environ) if env_map is None else env_map
    raw_ep = (endpoint or resolve_internal_service_url("minio", env=dict(src_env))).strip()
    secure = raw_ep.startswith("https://")
    host = raw_ep.replace("https://", "").replace("http://", "").rstrip("/")
    admin = MinioAdmin(
        endpoint=host,
        credentials=StaticProvider(
            access_key=root_user or src_env.get("MINIO_ROOT_USER", "minioadmin"),
            secret_key=root_password or src_env.get("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        ),
        secure=secure,
    )
    workspace_bucket = src_env.get("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features")
    gold_bucket = src_env.get("MINIO_BUCKET_GOLD", "lakehouse-gold")
    results: dict[str, str] = {}
    for off in offices:
        office_id = str(off.get("office_id") or "").strip()
        minio_prefix = str(off.get("minio_prefix") or f"offices/{office_id}/").strip()
        if not office_id:
            continue
        policy_name = f"office-{office_id}"
        policy_doc = build_office_iam_policy(
            office_id,
            minio_prefix,
            workspace_bucket=workspace_bucket,
            gold_bucket=gold_bucket,
        )
        admin.policy_add(policy_name, policy=policy_doc)
        env_slug = office_id.upper().replace("-", "_")
        ak = src_env.get(f"MINIO_OFFICE_{env_slug}_ACCESS_KEY", "").strip()
        sk = src_env.get(f"MINIO_OFFICE_{env_slug}_SECRET_KEY", "").strip()
        if ak and sk:
            try:
                admin.add_service_account(access_key=ak, secret_key=sk, name=f"eduoss-{policy_name}", policy=policy_doc)
                results[office_id] = "created"
            except (MinioAdminException, S3Error, ValueError, RuntimeError, OSError):
                admin.update_service_account(access_key=ak, secret_key=sk, name=f"eduoss-{policy_name}", policy=policy_doc)
                results[office_id] = "updated"
        else:
            results[office_id] = "policy_only"
    return results


def provision_minio_service_accounts(
    policies: dict[str, dict[str, object]],
    *,
    endpoint: str | None = None,
    root_user: str | None = None,
    root_password: str | None = None,
    env_map: dict[str, str] | None = None,
) -> dict[str, str]:
    """Idempotently register policies and scoped service accounts on live MinIO via MinioAdmin."""
    from minio.credentials.providers import StaticProvider
    from minio.error import MinioAdminException, S3Error
    from minio.minioadmin import MinioAdmin

    src_env = dict(os.environ) if env_map is None else env_map
    raw_ep = (endpoint or resolve_internal_service_url("minio", env=dict(src_env))).strip()
    secure = raw_ep.startswith("https://")
    host = raw_ep.replace("https://", "").replace("http://", "").rstrip("/")
    admin = MinioAdmin(
        endpoint=host,
        credentials=StaticProvider(
            access_key=root_user or src_env.get("MINIO_ROOT_USER", "minioadmin"),
            secret_key=root_password or src_env.get("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        ),
        secure=secure,
    )
    results: dict[str, str] = {}
    for policy_name, ak_var, sk_var in DEFAULT_SCOPED_ACCOUNTS:
        policy_doc = policies[policy_name]
        admin.policy_add(policy_name, policy=policy_doc)
        ak = src_env.get(ak_var, "").strip()
        sk = src_env.get(sk_var, "").strip()
        if ak and sk:
            try:
                admin.add_service_account(access_key=ak, secret_key=sk, name=f"eduoss-{policy_name}", policy=policy_doc)
                results[policy_name] = "created"
            except (MinioAdminException, S3Error, ValueError, RuntimeError, OSError):
                admin.update_service_account(access_key=ak, secret_key=sk, name=f"eduoss-{policy_name}", policy=policy_doc)
                results[policy_name] = "updated"
        else:
            results[policy_name] = "policy_only"
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write MinIO IAM policies and optionally apply live service accounts.")
    parser.add_argument("--out-dir", default="deploy/minio-iam", help="Directory for policy JSON files")
    parser.add_argument("--apply", action="store_true", help="Provision policies & service accounts on live MinIO")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    policies = build_iam_policies(
        bronze_bucket=os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze"),
        gold_bucket=os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold"),
        backup_bucket=os.getenv("MINIO_BUCKET_BACKUP", "lakehouse-backups"),
        ml_features_bucket=os.getenv("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features"),
        ml_models_bucket=os.getenv("MINIO_BUCKET_ML_MODELS", "lakehouse-ml-models"),
        statutory_bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings"),
    )
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, doc in policies.items():
            (out_dir / f"{name}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {len(policies)} MinIO IAM policy files to {out_dir}/")
    except OSError:
        if not args.apply:
            raise
        print(f"Skipping policy file export to read-only path {out_dir}/ during --apply")
    if args.apply:
        applied = provision_minio_service_accounts(policies)
        print(f"Applied live MinIO IAM service accounts: {applied}")
    else:
        for name in policies:
            print(f"  mc admin policy create eduoss {name} {out_dir / f'{name}.json'}")
            print(f"  mc admin user svcacct add --policy {out_dir / f'{name}.json'} eduoss <MINIO_ROOT_USER>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
