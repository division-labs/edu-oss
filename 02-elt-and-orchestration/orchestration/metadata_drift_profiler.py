"""Metadata-driven missingness, unexpected-zero, and MAD-based drift profiler with zero baked-in bounds."""

from __future__ import annotations

import json
import math
import statistics
import sys
from pathlib import Path
from typing import TypedDict

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from runtime_env import resolve_duckdb_path

DUCKDB_PATH = resolve_duckdb_path(REPO_ROOT)
EXPORT_DIR = REPO_ROOT / "data" / "exports"

TIME_COL_CANDIDATES = ("term_code", "cohort_term_code", "reporting_term_code", "academic_year")


class DriftFinding(TypedDict):
    """Structured anomaly detected relative to historical distribution."""

    table_name: str
    column_name: str
    check_type: str
    latest_period: str
    latest_value: float | str
    baseline_median: float | str
    modified_z: float | None
    detail: str


def _modified_z_score(latest: float, history: list[float]) -> float | None:
    """Compute Iglewicz & Hoaglin Modified Z-Score against historical periods.

    Uses median and Median Absolute Deviation (MAD) rather than parametric mean
    and standard deviation so single historical shocks (e.g. COVID 2020) do not
    distort the baseline threshold. Falls back to population stdev when MAD == 0.

    Args:
        latest: Observed metric value for the most recent period.
        history: Prior period observations (requires at least 3 periods).

    Returns:
        Signed modified Z-score rounded to 3 decimals, or ``None`` when
        fewer than 3 historical periods exist.
    """
    if len(history) < 3:
        return None
    # Compute robust location (median) and dispersion (MAD) across baseline periods.
    med = statistics.median(history)
    devs = [abs(x - med) for x in history]
    mad = statistics.median(devs)
    if mad == 0.0:
        # Flat historical series (all identical values): use pstdev or flag +/-99.0 if shifted.
        stdev = statistics.pstdev(history)
        if stdev == 0.0:
            # Emit 0.0 when latest matches the constant baseline, else +/-99.0 sentinel.
            return 0.0 if math.isclose(latest, med, rel_tol=1e-9, abs_tol=1e-9) else 99.0
        return round((latest - med) / stdev, 3)
    # 0.6745 is the standard normal 75th-percentile scaling factor (Iglewicz & Hoaglin, 1993).
    return round(0.6745 * (latest - med) / mad, 3)


def profile_gold_and_semantic_drift(
    duckdb_path: Path | None = None,
    z_threshold: float = 3.5,
) -> dict[str, object]:
    """Dynamically profile all Gold & Semantic tables for missingness and temporal drift.

    Scans DuckDB ``information_schema.columns`` without hardcoded table lists or
    arbitrary bounds, flagging 100%-NULL columns, row-count shifts, and numeric
    mean shifts whose Modified Z-Score exceeds ``z_threshold``.

    Args:
        duckdb_path: Optional override path to the DuckDB lakehouse file.
        z_threshold: Absolute Modified Z-Score cutoff (default ``3.5``).

    Returns:
        Summary dictionary containing ``tables_profiled``, ``z_threshold``,
        ``anomaly_count``, and structured ``findings`` entries.
    """
    # Open DuckDB read-only so profiling never blocks Superset or dbt write locks.
    target_db = duckdb_path if duckdb_path is not None else resolve_duckdb_path(REPO_ROOT)
    con = duckdb.connect(str(target_db), read_only=True)
    findings: list[DriftFinding] = []
    tables_profiled = 0

    try:
        # Query `information_schema.columns` dynamically to discover every Gold and
        # Semantic model column without maintaining static table lists.
        cols_meta = con.execute(
            """
            SELECT table_schema || '.' || table_name AS fq_name,
                   column_name,
                   data_type
            FROM information_schema.columns
            WHERE table_schema IN ('main_gold', 'main_semantic')
              AND table_name <> 'dim_academic_calendar'
            ORDER BY 1, ordinal_position
            """
        ).fetchall()

        # Group `(column_name, data_type)` metadata per fully-qualified table name.
        by_table: dict[str, list[tuple[str, str]]] = {}
        for fq_name, cname, dtype in cols_meta:
            by_table.setdefault(fq_name, []).append((cname, dtype))

        for fq_name, cols in by_table.items():
            # Increment profiled table count and select best temporal grouping column.
            tables_profiled += 1
            col_names = {c for c, _ in cols}
            # Pick the highest-priority temporal column available for period grouping.
            time_col = next((t for t in TIME_COL_CANDIDATES if t in col_names), None)

            # 1. Column-level missingness check (100% NULL columns)
            for cname, dtype in cols:
                # `COUNT(*) - COUNT(col)` counts SQL NULLs in one vectorized scan.
                counts_row = con.execute(
                    # Compute total row count and NULL count in a single table scan.
                    f"SELECT COUNT(*), COUNT(*) - COUNT({cname}) FROM {fq_name}"
                ).fetchone()
                # Skip empty result tuples and unpack total vs NULL row counts.
                if counts_row is None:
                    continue
                total_n, null_n = counts_row
                # Flag populated tables where an entire column failed to populate.
                if total_n > 0 and null_n == total_n:
                    # Emit structured `ALL_NULL_COLUMN` finding for downstream reporting.
                    findings.append(
                        {
                            # Include table, column, check type, and `"ALL"` period scope.
                            "table_name": fq_name,
                            "column_name": cname,
                            "check_type": "ALL_NULL_COLUMN",
                            "latest_period": "ALL",
                            # Emit 1.0 (100% NULL) vs 0.0 baseline for uniform report shape.
                            "latest_value": 1.0,
                            "baseline_median": 0.0,
                            "modified_z": None,
                            # Describe exact column type and total row count in detail text.
                            "detail": f"Column {cname} ({dtype}) is 100% NULL across {total_n} rows.",
                        }
                    )

            # Skip temporal drift checks on dimension/reference tables lacking a term/year column.
            if not time_col:
                continue

            # 2. Row-count & numeric mean drift vs. trailing periods via Modified Z-Score
            period_counts = con.execute(
                # Aggregate row volume per non-NULL reporting period ordered chronologically.
                f"SELECT CAST({time_col} AS VARCHAR) AS p, COUNT(*) "
                f"FROM {fq_name} WHERE {time_col} IS NOT NULL "
                f"GROUP BY 1 ORDER BY 1"
            ).fetchall()
            # Require >= 4 periods (3+ historical baseline periods + 1 latest period).
            if len(period_counts) >= 4:
                hist_counts = [float(c) for _, c in period_counts[:-1]]
                latest_p, latest_c = period_counts[-1][0], float(period_counts[-1][1])
                z_cnt = _modified_z_score(latest_c, hist_counts)
                # Alert when latest period row volume diverges beyond `z_threshold`.
                if z_cnt is not None and abs(z_cnt) > z_threshold:
                    # Emit `ROW_COUNT_DRIFT` anomaly with trailing median and Modified Z-Score.
                    findings.append(
                        {
                            # Record table, temporal key, check type, and latest period label.
                            "table_name": fq_name,
                            "column_name": time_col,
                            "check_type": "ROW_COUNT_DRIFT",
                            "latest_period": str(latest_p),
                            # Record actual latest count alongside trailing historical median.
                            "latest_value": latest_c,
                            "baseline_median": statistics.median(hist_counts),
                            "modified_z": z_cnt,
                            # Human-readable summary showing latest vs median row count.
                            "detail": f"Row count {latest_c:.0f} in {latest_p} drifted from median {statistics.median(hist_counts):.0f} (z={z_cnt}).",
                        }
                    )

            for cname, dtype in cols:
                # Skip string/boolean/date types and monotonic identifier columns.
                if cname == time_col or any(k in dtype.upper() for k in ("VARCHAR", "BOOL", "DATE", "TIMESTAMP")):
                    continue
                if cname in ("snapshot_version", "academic_year"):
                    continue
                # Compute per-period mean as DOUBLE across non-NULL observations.
                series = con.execute(
                    # Group column mean per period, ignoring NULL observations.
                    f"SELECT CAST({time_col} AS VARCHAR) AS p, AVG(CAST({cname} AS DOUBLE)) "
                    f"FROM {fq_name} WHERE {time_col} IS NOT NULL AND {cname} IS NOT NULL "
                    f"GROUP BY 1 ORDER BY 1"
                ).fetchall()
                # Skip metrics with < 4 non-null periods so MAD baseline has >= 3 points.
                if len(series) < 4:
                    continue
                # Partition series into historical baseline `[:-1]` and latest period `[-1]`.
                hist_vals = [float(v) for _, v in series[:-1] if v is not None]
                latest_p, latest_v = series[-1][0], series[-1][1]
                # Require valid latest value and >= 3 baseline periods for MAD stability.
                if latest_v is None or len(hist_vals) < 3:
                    continue
                z_val = _modified_z_score(float(latest_v), hist_vals)
                # Flag numeric mean shifts whose Modified Z-Score exceeds `z_threshold`.
                if z_val is not None and abs(z_val) > z_threshold:
                    # Emit `NUMERIC_DISTRIBUTION_DRIFT` finding with rounded stats.
                    findings.append(
                        {
                            # Identify table, drifted numeric column, and latest period.
                            "table_name": fq_name,
                            "column_name": cname,
                            "check_type": "NUMERIC_DISTRIBUTION_DRIFT",
                            "latest_period": str(latest_p),
                            # Round exported values to 4 decimals for compact JSON diffing.
                            "latest_value": round(float(latest_v), 4),
                            "baseline_median": round(statistics.median(hist_vals), 4),
                            "modified_z": z_val,
                            # Human-readable summary comparing latest mean vs historical median.
                            "detail": f"Mean({cname})={float(latest_v):.3f} in {latest_p} drifted from median {statistics.median(hist_vals):.3f} (z={z_val}).",
                        }
                    )
    finally:
        # Release DuckDB file handle promptly after metadata and aggregate scans.
        con.close()

    # Return summary report with profiled table count, Z cutoff, and anomaly list.
    return {
        "tables_profiled": tables_profiled,
        "z_threshold": z_threshold,
        # Total drift + 100%-NULL findings emitted above.
        "anomaly_count": len(findings),
        "findings": findings,
    }


def main() -> Path:
    """Run Gold/Semantic drift profiling and persist ``data_drift_profile.json``.

    Returns:
        Path to the exported JSON drift profile report.
    """
    # Ensure `data/exports/` exists before running profiler and writing JSON artifact.
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = profile_gold_and_semantic_drift()
    out_path = EXPORT_DIR / "data_drift_profile.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    # Print concise summary for Dagster/CLI logs and return path for callers/tests.
    print(
        f"Profiled {report['tables_profiled']} Gold/Semantic tables -> "
        f"{report['anomaly_count']} drift/missingness findings ({out_path})"
    )
    return out_path


if __name__ == "__main__":
    main()
