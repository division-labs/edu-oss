"""Declarative dlt filesystem connectors for NSC StudentTracker 3.0 & PowerFAIDS/COD (Issue #10 / M0.2.3-03).

Uses `dlt.sources.filesystem.filesystem(...) | read_csv()` to ingest flat-file student
clearinghouse returns and financial-aid award extracts from local drop zones, MinIO/S3
(`s3://...`), or SFTP (`sftp://...`) into `raw_external.*`.

References:
  - National Student Clearinghouse (NSC) StudentTracker 3.0 standard layout
  - U.S. Dept. of Education Common Origination & Disbursement (COD) / PowerFAIDS exports
  - dlt filesystem verified source (dlthub.com/docs/dlt-ecosystem/verified-sources/filesystem)
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import dlt
from dlt.common.configuration.specs.sftp_credentials import SFTPCredentials
from dlt.sources.filesystem import filesystem, read_csv

from ingestion.connectors.router import ConnectorConfig, resolve_dlt_schema_contract

REPO_ROOT = Path(__file__).resolve().parents[3]

# Map human-readable NSC StudentTracker 3.0 CSV column headers to canonical Bronze names
_NSC_HEADER_ALIASES: dict[str, str] = {
    "your_unique_identifier": "your_unique_identifier",
    "requester_return_field": "your_unique_identifier",
    "person_id": "person_id",
    "record_found_y_n": "record_found",
    "record_found": "record_found",
    "college_code_branch": "college_code_branch",
    "college_name": "college_name",
    "college_state": "college_state",
    "2_year_4_year": "two_year_four_year",
    "two_year_four_year": "two_year_four_year",
    "public_private": "public_private",
    "enrollment_begin": "enrollment_begin",
    "enrollment_end": "enrollment_end",
    "enrollment_status": "enrollment_status",
    "graduated": "graduated",
    "graduation_date": "graduation_date",
    "degree_title": "degree_title",
    "major_cip_1": "major_cip_1",
}

_POWERFAIDS_HEADER_ALIASES: dict[str, str] = {
    "person_id": "person_id",
    "student_id": "person_id",
    "university_id": "university_id",
    "aid_year": "aid_year",
    "award_year": "aid_year",
    "fund_code": "fund_code",
    "fund_source": "fund_source_code",
    "fund_type": "fund_type_code",
    "offered_amount": "offered_amount",
    "accepted_amount": "accepted_amount",
    "disbursed_amount": "disbursed_amount",
    "cancelled_amount": "cancelled_amount",
    "award_status": "aid_status_code",
    "aid_status_code": "aid_status_code",
    "offer_date": "offer_date",
    "disbursement_date": "disbursement_date",
}


def _resolve_destination(config: ConnectorConfig) -> Any:
    if config.ingestion_target == "postgres_ods":
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from runtime_secrets import get_pg_connect_kwargs, get_secret

        kw = get_pg_connect_kwargs()
        host = os.getenv("ODS_POSTGRES_HOST", "").strip() or str(kw["host"])
        port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or str(kw["port"]))
        db = os.getenv("ODS_POSTGRES_DB", "").strip() or str(kw["dbname"])
        user = quote_plus(os.getenv("ODS_POSTGRES_USER", "").strip() or str(kw["user"]))
        pw = quote_plus(get_secret("ODS_POSTGRES_PASSWORD", "") or str(kw["password"]))
        sslmode = str(kw.get("sslmode", "prefer"))
        return dlt.destinations.postgres(f"postgresql://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}")

    config.duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    return dlt.destinations.duckdb(str(config.duckdb_path))


def _normalize_row(row: Mapping[str, object], aliases: Mapping[str, str]) -> dict[str, object]:
    out: dict[str, object] = {}
    for raw_key, val in row.items():
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(raw_key).strip()).strip("_").lower()
        target_key = aliases.get(slug, slug)
        out[target_key] = val
    return out


def _normalize_nsc_row(row: Mapping[str, object]) -> dict[str, object]:
    rec = _normalize_row(row, _NSC_HEADER_ALIASES)
    if rec.get("enrollment_begin") is None:
        rec["enrollment_begin"] = ""
    if rec.get("college_code_branch") is None:
        rec["college_code_branch"] = "000000-00"
    return rec


def _normalize_powerfaids_row(row: Mapping[str, object]) -> dict[str, object]:
    return _normalize_row(row, _POWERFAIDS_HEADER_ALIASES)


def _normalize_bucket_url(raw: str) -> str:
    if "://" in raw:
        return raw
    return Path(raw).expanduser().resolve().as_uri()


def _resolve_fs_credentials(bucket_url: str, prefix: str = "NSC") -> Any:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    if bucket_url.startswith("s3://"):
        from runtime_secrets import get_minio_credentials

        ak, sk = get_minio_credentials("bronze-writer")
        return {
            "aws_access_key_id": ak,
            "aws_secret_access_key": sk,
            "endpoint_url": os.getenv("MINIO_ENDPOINT", "http://127.0.0.1:9000"),
        }
    if bucket_url.startswith("sftp://"):
        from runtime_secrets import get_secret

        pfx = prefix.strip().upper()
        username = (
            os.getenv(f"{pfx}_SFTP_USERNAME", "").strip()
            or os.getenv("CAMPUS_SFTP_USERNAME", "").strip()
            or None
        )
        password = get_secret(f"{pfx}_SFTP_PASSWORD", "") or get_secret("CAMPUS_SFTP_PASSWORD", "") or None
        key_file = (
            os.getenv(f"{pfx}_SFTP_KEY_FILE", "").strip()
            or os.getenv("CAMPUS_SFTP_KEY_FILE", "").strip()
            or None
        )
        port_raw = (
            os.getenv(f"{pfx}_SFTP_PORT", "").strip()
            or os.getenv("CAMPUS_SFTP_PORT", "").strip()
        )
        return SFTPCredentials(
            sftp_port=int(port_raw) if port_raw else 22,
            sftp_username=username,
            sftp_password=password,
            sftp_key_filename=key_file,
        )
    return None


def run_nsc_filesystem_connector(
    config: ConnectorConfig,
    bucket_url: str | None = None,
    file_glob: str | None = None,
) -> dict[str, object]:
    """Ingest NSC StudentTracker 3.0 CSV files into `raw_external.nsc_student_tracker`."""
    raw_bucket = (bucket_url or os.getenv("NSC_BUCKET_URL", "")).strip()
    if not raw_bucket:
        raise RuntimeError("Missing NSC_BUCKET_URL for NSC StudentTracker 3.0 filesystem connector.")
    resolved_bucket = _normalize_bucket_url(raw_bucket)
    resolved_glob = (file_glob or os.getenv("NSC_FILE_GLOB", "*.csv")).strip() or "*.csv"

    creds = _resolve_fs_credentials(resolved_bucket, prefix="NSC")
    fs_kwargs: dict[str, Any] = {"bucket_url": resolved_bucket, "file_glob": resolved_glob}
    if creds is not None:
        fs_kwargs["credentials"] = creds
    fs_res = filesystem(**fs_kwargs)
    resource = (fs_res | read_csv()).with_name("nsc_student_tracker")
    resource.apply_hints(
        write_disposition="merge",
        primary_key=("your_unique_identifier", "college_code_branch", "enrollment_begin"),
        columns={
            "enrollment_begin": {"data_type": "text"},
            "enrollment_end": {"data_type": "text"},
            "graduation_date": {"data_type": "text"},
            "degree_title": {"data_type": "text"},
            "major_cip_1": {"data_type": "text"},
        },
    )
    resource.add_map(_normalize_nsc_row)

    pipeline = dlt.pipeline(
        pipeline_name=f"campus_nsc_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_external",
    )
    load_info = pipeline.run(
        resource,
        schema_contract=resolve_dlt_schema_contract(),
    )
    return {
        "tables": ["nsc_student_tracker"],
        "dataset": "raw_external",
        "load_packages": len(load_info.loads_ids),
    }


def run_powerfaids_filesystem_connector(
    config: ConnectorConfig,
    bucket_url: str | None = None,
    file_glob: str | None = None,
) -> dict[str, object]:
    """Ingest PowerFAIDS / COD award CSV files into `raw_external.powerfaids_cod_awards`."""
    raw_bucket = (bucket_url or os.getenv("POWERFAIDS_BUCKET_URL", "")).strip()
    if not raw_bucket:
        raise RuntimeError("Missing POWERFAIDS_BUCKET_URL for PowerFAIDS / COD filesystem connector.")
    resolved_bucket = _normalize_bucket_url(raw_bucket)
    resolved_glob = (file_glob or os.getenv("POWERFAIDS_FILE_GLOB", "*.csv")).strip() or "*.csv"

    creds = _resolve_fs_credentials(resolved_bucket, prefix="POWERFAIDS")
    fs_kwargs: dict[str, Any] = {"bucket_url": resolved_bucket, "file_glob": resolved_glob}
    if creds is not None:
        fs_kwargs["credentials"] = creds
    fs_res = filesystem(**fs_kwargs)
    resource = (fs_res | read_csv()).with_name("powerfaids_cod_awards")
    resource.apply_hints(
        write_disposition="merge",
        primary_key=("person_id", "aid_year", "fund_code"),
    )
    resource.add_map(_normalize_powerfaids_row)

    pipeline = dlt.pipeline(
        pipeline_name=f"campus_powerfaids_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_external",
    )
    load_info = pipeline.run(
        resource,
        schema_contract=resolve_dlt_schema_contract(),
    )
    return {
        "tables": ["powerfaids_cod_awards"],
        "dataset": "raw_external",
        "load_packages": len(load_info.loads_ids),
    }
