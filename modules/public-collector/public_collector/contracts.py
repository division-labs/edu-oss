"""Pydantic v2 contracts and privacy guardrails for the isolated L1_Public collector."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

CollectorMode = Literal["cached", "live", "off"]

# Strictly public geography, institution, credential, and taxonomy query parameters.
# Rejects any student-level identifier, name, email, SSN, DOB, or free-text field.
ALLOWED_QUERY_KEY_NAMES: frozenset[str] = frozenset(
    {
        "get",
        "for",
        "in",
        "year",
        "state",
        "county",
        "zcta",
        "fips",
        "unitid",
        "opeid",
        "cip",
        "cip_code",
        "soc",
        "soc_code",
        "seriesid",
        "startyear",
        "endyear",
        "fields",
        "per_page",
        "page",
        "school.state",
        "school.ownership",
        "school.degrees_awarded.predominant",
        "school_level",
        "where",
        "outfields",
        "returngeometry",
        "f",
        "id",
        "api_key",
        "key",
    }
)

_BLS_SERIES_RE = re.compile(r"^(CUUR[A-Z0-9]+|CI[US][A-Z0-9]+|OEU[SMN]\d{20,25})$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_API_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")

# Strictly allowlisted input columns for de-identified batch geocoding (fail-closed on any other key).
ALLOWED_GEOCODER_INPUT_KEYS: frozenset[str] = frozenset(
    {"address_hash", "street", "city", "state", "state_code", "postal_code", "zip"}
)


def validate_geocoder_input_row(row: dict[str, Any]) -> dict[str, str]:
    """Validate and sanitize one batch geocoder input row fail-closed.

    Args:
        row: Input mapping representing one de-identified address record.

    Returns:
        Normalized mapping containing only allowlisted lowercase string keys.
    """
    # Reject any column outside the strict de-identified geocoder allowlist.
    unknown = sorted({str(k).strip().lower() for k in row} - ALLOWED_GEOCODER_INPUT_KEYS)
    if unknown:
        raise ValueError(
            f"Blocked non-allowlisted geocoder input columns: {unknown}. "
            # List exact permitted columns in error guidance.
            f"Only {sorted(ALLOWED_GEOCODER_INPUT_KEYS)} are permitted."
        )
    cleaned: dict[str, str] = {}
    for raw_k, raw_v in row.items():
        # Normalize key/value strings and block SSN or email patterns.
        k = str(raw_k).strip().lower()
        v = str(raw_v or "").strip()
        for pat in _FORBIDDEN_VALUE_PATTERNS:
            # Fail closed if any input value resembles an SSN or email address.
            if pat.search(v):
                raise ValueError(f"Blocked PII-shaped value in geocoder input column {k!r}.")
        # Require non-empty address_hash values to be valid 64-char SHA-256 hex digests.
        if k == "address_hash" and v and not _SHA256_HEX_RE.match(v):
            raise ValueError(
                f"Invalid address_hash {v!r}: must be a 64-character lowercase SHA-256 hex digest."
            )
        # Store sanitized string entry under lowercase key.
        cleaned[k] = v
    return cleaned


def validate_bls_post_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a BLS v2 POST payload against allowlisted fields and series IDs.

    Args:
        payload: Outbound BLS API v2 POST JSON dictionary.

    Returns:
        The validated ``payload`` dictionary when all checks pass.
    """
    # Reject unexpected top-level payload fields outside the BLS v2 contract.
    allowed_keys = {"seriesid", "startyear", "endyear", "registrationkey"}
    unknown = set(payload) - allowed_keys
    if unknown:
        raise ValueError(f"Blocked non-allowlisted BLS POST fields: {sorted(unknown)}")
    # Require a non-empty list of recognized public BLS series identifiers.
    series_ids = payload.get("seriesid")
    if not isinstance(series_ids, list) or not series_ids:
        raise ValueError("BLS POST payload must include a non-empty list of public seriesid codes.")
    # Validate every series identifier against the public BLS regex allowlist.
    for sid in series_ids:
        s_str = str(sid).strip()
        # Fail closed on unrecognized or non-public BLS series codes.
        if not _BLS_SERIES_RE.match(s_str):
            raise ValueError(f"Blocked non-public BLS seriesid: {s_str!r}")
    return payload

_FORBIDDEN_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)


def normalize_collector_mode(raw: str | None) -> CollectorMode:
    """Normalize ``EDUOSS_ENABLE_PUBLIC_APIS`` into ``cached``, ``live``, or ``off``.

    Args:
        raw: Optional explicit mode string overriding the environment variable.

    Returns:
        Canonical ``CollectorMode`` literal (``"cached"``, ``"live"``, or ``"off"``).
    """
    # Read from env when raw is None and map off/live aliases, defaulting to cached.
    val = (raw if raw is not None else os.getenv("EDUOSS_ENABLE_PUBLIC_APIS", "cached")).strip().lower()
    if val in {"off", "false", "0", "no", "disabled"}:
        return "off"
    # Treat truthy/live toggles as live mode and everything else as cached.
    if val in {"true", "1", "yes", "live"}:
        return "live"
    return "cached"


def validate_public_query_params(params: dict[str, str]) -> dict[str, str]:
    """Validate outbound public API query parameters against allowlists and PII patterns.

    Args:
        params: Query parameter mapping intended for an outbound public GET request.

    Returns:
        Sanitized parameter dictionary containing only allowlisted public keys.
    """
    # Check each parameter key against the public allowlist and scan values for PII.
    cleaned: dict[str, str] = {}
    for raw_key, raw_val in params.items():
        key = str(raw_key).strip()
        val = str(raw_val).strip()
        # Block any non-allowlisted query key before inspecting parameter values.
        if key.lower() not in ALLOWED_QUERY_KEY_NAMES:
            raise ValueError(
                f"Blocked outbound public API parameter {key!r}: only public geography, "
                "institution, and CIP/SOC taxonomy parameters are allowed."
            )
        # Reject any value matching SSN or email patterns before returning cleaned dict.
        for pat in _FORBIDDEN_VALUE_PATTERNS:
            if pat.search(val):
                raise ValueError(f"Blocked PII-shaped value in outbound public API parameter {key!r}.")
        # Record validated key-value pair.
        cleaned[key] = val
    return cleaned


class PublicSourceSpec(BaseModel):
    """Metadata describing one declarative L1_Public enrichment source."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    title: str
    provider: str
    endpoint_url: str
    vintage: str
    tables: tuple[str, ...]
    data_tier: Literal["L1_Public"] = "L1_Public"


class PublicArtifactEntry(BaseModel):
    """Immutable SHA-256 catalog entry for one published Parquet table."""

    model_config = ConfigDict(frozen=True)

    table_name: str
    file_name: str
    source_id: str
    vintage: str
    mode_used: Literal["cached", "live"]
    row_count: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_size: int = Field(ge=0)
    columns: tuple[str, ...]
    data_tier: Literal["L1_Public"] = "L1_Public"


class PublicDatasetManifest(BaseModel):
    """Top-level manifest.json written alongside immutable L1_Public Parquet files."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = "1.0.0"
    data_tier: Literal["L1_Public"] = "L1_Public"
    collector_mode: CollectorMode
    collector_status: Literal["ready", "degraded_cached_fallback", "collector_off"]
    generated_at_utc: str
    campus_lat: float
    campus_lon: float
    artifacts: tuple[PublicArtifactEntry, ...] = ()
    warnings: tuple[str, ...] = ()


class PublicCollectorConfig(BaseModel):
    """Runtime configuration for running the isolated public collector."""

    model_config = ConfigDict(frozen=True)

    mode: CollectorMode = "cached"
    output_dir: Path = Path("data/public_benchmarks")
    campus_lat: float = 39.9612
    campus_lon: float = -82.9988
    state_fips: tuple[str, ...] = ("39",)
    home_unitid: str = ""
    peer_unitids: tuple[str, ...] = ()
    acs_year: int = 2023
    ccd_year: int = 2022
    max_ccd_pages: int = Field(default=10, ge=1, le=50)
    ruca_csv_path: Path | None = None
    svi_csv_path: Path | None = None
    ceeb_nces_csv_path: Path | None = None
    wiche_csv_path: Path | None = None
    geocode_input_csv_path: Path | None = None
    census_api_key: str = ""
    scorecard_api_key: str = ""
    bls_api_key: str = ""
    timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    max_retries: int = Field(default=3, ge=1, le=6)
    upload_to_minio: bool = False
    minio_bucket: str = "lakehouse-public-benchmarks"

    @field_validator("acs_year")
    @classmethod
    def _validate_acs_year(cls, value: int) -> int:
        """Ensure ``acs_year`` falls within the supported ACS 5-year vintage range."""
        if value < 2018 or value > 2035:
            raise ValueError(f"Unsupported ACS 5-year vintage: {value}")
        return value

    @field_validator("census_api_key", "scorecard_api_key", "bls_api_key")
    @classmethod
    def _validate_api_keys(cls, value: str) -> str:
        """Strip and validate optional public API key token characters.

        Args:
            value: Raw API key string configured via env or constructor.

        Returns:
            Stripped API key string if empty or matching ``_API_KEY_RE``.
        """
        cleaned = value.strip()
        if cleaned and not _API_KEY_RE.match(cleaned):
            raise ValueError("Invalid public API key format: must be 8-128 characters [A-Za-z0-9_-].")
        return cleaned
