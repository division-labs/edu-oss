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
    """Normalize 4- or 5-digit US ZIP (or ZIP+4) to 5 digits.

    Args:
        raw_postal: Raw postal code string from input data.

    Returns:
        Zero-padded 5-digit US ZIP code, or empty string for non-US codes.
    """
    # Strip whitespace and extract leading 4-5 digit US ZIP prefix if present.
    cleaned = str(raw_postal or "").strip()
    m = _US_ZIP_RE.match(cleaned)
    # Return zero-padded 5-digit ZIP or empty string when non-US.
    if not m:
        return ""
    return m.group(1).zfill(5)


def normalize_street_for_geocoder(raw_street: str) -> str:
    """Strip control chars, commas, c/o suffixes, and secondary unit clutter.

    Args:
        raw_street: Uncleaned street address string.

    Returns:
        Normalized single-space street string for higher Census match rates.
    """
    # Collapse separators, remove c/o or apartment clutter, and normalize spacing.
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
    """Pre-screen malformed, PO Box, or non-US addresses locally before HTTP calls.

    Args:
        street: Street line from input record.
        city: City name from input record.
        state: Two-letter state or territory code.
        postal_code: Postal or ZIP code string.

    Returns:
        Tuple ``(skip_status, geocode_precision, clean_street, zip5)`` where
        ``skip_status`` is ``None`` when eligible for Census batch geocoding.
    """
    st = str(state or "").strip().upper()
    raw_zip = str(postal_code or "").strip()
    zip5 = normalize_us_zip5(raw_zip)
    raw_street = " ".join(re.sub(r"[\r\n\t]+", " ", str(street or "")).split())

    # Skip international or non-US postal codes before checking street contents.
    if (st and st not in _US_STATE_CODES) or (raw_zip and not zip5):
        return "Skipped_Non_US", "UNMAPPED_NON_US", "", ""
    # Route PO Box and campus-box addresses directly to ZCTA fallback when zip5 exists.
    if _PO_BOX_RE.match(raw_street):
        return "Skipped_PO_Box", ("ZCTA_FALLBACK" if zip5 else "UNMAPPED_MISSING"), "", zip5
    clean_street = normalize_street_for_geocoder(raw_street)
    # Reject placeholder or missing street strings.
    if clean_street.upper() in _PLACEHOLDER_STREETS:
        return "Skipped_Missing_Street", ("ZCTA_FALLBACK" if zip5 else "UNMAPPED_MISSING"), "", zip5
    # Require either a valid 5-digit ZIP or both city and state.
    if not zip5 and not (city.strip() and st):
        return "Skipped_Incomplete", "UNMAPPED_MISSING", clean_street, ""
    return None, "PENDING", clean_street, zip5


def normalize_address_hash(
    street: str = "",
    city: str = "",
    state: str = "",
    postal_code: str = "",
) -> str:
    """Compute a deterministic SHA-256 ``address_hash`` from normalized components.

    Args:
        street: Street address line.
        city: City name.
        state: State or territory code.
        postal_code: Postal or ZIP code.

    Returns:
        64-character lowercase hexadecimal SHA-256 digest.
    """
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
    """Upload a de-identified CSV batch to the Census Geocoder multipart endpoint.

    Args:
        url: Census batch geocoder endpoint URL.
        csv_body: Headerless CSV payload containing de-identified address rows.
        form_fields: Census benchmark and vintage multipart form fields.
        timeout: HTTP request timeout in seconds.

    Returns:
        Raw CSV response body text returned by the Census Geocoder.
    """
    # Submit addressFile multipart CSV upload and raise on HTTP errors.
    from public_collector.http_client import _PUBLIC_HTTP_SESSION

    resp = _PUBLIC_HTTP_SESSION.post(
        url,
        data=form_fields,
        # Attach CSV bytes under the Census-expected addressFile multipart field.
        files={"addressFile": ("addresses.csv", csv_body.encode("utf-8"), "text/csv")},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.text


def _validate_deidentified_row(row: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """Validate via allowlist and extract canonical address components.

    Args:
        row: Raw geocoder input dictionary.

    Returns:
        Tuple ``(address_hash, street, city, state, postal)``.
    """
    # Validate allowed keys/values and normalize street, city, state, and postal fields.
    cleaned = validate_geocoder_input_row(row)
    street = cleaned.get("street", "")
    city = cleaned.get("city", "")
    # Support both state/state_code and postal_code/zip field aliases.
    state = (cleaned.get("state") or cleaned.get("state_code") or "").upper()
    postal = cleaned.get("postal_code") or cleaned.get("zip") or ""
    # Fall back to normalized hash computation when caller did not pre-hash the row.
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
    """Parse the 12-column U.S. Census geographies/addressbatch CSV response.

    Args:
        csv_text: Raw CSV text returned by the Census batch geocoder.
        campus_lat: Campus reference latitude in WGS84 degrees.
        campus_lon: Campus reference longitude in WGS84 degrees.
        zip5_by_hash: Optional lookup mapping ``address_hash`` to normalized 5-digit ZIP.
        vintage: Geocoder benchmark/vintage label stamped on output rows.

    Returns:
        List of normalized geocoded output dictionaries keyed by ``address_hash``.
    """
    # Stream CSV rows and extract Census match metadata, FIPS codes, and coordinates.
    rows_out: list[dict[str, Any]] = []
    zip_lookup = zip5_by_hash or {}
    reader = csv.reader(io.StringIO(csv_text))
    for cols in reader:
        # Skip blank lines lacking an address_hash key in column 0.
        if not cols or not cols[0].strip():
            continue
        # Extract match status, match type, coordinate pair, and Census GEOID components.
        addr_hash = cols[0].strip()
        match_status = cols[2].strip() if len(cols) > 2 else "No_Match"
        match_type = cols[3].strip() if len(cols) > 3 else ""
        lon_lat = cols[5].strip() if len(cols) > 5 else ""
        # Zero-pad state and county FIPS segments and build 5-digit county FIPS.
        st_fips = cols[8].strip().zfill(2) if len(cols) > 8 and cols[8].strip() else ""
        cnty_part = cols[9].strip().zfill(3) if len(cols) > 9 and cols[9].strip() else ""
        county_fips = f"{st_fips}{cnty_part}" if st_fips and cnty_part else ""
        # Zero-pad tract, derive block group digit, and assemble 11-char GEOID tract.
        tract = cols[10].strip().zfill(6) if len(cols) > 10 and cols[10].strip() else ""
        block = cols[11].strip() if len(cols) > 11 and cols[11].strip() else ""
        # Extract first digit of Census block as the 1-digit block group identifier.
        block_group = block[:1] if block else ""
        geoid_tract_11 = f"{county_fips}{tract}" if county_fips and tract else ""
        zip5 = zip_lookup.get(addr_hash, "")

        # Initialize coordinate and spatial metrics before parsing "lon,lat".
        lat: float | None = None
        lon: float | None = None
        miles: float | None = None
        # Default GeoJSON point to empty string when no match coordinates exist.
        geojson_pt = ""
        # Parse "lon,lat" coordinate text when Census returned a point match.
        if "," in lon_lat:
            # Parse Census longitude-first coordinate pair and compute distance to campus.
            parts = lon_lat.split(",", 1)
            try:
                # Round coordinates to 6 decimals and serialize compact GeoJSON Point.
                lon = round(float(parts[0].strip()), 6)
                lat = round(float(parts[1].strip()), 6)
                # Compute haversine miles to campus and compact GeoJSON point.
                miles = haversine_miles(campus_lat, campus_lon, lat, lon)
                geojson_pt = json.dumps({"type": "Point", "coordinates": [lon, lat]}, separators=(",", ":"))
            except ValueError:
                # Clear parsed coordinates if Census returned non-numeric strings.
                lat, lon = None, None

        # Assign geocoding precision tier based on Census match status and ZIP availability.
        if match_status == "Match" and lat is not None:
            precision = "EXACT_STREET" if match_type.lower() == "exact" else "INTERPOLATED_STREET"
        # Fall back to ZCTA precision when ZIP5 exists; otherwise mark unmapped.
        elif zip5:
            precision = "ZCTA_FALLBACK"
        else:
            precision = "UNMAPPED_MISSING"

        # Append normalized L1_Public geocoding record for this address_hash.
        rows_out.append(
            {
                "address_hash": addr_hash,
                "match_status": match_status or "No_Match",
                # Record match type and assigned spatial precision tier.
                "match_type": match_type,
                "geocode_precision": precision,
                # Store fallback ZIP, coordinates, and administrative FIPS codes.
                "postal_code_5": zip5,
                "matched_lat": lat,
                "matched_lon": lon,
                # Store zero-padded state and county FIPS codes.
                "state_fips": st_fips,
                "county_fips": county_fips,
                # Store Census tract/block-group identifiers and derived spatial metrics.
                "census_tract": tract,
                "census_block_group": block_group,
                "geoid_tract_11": geoid_tract_11,
                # Store campus distance, GeoJSON Point, and vintage tag.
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
    """Batch-geocode deduplicated ``address_hash`` records with local pre-screening.

    Args:
        records: De-identified address input dictionaries.
        campus_lat: Campus reference latitude in WGS84 degrees.
        campus_lon: Campus reference longitude in WGS84 degrees.
        existing_cache: Optional pre-populated cache keyed by ``address_hash``.
        batch_size: Maximum rows per Census API POST request (1..10,000).
        timeout: HTTP request timeout in seconds per batch.
        poster: Multipart CSV upload callable for live requests or testing.

    Returns:
        Sorted list of geocoded output records covering cached, skipped, and
        newly matched addresses.
    """
    # Enforce Census batch-size bounds and initialize deduplication state.
    if batch_size < 1 or batch_size > MAX_CENSUS_BATCH_SIZE:
        raise ValueError(f"Census batch_size must be between 1 and {MAX_CENSUS_BATCH_SIZE}.")
    cache = dict(existing_cache or {})
    # Track pending batch tuples, fallback ZIPs, and already-seen hashes.
    pending: list[tuple[str, str, str, str, str]] = []
    zip5_by_hash: dict[str, str] = {}
    seen_hashes: set[str] = set()

    for rec in records:
        # Validate row allowlist and skip hashes already resolved or seen in this run.
        addr_hash, street, city, state, postal = _validate_deidentified_row(rec)
        if addr_hash in cache or addr_hash in seen_hashes:
            continue
        seen_hashes.add(addr_hash)
        # Pre-screen PO Boxes, non-US, or missing addresses before batch upload.
        skip_status, precision, clean_street, zip5 = classify_address_pre_geocode(street, city, state, postal)
        if skip_status is not None:
            # Record local pre-screened result directly in cache without HTTP egress.
            cache[addr_hash] = {
                "address_hash": addr_hash,
                "match_status": skip_status,
                "match_type": "",
                # Record local precision tier and fallback ZIP5.
                "geocode_precision": precision,
                "postal_code_5": zip5,
                # Leave matched coordinates and FIPS codes empty for skipped records.
                "matched_lat": None,
                "matched_lon": None,
                "state_fips": "",
                # Leave county and tract fields blank on skipped records.
                "county_fips": "",
                "census_tract": "",
                # Preserve empty tract/distance attributes and local screening vintage.
                "census_block_group": "",
                "geoid_tract_11": "",
                "miles_to_campus": None,
                # Leave GeoJSON empty and mark PreScreened-Local vintage.
                "geojson_point": "",
                "geocoded_vintage": "PreScreened-Local",
            }
            continue
        # Queue eligible street address for Census batch POST.
        zip5_by_hash[addr_hash] = zip5
        pending.append((addr_hash, clean_street, city, state, zip5))

    # Upload pending records in bounded chunks and merge parsed responses into cache.
    form_fields = {"benchmark": "Public_AR_Current", "vintage": "Current_Current"}
    for i in range(0, len(pending), batch_size):
        # Slice batch chunk and prepare headerless CSV buffer.
        chunk = pending[i : i + batch_size]
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        # Serialize chunk rows as headerless CSV expected by Census addressbatch.
        for row in chunk:
            writer.writerow(row)
        # Post batch CSV to Census Geocoder and parse normalized response rows.
        resp_csv = poster(CENSUS_BATCH_GEOCODER_URL, buf.getvalue(), form_fields, timeout)
        for parsed in parse_census_batch_csv(
            resp_csv,
            # Pass campus origin coordinates and fallback ZIP lookup map.
            campus_lat=campus_lat,
            campus_lon=campus_lon,
            zip5_by_hash=zip5_by_hash,
        ):
            # Cache parsed result by address_hash.
            cache[parsed["address_hash"]] = parsed

    return [cache[k] for k in sorted(cache)]


def load_deidentified_address_csv(csv_path: Path | None) -> list[dict[str, Any]]:
    """Load an optional de-identified CSV of addresses.

    Args:
        csv_path: Path to CSV with ``address_hash,street,city,state,postal_code``
            headers, or ``None``.

    Returns:
        List of row dictionaries read from ``csv_path``, or empty list if missing.
    """
    if csv_path is None or not csv_path.is_file():
        return []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]
