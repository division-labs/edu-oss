"""Dagster asset loading SHA-256 verified L1_Public Parquet artifacts into DuckDB raw_public.*."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from eduoss.core.clients import connect_duckdb
from dagster import AssetExecutionContext, asset

_ELT_ROOT = Path(__file__).resolve().parent.parent
if str(_ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(_ELT_ROOT))

from orchestration.context import REPO_ROOT, _duckdb_path

# Canonical empty-table DDL used when EDUOSS_ENABLE_PUBLIC_APIS=off so dbt builds never break
# while preserving explicit collector_status='collector_off' telemetry for downstream UI panels.
_EMPTY_PUBLIC_TABLE_DDL: dict[str, str] = {
    "acs_geo_demographics": (
        "county_fips VARCHAR, zcta VARCHAR, postal_prefix VARCHAR, county_name VARCHAR, state_code VARCHAR, "
        "median_household_income BIGINT, pct_bachelors_plus DOUBLE, gini_index DOUBLE, "
        "pct_broadband_access DOUBLE, pct_poverty DOUBLE, youth_pop_10_19 BIGINT, "
        "youth_cliff_pct_change_10yr DOUBLE, adult_scnc_pop_25_plus BIGINT, pct_adult_scnc DOUBLE, "
        "data_vintage VARCHAR"
    ),
    "geo_catchment_spatial": (
        "county_fips VARCHAR, zcta VARCHAR, postal_prefix VARCHAR, state_code VARCHAR, "
        "centroid_lat DOUBLE, centroid_lon DOUBLE, ruca_code INTEGER, svi_percentile DOUBLE, "
        "miles_to_campus DOUBLE, is_rural BOOLEAN, is_broadband_desert BOOLEAN, "
        "geojson_point VARCHAR, data_vintage VARCHAR"
    ),
    "scorecard_ipeds_peers": (
        "unitid VARCHAR, opeid VARCHAR, institution_name VARCHAR, state_code VARCHAR, "
        "carnegie_class VARCHAR, control_type VARCHAR, retention_rate_ft DOUBLE, grad_rate_6yr DOUBLE, "
        "pell_share DOUBLE, median_debt BIGINT, median_earnings_10yr BIGINT, avg_net_price BIGINT, "
        "in_state_tuition BIGINT, is_carnegie_peer BOOLEAN, data_vintage VARCHAR"
    ),
    "scorecard_program_outcomes": (
        "unitid VARCHAR, cip_code_6 VARCHAR, credential_level INTEGER, credential_desc VARCHAR, "
        "median_earnings_4yr BIGINT, median_debt BIGINT, completions_count BIGINT, data_vintage VARCHAR"
    ),
    "bls_oews_labor": (
        "cip_code_6 VARCHAR, soc_code VARCHAR, soc_title VARCHAR, regional_employment BIGINT, "
        "projected_growth_10yr_pct DOUBLE, median_annual_wage BIGINT, p25_annual_wage BIGINT, "
        "p75_annual_wage BIGINT, data_vintage VARCHAR"
    ),
    "bls_cpi_u_deflators": (
        "calendar_year INTEGER, cpi_u_annual_avg DOUBLE, deflator_to_2025 DOUBLE, "
        "higher_ed_eci_index DOUBLE, higher_ed_eci_yoy_pct DOUBLE, data_vintage VARCHAR"
    ),
    "nces_ccd_feeder_schools": (
        "high_school_ceeb VARCHAR, nces_school_id VARCHAR, school_name VARCHAR, state_code VARCHAR, "
        "county_fips VARCHAR, enrollment_g9_g12 BIGINT, graduating_seniors_est BIGINT, "
        "is_title_i BOOLEAN, pct_frl DOUBLE, data_vintage VARCHAR"
    ),
    "state_higher_ed_benchmarks": (
        "state_fips VARCHAR, state_code VARCHAR, hs_grad_median_earnings BIGINT, "
        "hhs_fpl_single_usd BIGINT, fvt_discretionary_threshold_usd BIGINT, "
        "federal_max_pell_award_usd BIGINT, wiche_hs_grads_base_yr BIGINT, "
        "wiche_hs_grads_proj_10yr BIGINT, wiche_hs_grads_pct_change_10yr DOUBLE, data_vintage VARCHAR"
    ),
    "census_geocoded_addresses": (
        "address_hash VARCHAR, match_status VARCHAR, match_type VARCHAR, geocode_precision VARCHAR, "
        "postal_code_5 VARCHAR, matched_lat DOUBLE, matched_lon DOUBLE, state_fips VARCHAR, "
        "county_fips VARCHAR, census_tract VARCHAR, census_block_group VARCHAR, geoid_tract_11 VARCHAR, "
        "miles_to_campus DOUBLE, geojson_point VARCHAR, geocoded_vintage VARCHAR"
    ),
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_manifest_payload(benchmark_dir: Path) -> dict[str, Any]:
    """Validate manifest.json and verify SHA-256 digests of every listed Parquet artifact."""
    manifest_path = benchmark_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing public enrichment manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for art in manifest.get("artifacts", []):
        fname = str(art["file_name"])
        expected = str(art["sha256"])
        fpath = benchmark_dir / fname
        if not fpath.is_file():
            raise FileNotFoundError(f"Missing L1_Public Parquet artifact: {fpath}")
        actual = _sha256_file(fpath)
        if actual != expected:
            raise ValueError(f"SHA-256 mismatch for {fname}: expected {expected}, got {actual}")
    return manifest


def load_verified_public_benchmarks_to_duckdb(
    benchmark_dir: Path,
    duckdb_path: Path,
) -> dict[str, Any]:
    """Verify SHA-256 manifest and load L1_Public Parquet tables into DuckDB ``raw_public.*``."""
    manifest = _verify_manifest_payload(benchmark_dir)
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    con = connect_duckdb(duckdb_path, read_only=False)
    loaded_tables: dict[str, int] = {}
    try:
        con.execute("CREATE SCHEMA IF NOT EXISTS raw_public;")
        status = str(manifest.get("collector_status") or "collector_off")
        mode = str(manifest.get("collector_mode") or "off")
        gen_at = str(manifest.get("generated_at_utc") or "")

        if status == "collector_off":
            for tbl, ddl in _EMPTY_PUBLIC_TABLE_DDL.items():
                con.execute(f"DROP TABLE IF EXISTS raw_public.{tbl};")
                con.execute(f"CREATE TABLE raw_public.{tbl} ({ddl});")
                loaded_tables[tbl] = 0
        else:
            seen: set[str] = set()
            for art in manifest.get("artifacts", []):
                tbl = str(art["table_name"])
                if tbl not in _EMPTY_PUBLIC_TABLE_DDL:
                    continue
                parquet_path = (benchmark_dir / str(art["file_name"])).resolve()
                con.execute(
                    f"CREATE OR REPLACE TABLE raw_public.{tbl} AS SELECT * FROM read_parquet(?);",
                    [str(parquet_path)],
                )
                cnt_row = con.execute(f"SELECT COUNT(*) FROM raw_public.{tbl};").fetchone()
                loaded_tables[tbl] = int(cnt_row[0]) if cnt_row else 0
                seen.add(tbl)
            for missing_tbl, ddl in _EMPTY_PUBLIC_TABLE_DDL.items():
                if missing_tbl not in seen:
                    con.execute(f"DROP TABLE IF EXISTS raw_public.{missing_tbl};")
                    con.execute(f"CREATE TABLE raw_public.{missing_tbl} ({ddl});")
                    loaded_tables[missing_tbl] = 0

        con.execute("DROP TABLE IF EXISTS raw_public.public_collector_manifest;")
        con.execute(
            """
            CREATE TABLE raw_public.public_collector_manifest (
                collector_mode VARCHAR,
                collector_status VARCHAR,
                generated_at_utc VARCHAR,
                artifact_count INTEGER,
                data_tier VARCHAR
            );
            """
        )
        con.execute(
            "INSERT INTO raw_public.public_collector_manifest VALUES (?, ?, ?, ?, 'L1_Public');",
            [mode, status, gen_at, len(manifest.get("artifacts", []))],
        )
    finally:
        con.close()
    return {
        "collector_mode": mode,
        "collector_status": status,
        "tables": loaded_tables,
    }


def _invoke_isolated_collector(benchmark_dir: Path, mode: str) -> None:
    """Invoke the isolated modules/public-collector CLI via subprocess (zero Python coupling)."""
    collector_pkg = REPO_ROOT / "modules" / "public-collector"
    env = dict(os.environ)
    prev_py = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{collector_pkg}{os.pathsep}{prev_py}" if prev_py else str(collector_pkg)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "public_collector.collector",
            "--mode",
            mode,
            "--output-dir",
            str(benchmark_dir),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Isolated public-collector failed: {proc.stderr.strip() or proc.stdout.strip()}")


@asset(group_name="public_enrichment")
def public_enrichment_bronze(context: AssetExecutionContext) -> str:
    """Load SHA-256 verified L1_Public Parquet benchmarks into DuckDB ``raw_public.*``."""
    raw_dir = Path(os.getenv("EDUOSS_PUBLIC_BENCHMARKS_DIR", "data/public_benchmarks"))
    benchmark_dir = raw_dir if raw_dir.is_absolute() else (REPO_ROOT / raw_dir).resolve()
    raw_mode = os.getenv("EDUOSS_ENABLE_PUBLIC_APIS", "cached").strip().lower()
    if raw_mode in {"off", "false", "0", "no", "disabled"}:
        mode = "off"
    elif raw_mode in {"true", "1", "yes", "live"}:
        mode = "live"
    else:
        mode = "cached"

    # Run the isolated collector subprocess when no pre-published manifest exists or when mode=off/live refresh requested.
    manifest_file = benchmark_dir / "manifest.json"
    if not manifest_file.is_file() or mode == "off":
        _invoke_isolated_collector(benchmark_dir, mode=mode)

    summary = load_verified_public_benchmarks_to_duckdb(benchmark_dir, _duckdb_path())
    context.log.info(
        f"Loaded raw_public.* ({summary['collector_status']}, mode={summary['collector_mode']}, "
        f"tables={summary['tables']})."
    )
    return f"public_enrichment:{summary['collector_status']}"


def run_public_enrichment_sync() -> dict[str, Any]:
    """Standalone CLI helper publishing/verifying L1_Public Parquet and loading DuckDB ``raw_public.*``."""
    raw_dir = Path(os.getenv("EDUOSS_PUBLIC_BENCHMARKS_DIR", "data/public_benchmarks"))
    benchmark_dir = raw_dir if raw_dir.is_absolute() else (REPO_ROOT / raw_dir).resolve()
    raw_mode = os.getenv("EDUOSS_ENABLE_PUBLIC_APIS", "cached").strip().lower()
    mode = "off" if raw_mode in {"off", "false", "0", "no", "disabled"} else ("live" if raw_mode in {"true", "1", "yes", "live"} else "cached")
    _invoke_isolated_collector(benchmark_dir, mode=mode)
    return load_verified_public_benchmarks_to_duckdb(benchmark_dir, _duckdb_path())


if __name__ == "__main__":
    result = run_public_enrichment_sync()
    print(json.dumps(result))
