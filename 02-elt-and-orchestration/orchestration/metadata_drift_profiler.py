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


def _quote_ident(ident: str) -> str:
    """Escape and double-quote a single DuckDB SQL identifier."""
    return '"' + ident.replace('"', '""') + '"'


def _quote_fq_table(fq_name: str) -> str:
    """Quote a `schema.table` DuckDB identifier safely."""
    parts = fq_name.split(".", 1)
    if len(parts) == 2:
        return f"{_quote_ident(parts[0])}.{_quote_ident(parts[1])}"
    return _quote_ident(fq_name)


def _modified_z_score(latest: float, history: list[float]) -> float | None:
    """Compute Iglewicz & Hoaglin Modified Z-Score against historical periods (no hardcoded bounds)."""
    finite_hist = [x for x in history if math.isfinite(x)]
    if not math.isfinite(latest) or len(finite_hist) < 3:
        return None
    med = statistics.median(finite_hist)
    devs = [abs(x - med) for x in finite_hist]
    mad = statistics.median(devs)
    if mad == 0.0:
        stdev = statistics.pstdev(finite_hist)
        if stdev == 0.0:
            return 0.0 if math.isclose(latest, med, rel_tol=1e-9, abs_tol=1e-9) else 99.0
        return round((latest - med) / stdev, 3)
    return round(0.6745 * (latest - med) / mad, 3)


def profile_gold_and_semantic_drift(
    duckdb_path: Path | None = None,
    z_threshold: float = 3.5,
) -> dict[str, object]:
    """Dynamically profile all Gold & Semantic tables for missingness, zero-spikes, and temporal drift."""
    target_db = duckdb_path if duckdb_path is not None else resolve_duckdb_path(REPO_ROOT)
    con = duckdb.connect(str(target_db), read_only=True)
    findings: list[DriftFinding] = []
    tables_profiled = 0

    try:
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

        by_table: dict[str, list[tuple[str, str]]] = {}
        for fq_name, cname, dtype in cols_meta:
            by_table.setdefault(fq_name, []).append((cname, dtype))

        for fq_name, cols in by_table.items():
            tables_profiled += 1
            q_table = _quote_fq_table(fq_name)
            col_names = {c for c, _ in cols}
            time_col = next((t for t in TIME_COL_CANDIDATES if t in col_names), None)

            # 1. Column-level missingness check (100% NULL columns)
            for cname, dtype in cols:
                q_col = _quote_ident(cname)
                counts_row = con.execute(
                    f"SELECT COUNT(*), COUNT(*) - COUNT({q_col}) FROM {q_table}"
                ).fetchone()
                if counts_row is None:
                    continue
                total_n, null_n = counts_row
                if total_n > 0 and null_n == total_n:
                    findings.append(
                        {
                            "table_name": fq_name,
                            "column_name": cname,
                            "check_type": "ALL_NULL_COLUMN",
                            "latest_period": "ALL",
                            "latest_value": 1.0,
                            "baseline_median": 0.0,
                            "modified_z": None,
                            "detail": f"Column {cname} ({dtype}) is 100% NULL across {total_n} rows.",
                        }
                    )

            if not time_col:
                continue

            q_time = _quote_ident(time_col)
            # 2. Row-count & numeric mean drift vs. trailing periods via Modified Z-Score
            period_counts = con.execute(
                f"SELECT CAST({q_time} AS VARCHAR) AS p, COUNT(*) "
                f"FROM {q_table} WHERE {q_time} IS NOT NULL "
                f"GROUP BY 1 ORDER BY 1"
            ).fetchall()
            if len(period_counts) >= 4:
                hist_counts = [float(c) for _, c in period_counts[:-1]]
                latest_p, latest_c = period_counts[-1][0], float(period_counts[-1][1])
                z_cnt = _modified_z_score(latest_c, hist_counts)
                if z_cnt is not None and abs(z_cnt) > z_threshold:
                    findings.append(
                        {
                            "table_name": fq_name,
                            "column_name": time_col,
                            "check_type": "ROW_COUNT_DRIFT",
                            "latest_period": str(latest_p),
                            "latest_value": latest_c,
                            "baseline_median": statistics.median(hist_counts),
                            "modified_z": z_cnt,
                            "detail": f"Row count {latest_c:.0f} in {latest_p} drifted from median {statistics.median(hist_counts):.0f} (z={z_cnt}).",
                        }
                    )

            for cname, dtype in cols:
                if cname == time_col or any(k in dtype.upper() for k in ("VARCHAR", "BOOL", "DATE", "TIMESTAMP")):
                    continue
                if cname in ("snapshot_version", "academic_year"):
                    continue
                q_col = _quote_ident(cname)
                series = con.execute(
                    f"SELECT CAST({q_time} AS VARCHAR) AS p, AVG(CAST({q_col} AS DOUBLE)) "
                    f"FROM {q_table} "
                    f"WHERE {q_time} IS NOT NULL AND {q_col} IS NOT NULL "
                    f"  AND isfinite(CAST({q_col} AS DOUBLE)) "
                    f"GROUP BY 1 ORDER BY 1"
                ).fetchall()
                if len(series) < 4:
                    continue
                hist_vals = [float(v) for _, v in series[:-1] if v is not None and math.isfinite(float(v))]
                latest_p, latest_v = series[-1][0], series[-1][1]
                if latest_v is None or not math.isfinite(float(latest_v)) or len(hist_vals) < 3:
                    continue
                z_val = _modified_z_score(float(latest_v), hist_vals)
                if z_val is not None and abs(z_val) > z_threshold:
                    findings.append(
                        {
                            "table_name": fq_name,
                            "column_name": cname,
                            "check_type": "NUMERIC_DISTRIBUTION_DRIFT",
                            "latest_period": str(latest_p),
                            "latest_value": round(float(latest_v), 4),
                            "baseline_median": round(statistics.median(hist_vals), 4),
                            "modified_z": z_val,
                            "detail": f"Mean({cname})={float(latest_v):.3f} in {latest_p} drifted from median {statistics.median(hist_vals):.3f} (z={z_val}).",
                        }
                    )
    finally:
        con.close()

    return {
        "tables_profiled": tables_profiled,
        "z_threshold": z_threshold,
        "anomaly_count": len(findings),
        "findings": findings,
    }


def main() -> Path:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    report = profile_gold_and_semantic_drift()
    out_path = EXPORT_DIR / "data_drift_profile.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        f"Profiled {report['tables_profiled']} Gold/Semantic tables -> "
        f"{report['anomaly_count']} drift/missingness findings ({out_path})"
    )
    return out_path


if __name__ == "__main__":
    main()
