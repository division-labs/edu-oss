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

from ingestion.connectors.router import (
    ConnectorConfig,
    make_duckdb_destination,
    resolve_dlt_schema_contract,
)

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
    """Resolve the ``dlt`` destination adapter (Server 1 Postgres ODS or Server 2 DuckDB).

    Args:
        config: Active ``ConnectorConfig`` specifying ``ingestion_target`` and
            ``duckdb_path``.

    Returns:
        Configured ``dlt.destinations.postgres`` or ``dlt.destinations.duckdb``
        destination object.
    """
    if config.ingestion_target == "postgres_ods":
        # Add `scripts/` to `sys.path` so shared `runtime_secrets` is importable.
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from runtime_secrets import get_pg_connect_kwargs, get_secret

        # Inherit SIS Postgres kwargs and allow dedicated `ODS_POSTGRES_*` overrides.
        kw = get_pg_connect_kwargs()
        host = os.getenv("ODS_POSTGRES_HOST", "").strip() or str(kw["host"])
        port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or str(kw["port"]))
        db = os.getenv("ODS_POSTGRES_DB", "").strip() or str(kw["dbname"])
        # URL-encode user/password so special characters (!, @, /) never break URI parsing.
        user = quote_plus(os.getenv("ODS_POSTGRES_USER", "").strip() or str(kw["user"]))
        pw = quote_plus(get_secret("ODS_POSTGRES_PASSWORD", "") or str(kw["password"]))
        # Preserve configured TLS `sslmode` when constructing the dlt Postgres URI.
        sslmode = str(kw.get("sslmode", "prefer"))
        return dlt.destinations.postgres(f"postgresql://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}")

    # Default target lands in Server 2 DuckDB (`raw_external.*`).
    return make_duckdb_destination(config.duckdb_path)


def _normalize_row(row: Mapping[str, object], aliases: Mapping[str, str]) -> dict[str, object]:
    """Convert raw CSV header names into snake_case and apply vendor alias mapping.

    Args:
        row: Single parsed CSV row dictionary from ``dlt.sources.filesystem | read_csv()``.
        aliases: Mapping of normalized CSV header slugs to canonical Bronze column names.

    Returns:
        Normalized row dictionary with canonical Bronze keys.
    """
    out: dict[str, object] = {}
    for raw_key, val in row.items():
        # Collapse punctuation/spaces (e.g. "2-Year / 4-Year") to lowercase underscores.
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(raw_key).strip()).strip("_").lower()
        target_key = aliases.get(slug, slug)
        out[target_key] = val
    return out


def _normalize_nsc_row(row: Mapping[str, object]) -> dict[str, object]:
    """Normalize an NSC StudentTracker 3.0 CSV row and backfill merge-key nulls.

    Args:
        row: Raw NSC CSV record emitted by ``read_csv()``.

    Returns:
        Normalized dictionary guaranteed to contain non-null ``enrollment_begin``
        and ``college_code_branch`` values for ``dlt`` composite primary-key merges.
    """
    rec = _normalize_row(row, _NSC_HEADER_ALIASES)
    # INVARIANT: `dlt` merge primary_key columns cannot be NULL in DuckDB/Postgres;
    # "not found" NSC rows leave enrollment_begin/college_code_branch blank, so
    # substitute deterministic sentinel strings to preserve composite PK uniqueness.
    if rec.get("enrollment_begin") is None:
        rec["enrollment_begin"] = ""
    # Backfill missing OPEID branch code with `000000-00` so composite PK merge succeeds.
    if rec.get("college_code_branch") is None:
        rec["college_code_branch"] = "000000-00"
    return rec


def _normalize_powerfaids_row(row: Mapping[str, object]) -> dict[str, object]:
    """Normalize a PowerFAIDS / COD CSV row using ``_POWERFAIDS_HEADER_ALIASES``.

    Args:
        row: Raw PowerFAIDS/COD CSV record emitted by ``read_csv()``.

    Returns:
        Normalized row dictionary keyed by canonical Bronze award column names.
    """
    return _normalize_row(row, _POWERFAIDS_HEADER_ALIASES)


def _normalize_bucket_url(raw: str) -> str:
    """Convert bare local filesystem paths into ``file://`` URIs for ``dlt.filesystem``.

    Args:
        raw: Either a scheme-qualified URL (``s3://``, ``sftp://``, ``file://``)
            or a local directory path.

    Returns:
        Scheme-qualified URI string accepted by ``fsspec`` / ``dlt.sources.filesystem``.
    """
    if "://" in raw:
        return raw
    # `dlt.sources.filesystem` passes bucket_url to fsspec, which expects `file://` URIs
    # for local drop directories.
    return Path(raw).expanduser().resolve().as_uri()


def _resolve_fs_credentials(bucket_url: str, prefix: str = "NSC") -> Any:
    """Build fsspec/dlt credentials for S3/MinIO or SFTP ``bucket_url`` schemes.

    Args:
        bucket_url: Normalized source URI (``s3://...``, ``sftp://...``, or ``file://...``).
        prefix: Env-var prefix (``"NSC"`` or ``"POWERFAIDS"``) checked before
            falling back to shared ``CAMPUS_SFTP_*`` credentials.

    Returns:
        S3 dict, ``dlt`` ``SFTPCredentials`` spec, or ``None`` for local ``file://`` URIs.
    """
    # Ensure `scripts/` is importable so `runtime_secrets` resolves S3/SFTP credentials.
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    # Resolve S3/MinIO or SFTP authentication credentials for remote fsspec schemes.
    if bucket_url.startswith("s3://"):
        from runtime_secrets import get_minio_credentials

        # Fetch least-privilege MinIO `bronze-writer` access/secret keys.
        ak, sk = get_minio_credentials("bronze-writer")
        # Return fsspec/s3fs credential kwargs pointing at local/on-prem MinIO.
        return {
            "aws_access_key_id": ak,
            "aws_secret_access_key": sk,
            # Default MinIO endpoint to loopback port 9000 when env override is absent.
            "endpoint_url": os.getenv("MINIO_ENDPOINT", "http://127.0.0.1:9000"),
        }
    if bucket_url.startswith("sftp://"):
        from runtime_secrets import get_secret

        # Upper-case feed prefix (`NSC` or `POWERFAIDS`) for env var lookup.
        pfx = prefix.strip().upper()
        # Allow feed-specific SFTP overrides (NSC_SFTP_*) before shared CAMPUS_SFTP_*.
        username = (
            os.getenv(f"{pfx}_SFTP_USERNAME", "").strip()
            # Fall back to shared campus SFTP username if feed-specific user is unset.
            or os.getenv("CAMPUS_SFTP_USERNAME", "").strip()
            or None
        )
        # Resolve SFTP password from `_FILE` Docker secrets or environment variables.
        password = get_secret(f"{pfx}_SFTP_PASSWORD", "") or get_secret("CAMPUS_SFTP_PASSWORD", "") or None
        # Resolve optional SSH private key path before falling back to password auth.
        key_file = (
            os.getenv(f"{pfx}_SFTP_KEY_FILE", "").strip()
            # Fall back to campus-wide SFTP key file if feed-specific key is unset.
            or os.getenv("CAMPUS_SFTP_KEY_FILE", "").strip()
            or None
        )
        # Allow non-standard SFTP port overrides; default to SSH port 22 below.
        port_raw = (
            os.getenv(f"{pfx}_SFTP_PORT", "").strip()
            or os.getenv("CAMPUS_SFTP_PORT", "").strip()
        )
        # SFTPCredentials is dlt's typed fsspec/paramiko auth config object.
        return SFTPCredentials(
            # Pass resolved SSH port (default 22) and username.
            sftp_port=int(port_raw) if port_raw else 22,
            sftp_username=username,
            # Pass password or private key path (`None` if using the other auth mode).
            sftp_password=password,
            sftp_key_filename=key_file,
        )
    # Local `file://` URIs require no external credentials.
    return None


def run_nsc_filesystem_connector(
    config: ConnectorConfig,
    bucket_url: str | None = None,
    file_glob: str | None = None,
) -> dict[str, object]:
    """Ingest NSC StudentTracker 3.0 CSV files into ``raw_external.nsc_student_tracker``.

    Uses ``dlt.sources.filesystem`` piped (``|``) into ``read_csv()`` so files
    can reside seamlessly on local disk, MinIO/S3, or campus SFTP, then merges
    rows by composite clearinghouse primary key under ``schema_contract``.

    Args:
        config: Active ``ConnectorConfig`` specifying target and DuckDB path.
        bucket_url: Optional URI/directory override (defaults to ``NSC_BUCKET_URL``).
        file_glob: Optional glob pattern override (defaults to ``NSC_FILE_GLOB`` or ``"*.csv"``).

    Returns:
        Dictionary summarizing loaded table name, dataset, and load-package count.

    Raises:
        RuntimeError: If ``NSC_BUCKET_URL`` is unset when ``bucket_url`` is omitted.
    """
    # Resolve NSC bucket URL and normalize bare filesystem paths to `file://` URIs.
    raw_bucket = (bucket_url or os.getenv("NSC_BUCKET_URL", "")).strip()
    if not raw_bucket:
        raise RuntimeError("Missing NSC_BUCKET_URL for NSC StudentTracker 3.0 filesystem connector.")
    # Convert local paths to `file://` URIs and default glob to `*.csv`.
    resolved_bucket = _normalize_bucket_url(raw_bucket)
    resolved_glob = (file_glob or os.getenv("NSC_FILE_GLOB", "*.csv")).strip() or "*.csv"

    # Resolve S3/MinIO or SFTP credentials if `bucket_url` uses a remote scheme.
    creds = _resolve_fs_credentials(resolved_bucket, prefix="NSC")
    fs_kwargs: dict[str, Any] = {"bucket_url": resolved_bucket, "file_glob": resolved_glob}
    if creds is not None:
        fs_kwargs["credentials"] = creds
    # Pipe dlt's `filesystem()` file-item resource directly into `read_csv()` transformer
    # and rename the resulting resource to the canonical Bronze table name.
    fs_res = filesystem(**fs_kwargs)
    # Apply `read_csv()` transformer and set target Bronze table name.
    resource = (fs_res | read_csv()).with_name("nsc_student_tracker")
    # Pin string types for date/degree/CIP fields so empty columns or leading-zero
    # CIP/branch codes (`003037-00`) are never inferred as numbers by Arrow/dlt.
    resource.apply_hints(
        # Upsert clearinghouse return records by composite enrollment spell key.
        write_disposition="merge",
        # Composite key uniquely identifies a student's enrollment spell at one college branch.
        primary_key=("your_unique_identifier", "college_code_branch", "enrollment_begin"),
        # Map date/degree/CIP columns explicitly as `text` to preserve leading zeros.
        columns={
            # Force ISO date strings to remain `text` even when columns are all-NULL.
            "enrollment_begin": {"data_type": "text"},
            "enrollment_end": {"data_type": "text"},
            "graduation_date": {"data_type": "text"},
            # Preserve free-text degree titles and leading-zero CIP codes as `text`.
            "degree_title": {"data_type": "text"},
            "major_cip_1": {"data_type": "text"},
        },
    )
    # `add_map` registers a per-row transformation applied lazily during dlt extract.
    resource.add_map(_normalize_nsc_row)

    # Create a dlt pipeline writing into `raw_external` on DuckDB or Postgres ODS.
    pipeline = dlt.pipeline(
        pipeline_name=f"campus_nsc_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_external",
    )
    # Apply `schema_contract` so unexpected vendor columns freeze/evolve per policy.
    load_info = pipeline.run(
        resource,
        schema_contract=resolve_dlt_schema_contract(),
    )
    # Return dataset summary and count of committed dlt load packages.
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
    """Ingest PowerFAIDS / COD award CSV files into ``raw_external.powerfaids_cod_awards``.

    Args:
        config: Active ``ConnectorConfig`` specifying target and DuckDB path.
        bucket_url: Optional URI/directory override (defaults to ``POWERFAIDS_BUCKET_URL``).
        file_glob: Optional glob pattern override (defaults to ``POWERFAIDS_FILE_GLOB`` or ``"*.csv"``).

    Returns:
        Dictionary summarizing loaded table name, dataset, and load-package count.

    Raises:
        RuntimeError: If ``POWERFAIDS_BUCKET_URL`` is unset when ``bucket_url`` is omitted.
    """
    # Resolve PowerFAIDS drop-zone URI and CSV file glob pattern.
    raw_bucket = (bucket_url or os.getenv("POWERFAIDS_BUCKET_URL", "")).strip()
    if not raw_bucket:
        raise RuntimeError("Missing POWERFAIDS_BUCKET_URL for PowerFAIDS / COD filesystem connector.")
    # Convert local paths to `file://` URIs and default glob to `*.csv`.
    resolved_bucket = _normalize_bucket_url(raw_bucket)
    resolved_glob = (file_glob or os.getenv("POWERFAIDS_FILE_GLOB", "*.csv")).strip() or "*.csv"

    # Resolve optional S3/MinIO or SFTP authentication specs for the remote bucket.
    creds = _resolve_fs_credentials(resolved_bucket, prefix="POWERFAIDS")
    fs_kwargs: dict[str, Any] = {"bucket_url": resolved_bucket, "file_glob": resolved_glob}
    # Inject remote S3/SFTP credentials only when non-local URI scheme is used.
    if creds is not None:
        fs_kwargs["credentials"] = creds
    # Stream matching CSV files lazily into `powerfaids_cod_awards` and merge on
    # the student/aid-year/fund composite key so award revisions upsert cleanly.
    fs_res = filesystem(**fs_kwargs)
    # Rename transformed CSV stream to `powerfaids_cod_awards`.
    resource = (fs_res | read_csv()).with_name("powerfaids_cod_awards")
    # Pin composite primary key for dlt merge disposition across aid-year revisions.
    resource.apply_hints(
        # Upsert aid-year award revisions by `(person_id, aid_year, fund_code)`.
        write_disposition="merge",
        primary_key=("person_id", "aid_year", "fund_code"),
    )
    resource.add_map(_normalize_powerfaids_row)

    # Materialize into `raw_external.powerfaids_cod_awards` under active schema contract.
    pipeline = dlt.pipeline(
        pipeline_name=f"campus_powerfaids_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_external",
    )
    # Apply `schema_contract` before loading so unexpected vendor columns fail or evolve safely.
    load_info = pipeline.run(
        resource,
        schema_contract=resolve_dlt_schema_contract(),
    )
    # Return dataset summary and count of committed dlt load packages.
    return {
        "tables": ["powerfaids_cod_awards"],
        "dataset": "raw_external",
        "load_packages": len(load_info.loads_ids),
    }
