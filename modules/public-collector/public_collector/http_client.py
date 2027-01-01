"""Shared validated HTTP retry client, CSV overlay loader, nested JSON accessor, and geospatial math."""

from __future__ import annotations

import csv
import math
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

from public_collector.contracts import validate_bls_post_payload, validate_public_query_params

FetchJsonFn = Callable[[str, dict[str, str], float], Any]
PostJsonFn = Callable[[str, dict[str, Any], float], Any]

# Complete 50-state + DC + PR FIPS-to-postal lookup for nationwide sandbox/production live ingestion.
STATE_FIPS_TO_POSTAL: dict[str, str] = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT",
    "10": "DE", "11": "DC", "12": "FL", "13": "GA", "15": "HI", "16": "ID", "17": "IL",
    "18": "IN", "19": "IA", "20": "KS", "21": "KY", "22": "LA", "23": "ME", "24": "MD",
    "25": "MA", "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT", "31": "NE",
    "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND",
    "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD",
    "47": "TN", "48": "TX", "49": "UT", "50": "VT", "51": "VA", "53": "WA", "54": "WV",
    "55": "WI", "56": "WY", "72": "PR",
}


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in statute miles between two WGS84 coordinates."""
    r_miles = 3958.7613
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return round(2.0 * r_miles * math.asin(math.sqrt(a)), 2)


_PUBLIC_HTTP_SESSION = requests.Session()


def default_fetch_json(url: str, params: dict[str, str], timeout: float) -> Any:
    """Execute one privacy-validated HTTP GET request returning parsed JSON."""
    safe_params = validate_public_query_params(params)
    resp = _PUBLIC_HTTP_SESSION.get(url, params=safe_params, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def default_post_json(url: str, payload: dict[str, Any], timeout: float) -> Any:
    """Execute one privacy-validated BLS v2 HTTP POST request returning parsed JSON."""
    safe_payload = validate_bls_post_payload(payload)
    resp = _PUBLIC_HTTP_SESSION.post(url, json=safe_payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def fetch_with_retry(
    url: str,
    params: dict[str, str],
    *,
    timeout: float,
    max_retries: int,
    fetcher: FetchJsonFn,
) -> Any:
    """Execute a validated public GET request with exponential backoff retry."""
    safe_params = validate_public_query_params(params)
    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            return fetcher(url, safe_params, timeout)
        except (requests.RequestException, ValueError, OSError) as exc:
            last_exc = exc
            if attempt + 1 < max_retries:
                time.sleep(min(0.25 * (2**attempt), 2.0))
    raise RuntimeError(f"Public API fetch failed after {max_retries} attempt(s) for {url}: {last_exc}") from last_exc


def post_with_retry(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: float,
    max_retries: int,
    poster: PostJsonFn,
) -> Any:
    """Execute a validated BLS v2 POST request with exponential backoff retry."""
    safe_payload = validate_bls_post_payload(payload)
    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            return poster(url, safe_payload, timeout)
        except (requests.RequestException, ValueError, OSError) as exc:
            last_exc = exc
            if attempt + 1 < max_retries:
                time.sleep(min(0.25 * (2**attempt), 2.0))
    raise RuntimeError(f"Public API POST failed after {max_retries} attempt(s) for {url}: {last_exc}") from last_exc


def nested_get(node: Any, *keys: str) -> Any:
    """Safely traverse nested dict keys returning ``None`` when any segment is absent or non-dict."""
    cur = node
    for key in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def load_csv_index(csv_path: Path | None, key_candidates: tuple[str, ...]) -> dict[str, dict[str, str]]:
    """Load an optional official federal/campus CSV file indexed by its normalized key column."""
    if csv_path is None or not csv_path.is_file():
        return {}
    out: dict[str, dict[str, str]] = {}
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            norm = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
            for kc in key_candidates:
                kval = norm.get(kc.lower(), "")
                if kval:
                    out[kval.zfill(5) if "fips" in kc.lower() else kval] = norm
                    break
    return out
