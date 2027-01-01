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
        "calendar_year INTEGER, cpi_u_annual_avg DOUBLE, cpi_deflator DOUBLE, "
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
    """Compute lowercase hexadecimal SHA-256 digest for a file in 64 KiB chunks.

    Args:
        path: File path to hash.

    Returns:
        Lowercase 64-character SHA-256 hexadecimal digest.
    """
    # Stream binary file chunks to avoid loading large Parquet files into memory.
    h = hashlib.sha256()
    with path.open("rb") as fh:
        # Read 64 KiB blocks until EOF and update hash digest.
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_manifest_payload(benchmark_dir: Path) -> dict[str, Any]:
    """Validate ``manifest.json`` and verify SHA-256 digests of listed Parquet files.

    Args:
        benchmark_dir: Directory holding ``manifest.json`` and L1_Public Parquet files.

    Returns:
        Parsed manifest dictionary after verifying all artifact digests.
    """
    # Ensure manifest.json exists before validating declared Parquet artifacts.
    manifest_path = benchmark_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing public enrichment manifest: {manifest_path}")
    # Load manifest JSON and iterate through every artifact entry.
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for art in manifest.get("artifacts", []):
        # Confirm each artifact file exists and matches its recorded SHA-256 digest.
        fname = str(art["file_name"])
        expected = str(art["sha256"])
        fpath = benchmark_dir / fname
        # Fail closed when an expected Parquet file is missing on disk.
        if not fpath.is_file():
            raise FileNotFoundError(f"Missing L1_Public Parquet artifact: {fpath}")
        # Fail closed on any cryptographic digest mismatch.
        actual = _sha256_file(fpath)
        if actual != expected:
            raise ValueError(f"SHA-256 mismatch for {fname}: expected {expected}, got {actual}")
    return manifest


def load_verified_public_benchmarks_to_duckdb(
    benchmark_dir: Path,
    duckdb_path: Path,
) -> dict[str, Any]:
    """Verify SHA-256 manifest and load L1_Public Parquet tables into DuckDB.

    Args:
        benchmark_dir: Directory containing ``manifest.json`` and Parquet artifacts.
        duckdb_path: Target DuckDB lakehouse database path.

    Returns:
        Summary dictionary with ``collector_mode``, ``collector_status``, and
        per-table row counts.
    """
    # Verify artifact integrity first and open target DuckDB lakehouse database.
    manifest = _verify_manifest_payload(benchmark_dir)
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)
    con = connect_duckdb(duckdb_path, read_only=False)
    loaded_tables: dict[str, int] = {}
    try:
        # Ensure raw_public schema exists and extract collector telemetry fields.
        con.execute("CREATE SCHEMA IF NOT EXISTS raw_public;")
        status = str(manifest.get("collector_status") or "collector_off")
        mode = str(manifest.get("collector_mode") or "off")
        # Extract UTC generation timestamp and branch on collector_off status.
        gen_at = str(manifest.get("generated_at_utc") or "")

        if status == "collector_off":
            # Create empty typed stub tables so dbt builds succeed when collector is off.
            for tbl, ddl in _EMPTY_PUBLIC_TABLE_DDL.items():
                # Drop any stale raw_public table before recreating empty schema.
                con.execute(f"DROP TABLE IF EXISTS raw_public.{tbl};")
                # Materialize empty typed raw_public table and zero row count.
                con.execute(f"CREATE TABLE raw_public.{tbl} ({ddl});")
                loaded_tables[tbl] = 0
        else:
            seen: set[str] = set()
            # Load each verified Parquet artifact declared in manifest.json.
            for art in manifest.get("artifacts", []):
                # Skip unknown table names not declared in canonical raw_public DDL.
                tbl = str(art["table_name"])
                if tbl not in _EMPTY_PUBLIC_TABLE_DDL:
                    continue
                # Resolve absolute Parquet path and materialize DuckDB table.
                parquet_path = (benchmark_dir / str(art["file_name"])).resolve()
                con.execute(
                    # Replace raw_public table from verified Parquet file path.
                    f"CREATE OR REPLACE TABLE raw_public.{tbl} AS SELECT * FROM read_parquet(?);",
                    # Bind resolved Parquet file path as positional parameter.
                    [str(parquet_path)],
                )
                # Record loaded row count for telemetry reporting.
                cnt_row = con.execute(f"SELECT COUNT(*) FROM raw_public.{tbl};").fetchone()
                loaded_tables[tbl] = int(cnt_row[0]) if cnt_row else 0
                seen.add(tbl)
            # Backfill any omitted canonical public table with an empty typed stub.
            for missing_tbl, ddl in _EMPTY_PUBLIC_TABLE_DDL.items():
                # Skip tables already loaded from manifest artifacts.
                if missing_tbl not in seen:
                    con.execute(f"DROP TABLE IF EXISTS raw_public.{missing_tbl};")
                    # Recreate empty stub table using canonical DDL schema.
                    con.execute(f"CREATE TABLE raw_public.{missing_tbl} ({ddl});")
                    # Record zero row count for omitted stub tables.
                    loaded_tables[missing_tbl] = 0

        # Replace raw_public.public_collector_manifest metadata table atomically.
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
        # Insert the single telemetry row summarizing the loaded collector run.
        con.execute(
            "INSERT INTO raw_public.public_collector_manifest VALUES (?, ?, ?, ?, 'L1_Public');",
            [mode, status, gen_at, len(manifest.get("artifacts", []))],
        )
    finally:
        con.close()
    # Return mode, status, and table row counts for asset logging.
    return {
        "collector_mode": mode,
        "collector_status": status,
        "tables": loaded_tables,
    }


def _invoke_isolated_collector(benchmark_dir: Path, mode: str) -> None:
    """Invoke the isolated ``modules/public-collector`` CLI via subprocess.

    Args:
        benchmark_dir: Output directory where manifest and Parquet files are written.
        mode: Collector execution mode (``cached``, ``live``, or ``off``).
    """
    # Prepend modules/public-collector to PYTHONPATH for isolated subprocess execution.
    collector_pkg = REPO_ROOT / "modules" / "public-collector"
    env = dict(os.environ)
    prev_py = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{collector_pkg}{os.pathsep}{prev_py}" if prev_py else str(collector_pkg)
    # Run public_collector.collector CLI synchronously with bounded 90s timeout.
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "public_collector.collector",
            # Pass normalized collector mode and target output directory.
            "--mode",
            mode,
            "--output-dir",
            str(benchmark_dir),
        ],
        # Forward isolated PYTHONPATH and capture stdout/stderr under 90s limit.
        env=env,
        capture_output=True,
        # Decode text streams and bound collector runtime to 90 seconds.
        text=True,
        timeout=90,
        check=False,
    )
    # Surface stderr/stdout diagnostics if the isolated collector fails.
    if proc.returncode != 0:
        raise RuntimeError(f"Isolated public-collector failed: {proc.stderr.strip() or proc.stdout.strip()}")


@asset(group_name="public_enrichment")
def public_enrichment_bronze(context: AssetExecutionContext) -> str:
    """Load SHA-256 verified L1_Public Parquet benchmarks into DuckDB ``raw_public.*``.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Status string encoding the active ``collector_status``.
    """
    # Resolve benchmark output directory and normalize EDUOSS_ENABLE_PUBLIC_APIS mode.
    raw_dir = Path(os.getenv("EDUOSS_PUBLIC_BENCHMARKS_DIR", "data/public_benchmarks"))
    benchmark_dir = raw_dir if raw_dir.is_absolute() else (REPO_ROOT / raw_dir).resolve()
    raw_mode = os.getenv("EDUOSS_ENABLE_PUBLIC_APIS", "cached").strip().lower()
    # Map boolean/alias env strings to off, live, or cached mode.
    if raw_mode in {"off", "false", "0", "no", "disabled"}:
        mode = "off"
    elif raw_mode in {"true", "1", "yes", "live"}:
        mode = "live"
    else:
        # Default unrecognized values safely to cached fixture mode.
        mode = "cached"

    # Run the isolated collector subprocess when no manifest exists or mode=off is requested.
    manifest_file = benchmark_dir / "manifest.json"
    if not manifest_file.is_file() or mode == "off":
        _invoke_isolated_collector(benchmark_dir, mode=mode)

    # Verify manifest digests and load verified Parquet tables into DuckDB.
    summary = load_verified_public_benchmarks_to_duckdb(benchmark_dir, _duckdb_path())
    # Log effective collector status, mode, and per-table row counts.
    context.log.info(
        # Format collector telemetry summary for Dagster run logs.
        f"Loaded raw_public.* ({summary['collector_status']}, mode={summary['collector_mode']}, "
        # Include loaded table row count summary for Dagster UI telemetry.
        f"tables={summary['tables']})."
    )
    # Return asset output marker encoding final collector status.
    return f"public_enrichment:{summary['collector_status']}"


def run_public_enrichment_sync() -> dict[str, Any]:
    """Publish/verify L1_Public Parquet and load DuckDB ``raw_public.*``.

    Returns:
        Summary dictionary produced by ``load_verified_public_benchmarks_to_duckdb``.
    """
    # Resolve benchmark directory and normalize EDUOSS_ENABLE_PUBLIC_APIS mode.
    raw_dir = Path(os.getenv("EDUOSS_PUBLIC_BENCHMARKS_DIR", "data/public_benchmarks"))
    benchmark_dir = raw_dir if raw_dir.is_absolute() else (REPO_ROOT / raw_dir).resolve()
    raw_mode = os.getenv("EDUOSS_ENABLE_PUBLIC_APIS", "cached").strip().lower()
    # Run isolated collector subprocess and load verified Parquet tables into DuckDB.
    mode = "off" if raw_mode in {"off", "false", "0", "no", "disabled"} else ("live" if raw_mode in {"true", "1", "yes", "live"} else "cached")
    _invoke_isolated_collector(benchmark_dir, mode=mode)
    return load_verified_public_benchmarks_to_duckdb(benchmark_dir, _duckdb_path())


if __name__ == "__main__":
    result = run_public_enrichment_sync()
    print(json.dumps(result))
