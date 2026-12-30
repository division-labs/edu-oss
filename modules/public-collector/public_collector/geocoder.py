"""Official U.S. Census Bureau Batch Geocoder (up to 10,000 de-identified address_hash rows per POST)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

from public_collector.contracts import validate_geocoder_input_row
from public_collector.http_client import haversine_miles

CENSUS_BATCH_GEOCODER_URL = "https://geocoding.geo.census.gov/geocoder/geographies/addressbatch"
MAX_CENSUS_BATCH_SIZE = 10_000

BatchPostCsvFn = Callable[[str, str, dict[str, str], float], str]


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
    resp = requests.post(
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
    vintage: str = "CensusGeocoder-Current",
) -> list[dict[str, Any]]:
    """Parse the official 12-column U.S. Census geographies/addressbatch CSV response."""
    rows_out: list[dict[str, Any]] = []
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

        rows_out.append(
            {
                "address_hash": addr_hash,
                "match_status": match_status or "No_Match",
                "match_type": match_type,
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
    """Incrementally batch-geocode deduplicated ``address_hash`` records via the U.S. Census Batch Geocoder."""
    if batch_size < 1 or batch_size > MAX_CENSUS_BATCH_SIZE:
        raise ValueError(f"Census batch_size must be between 1 and {MAX_CENSUS_BATCH_SIZE}.")
    cache = dict(existing_cache or {})
    pending: list[tuple[str, str, str, str, str]] = []
    seen_hashes: set[str] = set()

    for rec in records:
        addr_hash, street, city, state, postal = _validate_deidentified_row(rec)
        if addr_hash in cache or addr_hash in seen_hashes:
            continue
        seen_hashes.add(addr_hash)
        pending.append((addr_hash, street, city, state, postal))

    form_fields = {"benchmark": "Public_AR_Current", "vintage": "Current_Current"}
    for i in range(0, len(pending), batch_size):
        chunk = pending[i : i + batch_size]
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        for row in chunk:
            writer.writerow(row)
        resp_csv = poster(CENSUS_BATCH_GEOCODER_URL, buf.getvalue(), form_fields, timeout)
        for parsed in parse_census_batch_csv(resp_csv, campus_lat=campus_lat, campus_lon=campus_lon):
            cache[parsed["address_hash"]] = parsed

    return [cache[k] for k in sorted(cache)]


def load_deidentified_address_csv(csv_path: Path | None) -> list[dict[str, Any]]:
    """Load an optional de-identified CSV of addresses (``address_hash,street,city,state,postal_code``)."""
    if csv_path is None or not csv_path.is_file():
        return []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]
