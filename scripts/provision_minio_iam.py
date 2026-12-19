#!/usr/bin/env python3
"""Generate least-privilege MinIO IAM policy JSONs and service-account provisioning commands (Issue #20)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def build_iam_policies(
    bronze_bucket: str = "lakehouse-bronze",
    gold_bucket: str = "lakehouse-gold",
    backup_bucket: str = "lakehouse-backups",
    ml_features_bucket: str = "lakehouse-ml-features",
    ml_models_bucket: str = "lakehouse-ml-models",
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
                    "Resource": [f"arn:aws:s3:::{gold_bucket}"],
                },
                {
                    "Effect": "Allow",
                    "Action": ["s3:PutObject", "s3:GetObject"],
                    "Resource": [f"arn:aws:s3:::{gold_bucket}/*"],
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Write MinIO IAM policies and print mc provisioning commands.")
    parser.add_argument("--out-dir", default="deploy/minio-iam", help="Directory for policy JSON files")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    policies = build_iam_policies(
        bronze_bucket=os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze"),
        gold_bucket=os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold"),
        backup_bucket=os.getenv("MINIO_BUCKET_BACKUP", "lakehouse-backups"),
        ml_features_bucket=os.getenv("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features"),
        ml_models_bucket=os.getenv("MINIO_BUCKET_ML_MODELS", "lakehouse-ml-models"),
    )
    for name, doc in policies.items():
        (out_dir / f"{name}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    print(f"Wrote {len(policies)} MinIO IAM policy files to {out_dir}/")
    for name in policies:
        print(f"  mc admin policy create eduoss {name} {out_dir / f'{name}.json'}")
        print(f"  mc admin user svcacct add --policy {out_dir / f'{name}.json'} eduoss <MINIO_ROOT_USER>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
