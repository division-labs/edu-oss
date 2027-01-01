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
    """Return least-privilege S3 IAM policy documents for each edu-oss workload role.

    Args:
        bronze_bucket: S3 bucket for Bronze Parquet/Iceberg landings.
        gold_bucket: S3 bucket for Gold analytical exports.
        backup_bucket: S3 bucket for off-host PITR backup snapshots.
        ml_features_bucket: S3 bucket for ML feature tables.
        ml_models_bucket: S3 bucket for serialized MLflow/XGBoost artifacts.

    Returns:
        Dictionary mapping IAM role names to AWS/MinIO S3 policy documents.
    """
    return {
        "bronze-writer": {
            "Version": "2012-10-17",
            # Allow dlt ingestion to inspect Bronze bucket and upload multipart Parquet objects.
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [f"arn:aws:s3:::{bronze_bucket}"],
                },
                {
                    # Write-only object + multipart upload actions on `bronze_bucket/*`.
                    "Effect": "Allow",
                    "Action": ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
                    "Resource": [f"arn:aws:s3:::{bronze_bucket}/*"],
                },
            ],
        },
        # Read-only BI/consumer IAM role scoped strictly to `gold_bucket`.
        "gold-reader": {
            "Version": "2012-10-17",
            # Grant read-only object access to BI/analytics consumers on `gold_bucket`.
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [f"arn:aws:s3:::{gold_bucket}"],
                },
                {
                    # Restrict object operations strictly to `s3:GetObject`.
                    "Effect": "Allow",
                    "Action": ["s3:GetObject"],
                    "Resource": [f"arn:aws:s3:::{gold_bucket}/*"],
                },
            ],
        },
        # Dagster/dbt Gold publisher role (PutObject + GetObject without Delete).
        "gold-writer": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    # Permit bucket listing across gold and statutory filing buckets.
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    # Scope bucket list permissions strictly to gold and statutory buckets.
                    "Resource": [
                        f"arn:aws:s3:::{gold_bucket}",
                        f"arn:aws:s3:::{statutory_bucket}",
                    ],
                },
                {
                    # Permit PutObject and GetObject on Gold and Statutory prefixes without Delete permissions.
                    "Effect": "Allow",
                    "Action": ["s3:PutObject", "s3:GetObject"],
                    # Keep object-level writes additive so published filing artifacts remain immutable.
                    "Resource": [
                        f"arn:aws:s3:::{gold_bucket}/*",
                        f"arn:aws:s3:::{statutory_bucket}/*",
                    ],
                },
            ],
        },
        # Least-privilege statutory reviewer role: read-only vault access plus receipt uploads.
        "statutory-reader": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    # Allow listing the statutory filing bucket to locate term bundles.
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [f"arn:aws:s3:::{statutory_bucket}"],
                },
                {
                    # Allow downloading published IPEDS/SLDS/NSC packages and manifests read-only.
                    "Effect": "Allow",
                    "Action": ["s3:GetObject"],
                    "Resource": [f"arn:aws:s3:::{statutory_bucket}/*"],
                },
                {
                    # Allow uploading official submission receipts strictly under `*/receipts/*`.
                    "Effect": "Allow",
                    "Action": ["s3:PutObject"],
                    "Resource": [f"arn:aws:s3:::{statutory_bucket}/*/receipts/*"],
                },
            ],
        },
        # Backup cron write-only IAM role isolated to `backup_bucket`.
        "backup-writer": {
            "Version": "2012-10-17",
            # Isolate PITR backup cron strictly to `backup_bucket` (append/upload only).
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [f"arn:aws:s3:::{backup_bucket}"],
                },
                {
                    # Write-only backup uploads; cannot delete or overwrite outside `backup_bucket`.
                    "Effect": "Allow",
                    "Action": ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
                    "Resource": [f"arn:aws:s3:::{backup_bucket}/*"],
                },
            ],
        },
        # ML pipeline read/write IAM role scoped to features and models buckets.
        "ml-pipeline-rw": {
            "Version": "2012-10-17",
            "Statement": [
                {
                    # Permit listing ML feature and model artifact buckets.
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    # Scope bucket list permissions strictly to ML feature and model buckets.
                    "Resource": [
                        f"arn:aws:s3:::{ml_features_bucket}",
                        f"arn:aws:s3:::{ml_models_bucket}",
                    ],
                },
                {
                    # Allow read/write/multipart operations across both ML S3 buckets.
                    "Effect": "Allow",
                    "Action": [
                        "s3:GetObject",
                        "s3:PutObject",
                        # Multipart upload actions for large MLflow model checkpoints.
                        "s3:AbortMultipartUpload",
                        "s3:ListMultipartUploadParts",
                    ],
                    # Scope object ARNs to ML feature and model prefixes only.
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
    """Return a prefix-scoped S3 IAM policy for an authorized office workspace.

    Args:
        office_id: Logical campus office identifier used in error reporting.
        minio_prefix: Bucket key prefix isolating the office's read-write workspace objects.
        workspace_bucket: Shared MinIO bucket hosting per-office workspace prefixes.
        gold_bucket: Read-only Gold lakehouse bucket exposed to all offices.

    Returns:
        S3 IAM JSON policy document dictionary scoped to ``minio_prefix`` and ``gold_bucket``.

    Raises:
        ValueError: If ``minio_prefix`` is empty or contains path-traversal characters.
    """
    # Normalize prefix and reject empty or traversal-bearing paths before constructing IAM ARNs.
    clean_prefix = minio_prefix.strip().lstrip("/")
    if not clean_prefix or ".." in clean_prefix or "\\" in clean_prefix:
        raise ValueError(f"Invalid office minio_prefix for {office_id!r}: {minio_prefix!r}")
    # Enforce a trailing slash so `prefix*` IAM wildcards cannot match sibling office names.
    if not clean_prefix.endswith("/"):
        clean_prefix = f"{clean_prefix}/"
    # Build least-privilege IAM policy granting RW inside the office prefix and RO on Gold.
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                # Permit listing only keys under this office's prefix in the shared workspace bucket.
                "Effect": "Allow",
                "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                "Resource": [f"arn:aws:s3:::{workspace_bucket}"],
                "Condition": {"StringLike": {"s3:prefix": [f"{clean_prefix}*"]}},
            },
            {
                # Grant object read/write/multipart operations strictly within the office prefix.
                "Effect": "Allow",
                "Action": [
                    "s3:GetObject",
                    "s3:PutObject",
                    # Allow object deletion and multipart upload lifecycle management inside prefix.
                    "s3:DeleteObject",
                    "s3:AbortMultipartUpload",
                    "s3:ListMultipartUploadParts",
                ],
                "Resource": [f"arn:aws:s3:::{workspace_bucket}/{clean_prefix}*"],
            },
            {
                # Permit bucket listing on the shared Gold lakehouse bucket for analytics reads.
                "Effect": "Allow",
                "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                "Resource": [f"arn:aws:s3:::{gold_bucket}"],
            },
            {
                # Restrict Gold lakehouse access to read-only GetObject across all curated datasets.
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
    """Idempotently register prefix-scoped MinIO policies & service accounts per office.

    Args:
        offices: List of office metadata dictionaries containing ``office_id`` and optional ``minio_prefix``.
        endpoint: Optional MinIO server URL override (defaults to ``MINIO_ENDPOINT``).
        root_user: Optional MinIO root access key override.
        root_password: Optional MinIO root secret key override.
        env_map: Optional environment mapping overriding ``os.environ``.

    Returns:
        Mapping of ``office_id`` to provisioning outcome (``"created"``, ``"updated"``, or ``"policy_only"``).
    """
    # Import MinIO admin SDK lazily so policy builders remain usable without live client deps.
    from minio.credentials.providers import StaticProvider
    from minio.error import MinioAdminException, S3Error
    from minio.minioadmin import MinioAdmin

    # Resolve target MinIO endpoint, TLS transport flag, and normalized host:port string.
    src_env = dict(os.environ) if env_map is None else env_map
    raw_ep = (endpoint or resolve_internal_service_url("minio", env=dict(src_env))).strip()
    secure = raw_ep.startswith("https://")
    host = raw_ep.replace("https://", "").replace("http://", "").rstrip("/")
    # Instantiate authenticated MinioAdmin client using root credentials.
    admin = MinioAdmin(
        endpoint=host,
        credentials=StaticProvider(
            # Prefer explicit credential overrides over environment-provided root keys.
            access_key=root_user or src_env.get("MINIO_ROOT_USER", "minioadmin"),
            secret_key=root_password or src_env.get("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        ),
        secure=secure,
    )
    # Resolve configured workspace and Gold bucket names before iterating over offices.
    workspace_bucket = src_env.get("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features")
    gold_bucket = src_env.get("MINIO_BUCKET_GOLD", "lakehouse-gold")
    results: dict[str, str] = {}
    for off in offices:
        # Derive canonical office identifier and fallback prefix, skipping blank entries.
        office_id = str(off.get("office_id") or "").strip()
        minio_prefix = str(off.get("minio_prefix") or f"offices/{office_id}/").strip()
        if not office_id:
            continue
        # Construct and upsert the office's prefix-scoped IAM policy document.
        policy_name = f"office-{office_id}"
        policy_doc = build_office_iam_policy(
            office_id,
            minio_prefix,
            # Pass resolved bucket names into the office IAM policy generator.
            workspace_bucket=workspace_bucket,
            gold_bucket=gold_bucket,
        )
        admin.policy_add(policy_name, policy=policy_doc)
        # Look up per-office service account keys from environment variables when provisioned.
        env_slug = office_id.upper().replace("-", "_")
        ak = src_env.get(f"MINIO_OFFICE_{env_slug}_ACCESS_KEY", "").strip()
        sk = src_env.get(f"MINIO_OFFICE_{env_slug}_SECRET_KEY", "").strip()
        if ak and sk:
            try:
                # Create a new scoped service account when the office access key is not yet registered.
                admin.add_service_account(access_key=ak, secret_key=sk, name=f"eduoss-{policy_name}", policy=policy_doc)
                results[office_id] = "created"
            except (MinioAdminException, S3Error, ValueError, RuntimeError, OSError):
                # Re-apply the latest prefix policy idempotently when the service account already exists.
                admin.update_service_account(access_key=ak, secret_key=sk, name=f"eduoss-{policy_name}", policy=policy_doc)
                results[office_id] = "updated"
        else:
            # Record policy-only status when static office service account keys are not configured.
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
    """Idempotently register policies and scoped service accounts on live MinIO via ``MinioAdmin``.

    Args:
        policies: Policy dictionary returned by ``build_iam_policies``.
        endpoint: Optional MinIO HTTP/HTTPS URL override.
        root_user: Optional MinIO root access key override.
        root_password: Optional MinIO root secret key override.
        env_map: Optional environment mapping for unit tests (defaults to ``os.environ``).

    Returns:
        Mapping from policy name to provisioning status (``created``, ``updated``,
        or ``policy_only``).
    """
    # Import `minio` admin SDK lazily so policy JSON generation works without network/SDK deps.
    from minio.credentials.providers import StaticProvider
    from minio.error import MinioAdminException, S3Error
    from minio.minioadmin import MinioAdmin

    # Parse endpoint scheme and initialize authenticated `MinioAdmin` client.
    src_env = dict(os.environ) if env_map is None else env_map
    raw_ep = (endpoint or resolve_internal_service_url("minio", env=dict(src_env))).strip()
    secure = raw_ep.startswith("https://")
    host = raw_ep.replace("https://", "").replace("http://", "").rstrip("/")
    # Authenticate with root credentials solely during IAM policy/service-account setup.
    admin = MinioAdmin(
        endpoint=host,
        credentials=StaticProvider(
            # Supply MinIO root credentials solely for policy/account registration.
            access_key=root_user or src_env.get("MINIO_ROOT_USER", "minioadmin"),
            secret_key=root_password or src_env.get("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        ),
        secure=secure,
    )
    # Iterate over all default scoped workload accounts to bind policies and keys.
    results: dict[str, str] = {}
    for policy_name, ak_var, sk_var in DEFAULT_SCOPED_ACCOUNTS:
        # Register or overwrite the named IAM policy document first.
        policy_doc = policies[policy_name]
        admin.policy_add(policy_name, policy=policy_doc)
        # Read workload-specific access/secret key pair from environment.
        ak = src_env.get(ak_var, "").strip()
        sk = src_env.get(sk_var, "").strip()
        # Create service account with scoped policy, falling back to update if it already exists.
        if ak and sk:
            # Try creating a new service account; update policy/secret if it already exists.
            try:
                # Register scoped service account bound to `policy_doc`.
                admin.add_service_account(access_key=ak, secret_key=sk, name=f"eduoss-{policy_name}", policy=policy_doc)
                # Record newly provisioned status.
                results[policy_name] = "created"
            except (MinioAdminException, S3Error, ValueError, RuntimeError, OSError):
                # Overwrite existing service account secret and attached policy document.
                admin.update_service_account(access_key=ak, secret_key=sk, name=f"eduoss-{policy_name}", policy=policy_doc)
                results[policy_name] = "updated"
        else:
            results[policy_name] = "policy_only"
    # Return per-role provisioning status summary.
    return results


def main(argv: list[str] | None = None) -> int:
    """Export MinIO IAM policy JSON files and optionally apply them to a live MinIO server.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.

    Returns:
        Process exit code ``0``.
    """
    # Parse `--out-dir` and `--apply` CLI flags.
    parser = argparse.ArgumentParser(description="Write MinIO IAM policies and optionally apply live service accounts.")
    parser.add_argument("--out-dir", default="deploy/minio-iam", help="Directory for policy JSON files")
    parser.add_argument("--apply", action="store_true", help="Provision policies & service accounts on live MinIO")
    args = parser.parse_args(argv)

    # Resolve target policy directory and construct least-privilege bucket policies.
    out_dir = Path(args.out_dir)
    policies = build_iam_policies(
        bronze_bucket=os.getenv("MINIO_BUCKET_BRONZE", "lakehouse-bronze"),
        gold_bucket=os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold"),
        # Bind backup bucket name before ML feature/model buckets.
        backup_bucket=os.getenv("MINIO_BUCKET_BACKUP", "lakehouse-backups"),
        # Bind ML feature and model artifact bucket names from environment.
        ml_features_bucket=os.getenv("MINIO_BUCKET_ML_FEATURES", "lakehouse-ml-features"),
        ml_models_bucket=os.getenv("MINIO_BUCKET_ML_MODELS", "lakehouse-ml-models"),
        statutory_bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings"),
    )
    # Write JSON policy files unless running `--apply` inside a read-only container fs.
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        # Emit one formatted `.json` policy file per IAM role.
        for name, doc in policies.items():
            # Write pretty-printed S3 IAM policy document to `<out_dir>/<name>.json`.
            (out_dir / f"{name}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {len(policies)} MinIO IAM policy files to {out_dir}/")
    except OSError:
        # Ignore read-only filesystem errors when only live `--apply` was requested.
        if not args.apply:
            raise
        print(f"Skipping policy file export to read-only path {out_dir}/ during --apply")
    # Apply scoped service accounts live when `--apply` is passed, else print `mc` CLI commands.
    if args.apply:
        applied = provision_minio_service_accounts(policies)
        print(f"Applied live MinIO IAM service accounts: {applied}")
    else:
        # Print copy-pasteable `mc admin` commands for manual MinIO bootstrap.
        for name in policies:
            print(f"  mc admin policy create eduoss {name} {out_dir / f'{name}.json'}")
            print(f"  mc admin user svcacct add --policy {out_dir / f'{name}.json'} eduoss <MINIO_ROOT_USER>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
