"""Tests for isolated L1_Public collector, privacy guardrails, SHA-256 verification, and Silver dbt dimensions."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
COLLECTOR_PKG_ROOT = REPO_ROOT / "modules" / "public-collector"
if str(COLLECTOR_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(COLLECTOR_PKG_ROOT))
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
if str(ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(ELT_ROOT))

from public_collector.collector import collect_public_enrichment, verify_public_manifest
from public_collector.contracts import (
    PublicCollectorConfig,
    validate_bls_post_payload,
    validate_geocoder_input_row,
    validate_public_query_params,
)
from public_collector.geocoder import (
    classify_address_pre_geocode,
    geocode_address_batches,
    normalize_address_hash,
    normalize_street_for_geocoder,
    normalize_us_zip5,
)
from public_collector.http_client import haversine_miles


def test_public_collector_strict_module_isolation() -> None:
    """Assert modules/public-collector/ has zero Python imports from 02-elt-and-orchestration or internal apps."""
    forbidden_prefixes = ("ingestion", "orchestration", "ai_assistant", "superset", "frappe_client")
    pkg_dir = COLLECTOR_PKG_ROOT / "public_collector"
    py_files = sorted(pkg_dir.glob("*.py"))
    assert len(py_files) >= 4
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden_prefixes), f"Forbidden import {alias.name} in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden_prefixes), f"Forbidden import {node.module} in {py_file}"


def test_public_query_privacy_allowlist_blocks_pii() -> None:
    """Verify outbound public API validator allows geography/institution/CIP keys and rejects PII."""
    safe = validate_public_query_params({"for": "county:*", "in": "state:39", "year": "2023"})
    assert safe["in"] == "state:39"

    with pytest.raises(ValueError, match="Blocked outbound public API parameter"):
        validate_public_query_params({"student_id": "S123456"})

    with pytest.raises(ValueError, match="Blocked PII-shaped value"):
        validate_public_query_params({"for": "123-45-6789"})

    with pytest.raises(ValueError, match="Blocked PII-shaped value"):
        validate_public_query_params({"in": "student@university.edu"})

    # BLS POST privacy validator blocks non-public series IDs and non-allowlisted fields
    valid_bls = validate_bls_post_payload({"seriesid": ["CUUR0000SA0", "OEUS0600000000000015125213"], "startyear": "2018", "endyear": "2025"})
    assert len(valid_bls["seriesid"]) == 2  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Blocked non-public BLS seriesid"):
        validate_bls_post_payload({"seriesid": ["STUDENT-12345"]})
    with pytest.raises(ValueError, match="Blocked non-allowlisted BLS POST fields"):
        validate_bls_post_payload({"seriesid": ["CUUR0000SA0"], "student_email": "x@university.edu"})

    # Geocoder strict allowlist rejects ANY unrecognized column (not just a fixed blocklist)
    ok_row = validate_geocoder_input_row({"street": "100 High St", "city": "Columbus", "state": "OH", "postal_code": "43215"})
    assert ok_row["state"] == "OH"
    for bad_key in ("person_id", "banner_pidm", "emplid", "full_name"):
        with pytest.raises(ValueError, match="Blocked non-allowlisted geocoder input columns"):
            validate_geocoder_input_row({bad_key: "999", "street": "100 High St", "state": "OH"})
    with pytest.raises(ValueError, match="Blocked PII-shaped value"):
        validate_geocoder_input_row({"street": "student@university.edu", "state": "OH"})
    with pytest.raises(ValueError, match="Invalid address_hash"):
        validate_geocoder_input_row({"address_hash": "John Doe", "street": "100 High St", "state": "OH"})
    with pytest.raises(ValueError, match="Invalid public API key format"):
        PublicCollectorConfig(census_api_key="bad key with spaces!")

    # Verify DuckDB sha256() matches Python normalize_address_hash() byte-for-byte
    con_hash = duckdb.connect(":memory:")
    try:
        duck_hash = con_hash.execute(
            "SELECT sha256('|' || upper(trim('39049')) || '|' || upper(trim('OH')) || '|' || upper(trim('432')));"
        ).fetchone()
        assert duck_hash is not None
        assert duck_hash[0] == normalize_address_hash("", "39049", "OH", "432")
    finally:
        con_hash.close()


def test_census_batch_geocoder_chunking_incremental_cache_and_parsing() -> None:
    """Verify official Census batch CSV parsing, batch chunking, and incremental address_hash deduplication."""
    h1 = normalize_address_hash("100 High St", "Columbus", "OH", "43215")
    h2 = normalize_address_hash("200 Main St", "Athens", "OH", "45701")
    h3 = normalize_address_hash("999 Unknown Rd", "Nowhere", "OH", "43000")

    posted_batches: list[list[str]] = []

    def _fake_batch_post(url: str, csv_body: str, form_fields: dict[str, str], _timeout: float) -> str:
        assert urlparse(url).hostname == "geocoding.geo.census.gov"
        assert form_fields["benchmark"] == "Public_AR_Current"
        lines = [ln for ln in csv_body.strip().splitlines() if ln]
        posted_batches.append(lines)
        out_lines: list[str] = []
        for ln in lines:
            aid = ln.split(",", 1)[0]
            if aid == h2:
                out_lines.append(
                    f'"{aid}","200 Main St, Athens, OH, 45701","Match","Exact","200 MAIN ST, ATHENS, OH, 45701","-82.1013,39.3292","123","L","39","009","973000","2001"'
                )
            else:
                out_lines.append(f'"{aid}","999 Unknown Rd, Nowhere, OH, 43000","No_Match"')
        return "\n".join(out_lines) + "\n"

    # Verify local hygiene pre-screening for malformed, PO Box, New England 4-digit ZIP, ZIP+4, and international addresses
    assert normalize_us_zip5("2138") == "02138"
    assert normalize_us_zip5("43210-1234") == "43210"
    assert normalize_us_zip5("M5V 3L9") == ""
    assert normalize_street_for_geocoder("123 Oak St, Apt 4B c/o Jane Smith") == "123 Oak St"
    assert classify_address_pre_geocode("P.O. Box 412", "Columbus", "OH", "43210")[0:2] == ("Skipped_PO_Box", "ZCTA_FALLBACK")
    assert classify_address_pre_geocode("100 King St", "Toronto", "ON", "M5V 3L9")[0:2] == ("Skipped_Non_US", "UNMAPPED_NON_US")
    assert classify_address_pre_geocode("UNKNOWN", "Columbus", "OH", "43210")[0:2] == ("Skipped_Missing_Street", "ZCTA_FALLBACK")

    existing_cache = {
        h1: {
            "address_hash": h1,
            "match_status": "Match",
            "match_type": "Exact",
            "geocode_precision": "EXACT_STREET",
            "postal_code_5": "43215",
            "matched_lat": 39.9612,
            "matched_lon": -82.9988,
            "state_fips": "39",
            "county_fips": "39049",
            "census_tract": "003200",
            "census_block_group": "1",
            "geoid_tract_11": "39049003200",
            "miles_to_campus": 0.0,
            "geojson_point": '{"type":"Point","coordinates":[-82.9988,39.9612]}',
            "geocoded_vintage": "CensusGeocoder-Current",
        }
    }
    h_pobox = normalize_address_hash("PO Box 412", "Columbus", "OH", "43210")
    h_intl = normalize_address_hash("100 King St", "Toronto", "ON", "M5V 3L9")
    records = [
        {"address_hash": h1, "street": "100 High St", "city": "Columbus", "state": "OH", "postal_code": "43215"},
        {"street": "200 Main St", "city": "Athens", "state": "OH", "postal_code": "45701"},
        {"street": "200 Main St", "city": "Athens", "state": "OH", "postal_code": "45701"},
        {"street": "999 Unknown Rd", "city": "Nowhere", "state": "OH", "postal_code": "43000"},
        {"street": "PO Box 412", "city": "Columbus", "state": "OH", "postal_code": "43210"},
        {"street": "100 King St", "city": "Toronto", "state": "ON", "postal_code": "M5V 3L9"},
    ]
    results = geocode_address_batches(
        records,
        campus_lat=39.9612,
        campus_lon=-82.9988,
        existing_cache=existing_cache,
        batch_size=1,
        poster=_fake_batch_post,
    )
    # h1 cached, h2 duplicated, PO Box and international pre-screened locally -> only 2 eligible rows posted
    assert len(posted_batches) == 2
    by_hash = {r["address_hash"]: r for r in results}
    assert set(by_hash) == {h1, h2, h3, h_pobox, h_intl}
    assert by_hash[h2]["geocode_precision"] == "EXACT_STREET" and by_hash[h2]["geoid_tract_11"] == "39009973000"
    assert by_hash[h3]["match_status"] == "No_Match" and by_hash[h3]["geocode_precision"] == "ZCTA_FALLBACK"
    assert by_hash[h_pobox]["match_status"] == "Skipped_PO_Box" and by_hash[h_pobox]["matched_lat"] is None
    assert by_hash[h_intl]["match_status"] == "Skipped_Non_US" and by_hash[h_intl]["geocode_precision"] == "UNMAPPED_NON_US"


def test_cached_and_off_modes_sha256_manifest_and_tamper_detection(tmp_path: Path) -> None:
    """Verify cached Parquet + SHA-256 manifest, tamper fail-closed check, and collector_off mode."""
    out_cached = tmp_path / "cached"
    manifest = collect_public_enrichment(PublicCollectorConfig(mode="cached", output_dir=out_cached))
    assert manifest.collector_status == "ready"
    assert manifest.data_tier == "L1_Public"
    table_names = {a.table_name for a in manifest.artifacts}
    assert table_names == {
        "acs_geo_demographics",
        "geo_catchment_spatial",
        "scorecard_ipeds_peers",
        "scorecard_program_outcomes",
        "bls_oews_labor",
        "bls_cpi_u_deflators",
        "nces_ccd_feeder_schools",
        "state_higher_ed_benchmarks",
        "census_geocoded_addresses",
    }
    verified = verify_public_manifest(out_cached)
    assert len(verified.artifacts) == 9

    # Tampering with a published Parquet file must fail SHA-256 verification before DuckDB load
    tampered = out_cached / "acs_geo_demographics.parquet"
    tampered.write_bytes(tampered.read_bytes() + b"corrupted")
    with pytest.raises(ValueError, match="SHA-256 checksum mismatch"):
        verify_public_manifest(out_cached)

    # Off mode writes explicit collector_off manifest with zero artifacts
    out_off = tmp_path / "off"
    off_manifest = collect_public_enrichment(PublicCollectorConfig(mode="off", output_dir=out_off))
    assert off_manifest.collector_status == "collector_off"
    assert off_manifest.artifacts == ()


def test_live_mode_nationwide_all_five_sources_and_graceful_fallback(tmp_path: Path) -> None:
    """Verify all 5 live fetchers work nationwide (non-Ohio campus, TIGERweb, RUCA/SVI/CEEB CSVs, Scorecard cip_4_digit, BLS POST, CCD pagination)."""
    import pyarrow.parquet as pq

    ruca_csv = tmp_path / "ruca.csv"
    ruca_csv.write_text("county_fips,ruca_code\n06037,1\n06003,9\n", encoding="utf-8")
    svi_csv = tmp_path / "svi.csv"
    svi_csv.write_text("FIPS,RPL_THEMES\n06037,0.85\n06003,0.42\n", encoding="utf-8")
    ceeb_csv = tmp_path / "ceeb.csv"
    ceeb_csv.write_text("nces_school_id,high_school_ceeb\n062271003001,051610\n", encoding="utf-8")
    wiche_csv = tmp_path / "wiche.csv"
    wiche_csv.write_text("state_code,hs_grads_base_yr,hs_grads_proj_10yr\nCA,465000,395250\n", encoding="utf-8")

    seen_gets: list[tuple[str, dict[str, str]]] = []
    seen_posts: list[dict[str, Any]] = []
    attempts = {"census": 0}

    def _fake_fetcher(url: str, params: dict[str, str], _timeout: float) -> Any:
        seen_gets.append((url, dict(params)))
        host = urlparse(url).hostname
        if host == "api.census.gov":
            if params.get("for", "").startswith("state:"):
                return [["NAME", "B20004_003E", "state"], ["California", "39400", "06"]]
            attempts["census"] += 1
            if attempts["census"] == 1:
                raise OSError("transient network blip")
            return [
                [
                    "NAME", "B19013_001E", "B19083_001E", "B15003_001E", "B15003_019E", "B15003_020E",
                    "B15003_022E", "B15003_023E", "B15003_024E", "B15003_025E", "B28002_001E",
                    "B28002_004E", "B17001_001E", "B17001_002E", "B01001_005E", "B01001_006E",
                    "B01001_007E", "B01001_029E", "B01001_030E", "B01001_031E", "state", "county",
                ],
                [
                    "Los Angeles County, California", "87760", "0.502", "1000", "70", "115", "220", "100", "20", "10",
                    "1000", "912", "1000", "139", "100", "100", "100", "100", "100", "100", "06", "037",
                ],
                [
                    "Alpine County, California", "64200", "0.410", "500", "40", "60", "80", "40", "10", "5",
                    "500", "360", "500", "90", "20", "20", "20", "20", "20", "20", "06", "003",
                ],
            ]
        if host == "tigerweb.geo.census.gov":
            return {
                "features": [
                    {"attributes": {"GEOID": "06037", "STATE": "06", "BASENAME": "Los Angeles", "INTPTLAT": "+34.1980", "INTPTLON": "-118.2610"}},
                    {"attributes": {"GEOID": "06003", "STATE": "06", "BASENAME": "Alpine", "INTPTLAT": "+38.5972", "INTPTLON": "-119.8206"}},
                ]
            }
        if host == "api.data.gov":
            return {
                "results": [
                    {
                        "id": 110662,
                        "ope6_id": "001315",
                        "school.name": "University of California-Los Angeles",
                        "school.state": "CA",
                        "school.carnegie_basic": 15,
                        "school.ownership": 1,
                        "latest.student.retention_rate.four_year.full_time": 0.97,
                        "latest.completion.completion_rate_4yr_150nt": 0.92,
                        "latest.aid.pell_grant_rate": 0.31,
                        "latest.aid.median_debt.completers.overall": 16500,
                        "latest.earnings.10_yrs_after_entry.median": 81000,
                        "latest.cost.avg_net_price.public": 16900,
                        "latest.cost.tuition.in_state": 13800,
                        "latest.programs.cip_4_digit": [
                            {
                                "code": "1107",
                                "credential": {"level": 3, "title": "Bachelor's Degree"},
                                "earnings": {"highest": {"4_yr": {"overall_median_earnings": 128000}}},
                                "debt": {"staff_grad_plus": {"all": {"eval_inst": {"median": 17500}}}},
                                "counts": {"ipeds_awards2": 320},
                            }
                        ],
                    }
                ]
            }
        if host == "educationdata.urban.org":
            page = params.get("page", "1")
            if page == "1":
                return {
                    "next": "page=2",
                    "results": [
                        {"ncessch": "062271003001", "school_name": "Los Angeles High", "county_code": "06037", "enrollment": 1800, "free_or_reduced_price_lunch": 1260, "title_i_status": 5},
                    ],
                }
            return {
                "next": None,
                "results": [
                    {"ncessch": "060198000101", "school_name": "Alpine Rural High", "county_code": "06003", "enrollment": 240, "free_or_reduced_price_lunch": 120, "title_i_status": 1},
                ],
            }
        raise AssertionError(f"Unexpected GET URL: {url}")

    def _fake_poster(url: str, payload: dict[str, Any], _timeout: float) -> Any:
        assert urlparse(url).hostname == "api.bls.gov"
        seen_posts.append(payload)
        series_out: list[dict[str, Any]] = []
        for sid in payload["seriesid"]:
            if sid == "CUUR0000SA0":
                series_out.append({"seriesID": sid, "data": [{"year": "2024", "value": "313.7"}, {"year": "2025", "value": "316.0"}]})
            elif sid == "CIU2016100000000I":
                series_out.append({"seriesID": sid, "data": [{"year": "2024", "value": "161.4"}, {"year": "2025", "value": "167.2"}]})
            elif sid.endswith("15125213"):
                series_out.append({"seriesID": sid, "data": [{"year": "2024", "value": "168400"}]})
            elif sid.endswith("15125201"):
                series_out.append({"seriesID": sid, "data": [{"year": "2024", "value": "295000"}]})
        return {"Results": {"series": series_out}}

    out_live = tmp_path / "live_ca"
    cfg = PublicCollectorConfig(
        mode="live",
        output_dir=out_live,
        campus_lat=34.0689,
        campus_lon=-118.4452,
        state_fips=("06",),
        home_unitid="110662",
        peer_unitids=("110662",),
        ruca_csv_path=ruca_csv,
        svi_csv_path=svi_csv,
        ceeb_nces_csv_path=ceeb_csv,
        wiche_csv_path=wiche_csv,
        max_retries=2,
    )
    manifest = collect_public_enrichment(cfg, fetcher=_fake_fetcher, poster=_fake_poster)
    assert manifest.collector_status == "ready"
    assert attempts["census"] == 2
    assert all(a.mode_used == "live" for a in manifest.artifacts)
    assert len(seen_posts) >= 2

    acs_rows = pq.read_table(out_live / "acs_geo_demographics.parquet").to_pylist()
    assert {r["state_code"] for r in acs_rows} == {"CA"}
    assert acs_rows[0]["adult_scnc_pop_25_plus"] == 185 and acs_rows[0]["pct_adult_scnc"] == 18.5

    st_rows = pq.read_table(out_live / "state_higher_ed_benchmarks.parquet").to_pylist()
    assert st_rows[0]["state_code"] == "CA" and st_rows[0]["hs_grad_median_earnings"] == 39400
    assert st_rows[0]["fvt_discretionary_threshold_usd"] == 23475
    assert st_rows[0]["wiche_hs_grads_pct_change_10yr"] == -15.0

    cpi_rows = {r["calendar_year"]: r for r in pq.read_table(out_live / "bls_cpi_u_deflators.parquet").to_pylist()}
    assert cpi_rows[2025]["higher_ed_eci_index"] == 167.2 and cpi_rows[2025]["higher_ed_eci_yoy_pct"] > 3.0

    geo_rows = {r["county_fips"]: r for r in pq.read_table(out_live / "geo_catchment_spatial.parquet").to_pylist()}
    assert geo_rows["06003"]["is_rural"] is True and geo_rows["06037"]["is_rural"] is False
    assert geo_rows["06037"]["svi_percentile"] == 0.85

    prog_rows = pq.read_table(out_live / "scorecard_program_outcomes.parquet").to_pylist()
    assert prog_rows[0]["unitid"] == "110662" and prog_rows[0]["cip_code_6"] == "11.0700" and prog_rows[0]["median_earnings_4yr"] == 128000

    oews_rows = {r["cip_code_6"]: r for r in pq.read_table(out_live / "bls_oews_labor.parquet").to_pylist()}
    assert oews_rows["11.0701"]["median_annual_wage"] == 168400 and oews_rows["11.0701"]["regional_employment"] == 295000

    ccd_rows = {r["nces_school_id"]: r for r in pq.read_table(out_live / "nces_ccd_feeder_schools.parquet").to_pylist()}
    assert len(ccd_rows) == 2
    assert ccd_rows["062271003001"]["high_school_ceeb"] == "051610"
    assert ccd_rows["060198000101"]["state_code"] == "CA"

    # Graceful fallback check when live API fails completely
    def _failing_fetcher(_url: str, _params: dict[str, str], _timeout: float) -> Any:
        raise OSError("network offline")

    def _failing_poster(_url: str, _payload: dict[str, Any], _timeout: float) -> Any:
        raise OSError("network offline")

    fallback_manifest = collect_public_enrichment(
        PublicCollectorConfig(mode="live", output_dir=tmp_path / "fallback", max_retries=1),
        fetcher=_failing_fetcher,
        poster=_failing_poster,
    )
    assert fallback_manifest.collector_status == "degraded_cached_fallback"
    assert len(fallback_manifest.warnings) == 6
    cached_modes = {a.table_name: a.mode_used for a in fallback_manifest.artifacts}
    assert cached_modes["acs_geo_demographics"] == "cached" and cached_modes["state_higher_ed_benchmarks"] == "cached"


def test_duckdb_load_dbt_silver_dimensions_and_container_hardening(tmp_path: Path) -> None:
    """Verify DuckDB raw_public load, dbt build of all 5 Silver dimensions, and CIS container isolation."""
    from orchestration.assets_public_enrichment import load_verified_public_benchmarks_to_duckdb
    from scripts.check_container_hardening import audit_compose_hardening

    # 1. Container hardening audit verifies public-collector is strictly isolated on eduoss_public_collector_egress
    assert audit_compose_hardening(REPO_ROOT) == []

    # 2. Cached collection -> DuckDB raw_public.* load
    bench_dir = tmp_path / "public_benchmarks"
    db_path = tmp_path / "lakehouse.duckdb"
    collect_public_enrichment(PublicCollectorConfig(mode="cached", output_dir=bench_dir))
    load_summary = load_verified_public_benchmarks_to_duckdb(bench_dir, db_path)
    assert load_summary["collector_status"] == "ready"
    assert load_summary["tables"]["acs_geo_demographics"] >= 15
    assert load_summary["tables"]["bls_oews_labor"] >= 30
    assert haversine_miles(39.9612, -82.9988, 39.9612, -82.9988) == 0.0

    # 3. Run real dbt build + schema tests across all 5 new L1_Public Silver dimensions
    dbt_dir = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics"
    venv_dbt = REPO_ROOT / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("dbt.exe" if os.name == "nt" else "dbt")
    dbt_bin = str(venv_dbt) if venv_dbt.exists() else "dbt"
    env = {**os.environ, "DUCKDB_PATH": str(db_path), "EDUOSS_ENV": "demo"}
    proc = subprocess.run(
        [
            dbt_bin,
            "build",
            "--target",
            "demo",
            "--select",
            "dim_geo_catchment",
            "dim_labor_market_cip",
            "dim_peer_institutions",
            "dim_program_earnings_benchmarks",
            "dim_feeder_high_schools",
            "dim_state_higher_ed_benchmarks",
            "dim_geocoded_addresses",
        ],
        cwd=str(dbt_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"dbt build failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        geo = con.execute(
            "SELECT COUNT(*), SUM(CASE WHEN is_rural THEN 1 ELSE 0 END), SUM(CASE WHEN is_broadband_desert THEN 1 ELSE 0 END), "
            "SUM(adult_scnc_pop_25_plus) FROM main_silver.dim_geo_catchment;"
        ).fetchone()
        assert geo is not None and geo[0] >= 15 and geo[1] >= 4 and geo[2] >= 3 and geo[3] > 100000
        sample_geojson = con.execute("SELECT geojson_point FROM main_silver.dim_geo_catchment LIMIT 1;").fetchone()
        assert sample_geojson is not None and json.loads(sample_geojson[0])["type"] == "Point"
        labor_cnt = con.execute(
            "SELECT COUNT(*) FROM main_silver.dim_labor_market_cip WHERE real_2025_median_wage > 0 AND higher_ed_eci_index > 100;"
        ).fetchone()
        assert labor_cnt is not None and labor_cnt[0] >= 30
        peers_cnt = con.execute("SELECT COUNT(*) FROM main_silver.dim_peer_institutions WHERE is_carnegie_peer;").fetchone()
        assert peers_cnt is not None and peers_cnt[0] >= 8
        prog_cnt = con.execute("SELECT COUNT(*) FROM main_silver.dim_program_earnings_benchmarks WHERE debt_to_earnings_ratio > 0;").fetchone()
        assert prog_cnt is not None and prog_cnt[0] >= 15
        feeder_cnt = con.execute("SELECT COUNT(*) FROM main_silver.dim_feeder_high_schools WHERE miles_to_campus IS NOT NULL;").fetchone()
        assert feeder_cnt is not None and feeder_cnt[0] >= 8
        st_cnt = con.execute("SELECT COUNT(*) FROM main_silver.dim_state_higher_ed_benchmarks WHERE fvt_discretionary_threshold_usd >= 20000;").fetchone()
        assert st_cnt is not None and st_cnt[0] >= 8
        geo_addr_cnt = con.execute("SELECT COUNT(*) FROM main_silver.dim_geocoded_addresses WHERE match_status = 'Match';").fetchone()
        assert geo_addr_cnt is not None and geo_addr_cnt[0] >= 15
    finally:
        con.close()

    # 3b. End-to-end multi-address preset & pseudonym crosswalk test (rural dorm, urban commuter, international dorm, merged duplicate)
    con_w = duckdb.connect(str(db_path))
    try:
        con_w.execute("CREATE SCHEMA IF NOT EXISTS raw_sis;")
        con_w.execute(
            """
            CREATE OR REPLACE TABLE raw_sis.sis_person_identity (
                person_id INTEGER, university_id VARCHAR, ssn_hash VARCHAR,
                legal_first_name VARCHAR, legal_last_name VARCHAR, birth_date DATE,
                is_hispanic_latino BOOLEAN, is_race_aian BOOLEAN, is_race_asian BOOLEAN,
                is_race_black BOOLEAN, is_race_nhpi BOOLEAN, is_race_white BOOLEAN,
                sex_code VARCHAR, citizenship_code VARCHAR, visa_type VARCHAR,
                is_first_gen BOOLEAN, veteran_status_code VARCHAR, has_ferpa_directory_opt_out BOOLEAN,
                high_school_ceeb VARCHAR, hs_gpa DOUBLE, sat_composite INTEGER, act_composite INTEGER,
                home_state_code VARCHAR, home_county_fips VARCHAR, home_postal_prefix VARCHAR,
                origin_country_code VARCHAR, merged_into_person_id INTEGER, merged_at TIMESTAMP,
                merged_by VARCHAR, source_system_code VARCHAR, source_user_id VARCHAR,
                created_at TIMESTAMP, created_by VARCHAR, updated_at TIMESTAMP, updated_by VARCHAR
            );
            INSERT INTO raw_sis.sis_person_identity VALUES
                (101, 'U101', NULL, 'A', 'RuralDorm', DATE '2006-01-01', FALSE, FALSE, FALSE, FALSE, FALSE, TRUE, 'F', 'US', NULL, TRUE, NULL, FALSE, '362910', 3.7, 1200, 26, 'OH', '39105', '457', 'USA', NULL, NULL, NULL, 'SIS', 'sys', TIMESTAMP '2025-08-01 00:00:00', 'sys', TIMESTAMP '2025-08-01 00:00:00', 'sys'),
                (102, 'U102', NULL, 'B', 'Commuter',  DATE '2005-05-01', FALSE, FALSE, FALSE, FALSE, FALSE, TRUE, 'M', 'US', NULL, FALSE, NULL, FALSE, '361405', 3.5, 1180, 25, 'OH', '39035', '441', 'USA', NULL, NULL, NULL, 'SIS', 'sys', TIMESTAMP '2025-08-01 00:00:00', 'sys', TIMESTAMP '2025-08-01 00:00:00', 'sys'),
                (103, 'U103', NULL, 'C', 'IntlDorm',  DATE '2006-03-01', FALSE, FALSE, TRUE,  FALSE, FALSE, FALSE, 'F', 'NRA', 'F1', FALSE, NULL, FALSE, NULL,     3.9, 1400, 31, 'XX', NULL,    NULL,  'IND', NULL, NULL, NULL, 'SIS', 'sys', TIMESTAMP '2025-08-01 00:00:00', 'sys', TIMESTAMP '2025-08-01 00:00:00', 'sys'),
                (104, 'U104', NULL, 'A', 'DupOf101',  DATE '2006-01-01', FALSE, FALSE, FALSE, FALSE, FALSE, TRUE, 'F', 'US', NULL, TRUE, NULL, FALSE, '362910', 3.7, 1200, 26, 'OH', '39105', '457', 'USA', 101, TIMESTAMP '2025-08-02 00:00:00', 'reg', 'SIS', 'sys', TIMESTAMP '2025-07-01 00:00:00', 'sys', TIMESTAMP '2025-07-01 00:00:00', 'sys');
            CREATE OR REPLACE TABLE raw_sis.ref_residence_halls (
                hall_code VARCHAR, campus_code VARCHAR, hall_name VARCHAR, hall_tier VARCHAR,
                design_bed_capacity INTEGER, offline_maintenance_beds INTEGER
            );
            INSERT INTO raw_sis.ref_residence_halls VALUES ('HALL_A', 'CAMP_01', 'Morrill Tower', 'STANDARD', 400, 10);
            CREATE OR REPLACE TABLE raw_sis.sis_housing_assignments (
                person_id INTEGER, career_id INTEGER, term_code VARCHAR, hall_code VARCHAR,
                room_occupancy_type VARCHAR, housing_status_code VARCHAR, billed_housing_rate DOUBLE,
                prorated_credit_usd DOUBLE, move_in_date DATE, move_out_date DATE
            );
            INSERT INTO raw_sis.sis_housing_assignments VALUES
                (101, 1, '20253', 'HALL_A', 'DOUBLE', 'ASSIGNED', 4200.0, 0.0, DATE '2025-08-20', DATE '2025-12-15'),
                (103, 3, '20253', 'HALL_A', 'DOUBLE', 'ASSIGNED', 4200.0, 0.0, DATE '2025-08-20', DATE '2025-12-15');
            CREATE OR REPLACE TABLE raw_sis.sis_meal_plan_assignments (
                person_id INTEGER, term_code VARCHAR, meal_plan_code VARCHAR, billed_meal_rate DOUBLE
            );
            """
        )
    finally:
        con_w.close()

    proc_hier = subprocess.run(
        [
            dbt_bin,
            "build",
            "--target",
            "demo",
            "--select",
            "seed_address_hierarchy_presets",
            "stg_sis__students",
            "stg_housing__assignments",
            "int_person_pseudonym_crosswalk",
            "int_person_address_resolved",
        ],
        cwd=str(dbt_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc_hier.returncode == 0, f"Hierarchy dbt build failed:\nSTDOUT:\n{proc_hier.stdout}\nSTDERR:\n{proc_hier.stderr}"

    con_h = duckdb.connect(str(db_path), read_only=True)
    try:
        # 1. Duplicate person 104 merged into 101 -> exactly 3 canonical students with 3 distinct compartmentalized hashes each
        xwalk = con_h.execute(
            "SELECT canonical_person_id, person_research_hash, person_geo_hash, person_external_exchange_hash "
            "FROM main_silver.int_person_pseudonym_crosswalk ORDER BY canonical_person_id;"
        ).fetchall()
        assert [r[0] for r in xwalk] == [101, 102, 103]
        for _pid, h_res, h_geo, h_ex in xwalk:
            assert len({h_res, h_geo, h_ex}) == 3 and all(len(h) == 64 for h in (h_res, h_geo, h_ex))

        # 2. Rural dorm student (101) gets DIFFERENT county, rurality, and distance under HOME_ORIGIN vs CURRENT_RESIDENCE
        rows_101 = {
            r[0]: r[1:]
            for r in con_h.execute(
                "SELECT hierarchy_preset, selected_address_type, resolved_county_fips, is_rural, resolved_miles_to_campus, geocode_precision "
                "FROM main_silver.int_person_address_resolved WHERE canonical_person_id = 101;"
            ).fetchall()
        }
        assert rows_101["HOME_ORIGIN"][0] == "HOME" and rows_101["HOME_ORIGIN"][1] == "39105" and rows_101["HOME_ORIGIN"][2] is True
        assert rows_101["HOME_ORIGIN"][3] > 50.0
        assert rows_101["CURRENT_RESIDENCE"][0] == "RESIDENCE" and rows_101["CURRENT_RESIDENCE"][1] == "39049" and rows_101["CURRENT_RESIDENCE"][2] is False
        assert rows_101["CURRENT_RESIDENCE"][3] == 0.0

        # 3. Off-campus commuter (102) falls back cleanly to HOME under both presets
        rows_102 = {
            r[0]: r[1:]
            for r in con_h.execute(
                "SELECT hierarchy_preset, selected_address_type, resolved_county_fips "
                "FROM main_silver.int_person_address_resolved WHERE canonical_person_id = 102;"
            ).fetchall()
        }
        assert rows_102["HOME_ORIGIN"] == ("HOME", "39035") and rows_102["CURRENT_RESIDENCE"] == ("HOME", "39035")

        # 4. International dorm student (103): UNMAPPED_NON_US with NULL lat (zero Null Island) under HOME_ORIGIN,
        #    on-campus 39049 (0.0 miles) under CURRENT_RESIDENCE
        rows_103 = {
            r[0]: r[1:]
            for r in con_h.execute(
                "SELECT hierarchy_preset, selected_address_type, resolved_county_fips, resolved_lat, geocode_precision "
                "FROM main_silver.int_person_address_resolved WHERE canonical_person_id = 103;"
            ).fetchall()
        }
        assert rows_103["HOME_ORIGIN"] == ("HOME", None, None, "UNMAPPED_NON_US")
        assert rows_103["CURRENT_RESIDENCE"][0] == "RESIDENCE" and rows_103["CURRENT_RESIDENCE"][1] == "39049" and rows_103["CURRENT_RESIDENCE"][3] == "EXACT_STREET"
    finally:
        con_h.close()

    # 4. Collector-off mode creates empty raw_public tables + collector_status='collector_off' and dbt build still passes
    off_dir = tmp_path / "public_benchmarks_off"
    off_db = tmp_path / "lakehouse_off.duckdb"
    collect_public_enrichment(PublicCollectorConfig(mode="off", output_dir=off_dir))
    off_summary = load_verified_public_benchmarks_to_duckdb(off_dir, off_db)
    assert off_summary["collector_status"] == "collector_off"
    proc_off = subprocess.run(
        [
            dbt_bin,
            "build",
            "--target",
            "demo",
            "--select",
            "dim_geo_catchment",
            "dim_labor_market_cip",
            "dim_peer_institutions",
            "dim_program_earnings_benchmarks",
            "dim_feeder_high_schools",
            "dim_state_higher_ed_benchmarks",
            "dim_geocoded_addresses",
        ],
        cwd=str(dbt_dir),
        env={**os.environ, "DUCKDB_PATH": str(off_db), "EDUOSS_ENV": "demo"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc_off.returncode == 0, f"collector_off dbt build failed:\n{proc_off.stdout}\n{proc_off.stderr}"
