"""Official U.S. Census Bureau Batch Geocoder (up to 10,000 de-identified address_hash rows per POST)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any


from public_collector.contracts import validate_geocoder_input_row
from public_collector.http_client import STATE_FIPS_TO_POSTAL, haversine_miles

CENSUS_BATCH_GEOCODER_URL = "https://geocoding.geo.census.gov/geocoder/geographies/addressbatch"
MAX_CENSUS_BATCH_SIZE = 10_000

_US_STATE_CODES: frozenset[str] = frozenset(STATE_FIPS_TO_POSTAL.values()) | {"AS", "GU", "MP", "VI"}
_PO_BOX_RE = re.compile(r"^\s*(?:P\.?\s*O\.?\s*BOX|POB|POST\s+OFFICE\s+BOX|BOX\s+\d+|CAMPUS\s+BOX|PSC\s+\d+|APO|FPO|DPO)\b", re.IGNORECASE)
_PLACEHOLDER_STREETS: frozenset[str] = frozenset({"", "N/A", "NA", "NONE", "UNKNOWN", "TBD", "DO NOT MAIL", "CONFIDENTIAL", "HOMELESS"})
_CARE_OF_RE = re.compile(r"\b(?:C/O|CARE\s+OF)\s+[^,]+$", re.IGNORECASE)
_SECONDARY_UNIT_RE = re.compile(r"\b(?:APT|APARTMENT|STE|SUITE|UNIT|RM|ROOM|BLDG|BUILDING|FL|FLOOR|LOT|TRLR)\b.*$|#\s*[A-Z0-9-]+$", re.IGNORECASE)
_US_ZIP_RE = re.compile(r"^(\d{4,5})(?:-\d{4})?$")

BatchPostCsvFn = Callable[[str, str, dict[str, str], float], str]


def normalize_us_zip5(raw_postal: str) -> str:
    """Normalize 4- or 5-digit US ZIP (or ZIP+4) to 5 digits; return empty string for non-US postal codes."""
    cleaned = str(raw_postal or "").strip()
    m = _US_ZIP_RE.match(cleaned)
    if not m:
        return ""
    return m.group(1).zfill(5)


def normalize_street_for_geocoder(raw_street: str) -> str:
    """Strip control chars, commas, c/o suffixes, and secondary unit clutter for higher Census match rates."""
    cleaned = re.sub(r"[\r\n\t,]+", " ", str(raw_street or "")).strip()
    cleaned = _CARE_OF_RE.sub("", cleaned).strip()
    cleaned = _SECONDARY_UNIT_RE.sub("", cleaned).strip()
    return " ".join(cleaned.split())


def classify_address_pre_geocode(
    street: str,
    city: str,
    state: str,
    postal_code: str,
) -> tuple[str | None, str, str, str]:
    """Pre-screen malformed, PO Box, or international addresses locally before any HTTP call.

    Returns ``(skip_status, geocode_precision, clean_street, zip5)`` where ``skip_status`` is ``None``
    when the row is eligible for Census batch geocoding.
    """
    st = str(state or "").strip().upper()
    raw_zip = str(postal_code or "").strip()
    zip5 = normalize_us_zip5(raw_zip)
    raw_street = " ".join(re.sub(r"[\r\n\t]+", " ", str(street or "")).split())

    if (st and st not in _US_STATE_CODES) or (raw_zip and not zip5):
        return "Skipped_Non_US", "UNMAPPED_NON_US", "", ""
    if _PO_BOX_RE.match(raw_street):
        return "Skipped_PO_Box", ("ZCTA_FALLBACK" if zip5 else "UNMAPPED_MISSING"), "", zip5
    clean_street = normalize_street_for_geocoder(raw_street)
    if clean_street.upper() in _PLACEHOLDER_STREETS:
        return "Skipped_Missing_Street", ("ZCTA_FALLBACK" if zip5 else "UNMAPPED_MISSING"), "", zip5
    if not zip5 and not (city.strip() and st):
        return "Skipped_Incomplete", "UNMAPPED_MISSING", clean_street, ""
    return None, "PENDING", clean_street, zip5


def normalize_address_hash(
    street: str = "",
    city: str = "",
    state: str = "",
    postal_code: str = "",
) -> str:
    """Compute a deterministic SHA-256 ``address_hash`` from normalized address components."""
    canonical = "|".join(
        " ".join(str(part or "").strip().upper().split())
        for part in (street, city, state, postal_code)
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _default_post_batch_csv(
    url: str,
    csv_body: str,
    form_fields: dict[str, str],
    timeout: float,
) -> str:
    from public_collector.http_client import _PUBLIC_HTTP_SESSION

    resp = _PUBLIC_HTTP_SESSION.post(
        url,
        data=form_fields,
        files={"addressFile": ("addresses.csv", csv_body.encode("utf-8"), "text/csv")},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.text


def _validate_deidentified_row(row: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """Validate via strict allowlist and extract canonical (address_hash, street, city, state, postal)."""
    cleaned = validate_geocoder_input_row(row)
    street = cleaned.get("street", "")
    city = cleaned.get("city", "")
    state = (cleaned.get("state") or cleaned.get("state_code") or "").upper()
    postal = cleaned.get("postal_code") or cleaned.get("zip") or ""
    addr_hash = cleaned.get("address_hash") or normalize_address_hash(street, city, state, postal)
    return addr_hash, street, city, state, postal


def parse_census_batch_csv(
    csv_text: str,
    *,
    campus_lat: float,
    campus_lon: float,
    zip5_by_hash: dict[str, str] | None = None,
    vintage: str = "CensusGeocoder-Current",
) -> list[dict[str, Any]]:
    """Parse the official 12-column U.S. Census geographies/addressbatch CSV response."""
    rows_out: list[dict[str, Any]] = []
    zip_lookup = zip5_by_hash or {}
    reader = csv.reader(io.StringIO(csv_text))
    for cols in reader:
        if not cols or not cols[0].strip():
            continue
        addr_hash = cols[0].strip()
        match_status = cols[2].strip() if len(cols) > 2 else "No_Match"
        match_type = cols[3].strip() if len(cols) > 3 else ""
        lon_lat = cols[5].strip() if len(cols) > 5 else ""
        st_fips = cols[8].strip().zfill(2) if len(cols) > 8 and cols[8].strip() else ""
        cnty_part = cols[9].strip().zfill(3) if len(cols) > 9 and cols[9].strip() else ""
        county_fips = f"{st_fips}{cnty_part}" if st_fips and cnty_part else ""
        tract = cols[10].strip().zfill(6) if len(cols) > 10 and cols[10].strip() else ""
        block = cols[11].strip() if len(cols) > 11 and cols[11].strip() else ""
        block_group = block[:1] if block else ""
        geoid_tract_11 = f"{county_fips}{tract}" if county_fips and tract else ""
        zip5 = zip_lookup.get(addr_hash, "")

        lat: float | None = None
        lon: float | None = None
        miles: float | None = None
        geojson_pt = ""
        if "," in lon_lat:
            parts = lon_lat.split(",", 1)
            try:
                lon = round(float(parts[0].strip()), 6)
                lat = round(float(parts[1].strip()), 6)
                miles = haversine_miles(campus_lat, campus_lon, lat, lon)
                geojson_pt = json.dumps({"type": "Point", "coordinates": [lon, lat]}, separators=(",", ":"))
            except ValueError:
                lat, lon = None, None

        if match_status == "Match" and lat is not None:
            precision = "EXACT_STREET" if match_type.lower() == "exact" else "INTERPOLATED_STREET"
        elif zip5:
            precision = "ZCTA_FALLBACK"
        else:
            precision = "UNMAPPED_MISSING"

        rows_out.append(
            {
                "address_hash": addr_hash,
                "match_status": match_status or "No_Match",
                "match_type": match_type,
                "geocode_precision": precision,
                "postal_code_5": zip5,
                "matched_lat": lat,
                "matched_lon": lon,
                "state_fips": st_fips,
                "county_fips": county_fips,
                "census_tract": tract,
                "census_block_group": block_group,
                "geoid_tract_11": geoid_tract_11,
                "miles_to_campus": miles,
                "geojson_point": geojson_pt,
                "geocoded_vintage": vintage,
            }
        )
    return rows_out


def geocode_address_batches(
    records: list[dict[str, Any]],
    *,
    campus_lat: float,
    campus_lon: float,
    existing_cache: dict[str, dict[str, Any]] | None = None,
    batch_size: int = MAX_CENSUS_BATCH_SIZE,
    timeout: float = 60.0,
    poster: BatchPostCsvFn = _default_post_batch_csv,
) -> list[dict[str, Any]]:
    """Incrementally batch-geocode deduplicated ``address_hash`` records with local hygiene pre-screening."""
    if batch_size < 1 or batch_size > MAX_CENSUS_BATCH_SIZE:
        raise ValueError(f"Census batch_size must be between 1 and {MAX_CENSUS_BATCH_SIZE}.")
    cache = dict(existing_cache or {})
    pending: list[tuple[str, str, str, str, str]] = []
    zip5_by_hash: dict[str, str] = {}
    seen_hashes: set[str] = set()

    for rec in records:
        addr_hash, street, city, state, postal = _validate_deidentified_row(rec)
        if addr_hash in cache or addr_hash in seen_hashes:
            continue
        seen_hashes.add(addr_hash)
        skip_status, precision, clean_street, zip5 = classify_address_pre_geocode(street, city, state, postal)
        if skip_status is not None:
            cache[addr_hash] = {
                "address_hash": addr_hash,
                "match_status": skip_status,
                "match_type": "",
                "geocode_precision": precision,
                "postal_code_5": zip5,
                "matched_lat": None,
                "matched_lon": None,
                "state_fips": "",
                "county_fips": "",
                "census_tract": "",
                "census_block_group": "",
                "geoid_tract_11": "",
                "miles_to_campus": None,
                "geojson_point": "",
                "geocoded_vintage": "PreScreened-Local",
            }
            continue
        zip5_by_hash[addr_hash] = zip5
        pending.append((addr_hash, clean_street, city, state, zip5))

    form_fields = {"benchmark": "Public_AR_Current", "vintage": "Current_Current"}
    for i in range(0, len(pending), batch_size):
        chunk = pending[i : i + batch_size]
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        for row in chunk:
            writer.writerow(row)
        resp_csv = poster(CENSUS_BATCH_GEOCODER_URL, buf.getvalue(), form_fields, timeout)
        for parsed in parse_census_batch_csv(
            resp_csv,
            campus_lat=campus_lat,
            campus_lon=campus_lon,
            zip5_by_hash=zip5_by_hash,
        ):
            cache[parsed["address_hash"]] = parsed

    return [cache[k] for k in sorted(cache)]


def load_deidentified_address_csv(csv_path: Path | None) -> list[dict[str, Any]]:
    """Load an optional de-identified CSV of addresses (``address_hash,street,city,state,postal_code``)."""
    if csv_path is None or not csv_path.is_file():
        return []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]
