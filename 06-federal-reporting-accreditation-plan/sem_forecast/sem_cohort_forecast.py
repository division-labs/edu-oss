"""5-Year Strategic Enrollment Management (SEM) Cohort-Survival & Net Tuition Revenue Forecast."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import TypedDict

from eduoss.core.clients import connect_duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
DUCKDB_PATH = Path(os.getenv("DUCKDB_PATH", str(REPO_ROOT / "data" / "university_lakehouse.duckdb")))
EXPORT_DIR = REPO_ROOT / "data" / "exports"


class ForecastYearRow(TypedDict):
    """Single projected fiscal/academic year under a named SEM scenario."""

    scenario: str
    academic_year: int
    projected_headcount: int
    projected_retention_pct: float
    projected_grad_6yr_pct: float
    projected_gross_tuition_usd: float
    projected_unfunded_discount_usd: float
    projected_endowed_aid_usd: float
    projected_net_tuition_usd: float


def load_baseline_anchors(duckdb_path: Path = DUCKDB_PATH) -> dict[str, float]:
    """Read latest official census headcount, retention, and NTR anchors from Gold marts."""
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        hc_row = con.execute(
            "SELECT COALESCE(SUM(unduplicated_headcount), 0) "
            "FROM main_gold.mart_census_control_totals "
            "WHERE snapshot_type = 'census' "
            "  AND term_code = (SELECT MAX(term_code) FROM main_gold.mart_census_control_totals WHERE snapshot_type = 'census')"
        ).fetchone()
        ret_row = con.execute(
            "SELECT COALESCE(AVG(retention_rate_pct), 78.0) FROM main_gold.mart_ipeds_retention "
            "WHERE retention_rate_pct IS NOT NULL"
        ).fetchone()
        ntr_row = con.execute(
            "SELECT COALESCE(SUM(gross_tuition_fees), 0), "
            "COALESCE(SUM(unfunded_institutional_discount), 0), "
            "COALESCE(SUM(endowed_aid_offset), 0), "
            "MAX(academic_year) "
            "FROM main_gold.mart_net_tuition_aid "
            "WHERE academic_year = (SELECT MAX(academic_year) FROM main_gold.mart_net_tuition_aid)"
        ).fetchone()
    finally:
        con.close()

    base_hc = float(hc_row[0]) if hc_row and hc_row[0] else 10000.0
    base_ret = float(ret_row[0]) if ret_row and ret_row[0] else 78.0
    gross = float(ntr_row[0]) if ntr_row and ntr_row[0] else 120_000_000.0
    disc = float(ntr_row[1]) if ntr_row and ntr_row[1] else 4_500_000.0
    endow = float(ntr_row[2]) if ntr_row and ntr_row[2] else 500_000.0
    latest_ay = float(ntr_row[3]) if ntr_row and ntr_row[3] is not None else 2025.0
    return {
        "base_headcount": base_hc,
        "base_retention_pct": base_ret,
        "tuition_per_student": gross / max(base_hc, 1.0),
        "discount_rate": disc / max(gross, 1.0),
        "endowed_aid_usd": endow,
        "latest_academic_year": latest_ay,
    }


def project_5yr_sem(
    anchors: dict[str, float],
    start_year: int | None = None,
) -> list[ForecastYearRow]:
    """Generate 5-year retention-coupled cohort-survival and NTR projections for Baseline, Target, and Downside."""
    resolved_start = (
        int(start_year)
        if start_year is not None
        else int(anchors.get("latest_academic_year", 2025.0)) + 1
    )
    for key in ("base_headcount", "base_retention_pct", "tuition_per_student", "discount_rate", "endowed_aid_usd"):
        val = float(anchors[key])
        if not math.isfinite(val) or val < 0.0:
            raise ValueError(f"SEM anchor {key!r} must be finite and non-negative (got {val!r}).")
    if anchors["base_retention_pct"] > 100.0:
        raise ValueError(f"base_retention_pct must be <= 100.0 (got {anchors['base_retention_pct']!r}).")
    if anchors["discount_rate"] > 1.0:
        raise ValueError(f"discount_rate must be <= 1.0 (got {anchors['discount_rate']!r}).")

    scenarios = {
        "Baseline": {"hc_growth": 0.005, "ret_delta": 0.3, "grad_base": 62.0, "tuition_infl": 0.025, "disc_shift": 0.002},
        "Target": {"hc_growth": 0.022, "ret_delta": 1.1, "grad_base": 65.5, "tuition_infl": 0.030, "disc_shift": -0.003},
        "Downside": {"hc_growth": -0.020, "ret_delta": -0.6, "grad_base": 59.0, "tuition_infl": 0.015, "disc_shift": 0.008},
    }
    rows: list[ForecastYearRow] = []
    for name, params in scenarios.items():
        hc = anchors["base_headcount"]
        ret = anchors["base_retention_pct"]
        tuition_rate = anchors["tuition_per_student"]
        disc_rate = anchors["discount_rate"]
        endow = anchors["endowed_aid_usd"]
        for offset in range(5):
            yr = resolved_start + offset
            prev_ret = max(ret, 1.0)
            ret = min(95.0, max(50.0, ret + params["ret_delta"]))
            # Couple continuing-cohort retention ratio into headcount alongside new-cohort growth.
            hc = hc * (1.0 + params["hc_growth"]) * (ret / prev_ret)
            grad_6yr = min(90.0, params["grad_base"] + offset * (params["ret_delta"] * 0.7))
            tuition_rate = tuition_rate * (1.0 + params["tuition_infl"])
            disc_rate = min(0.55, max(0.01, disc_rate + params["disc_shift"]))
            gross = hc * tuition_rate
            unfunded_disc = gross * disc_rate
            net_ntr = gross - unfunded_disc
            rows.append(
                {
                    "scenario": name,
                    "academic_year": yr,
                    "projected_headcount": round(hc),
                    "projected_retention_pct": round(ret, 2),
                    "projected_grad_6yr_pct": round(grad_6yr, 2),
                    "projected_gross_tuition_usd": round(gross, 2),
                    "projected_unfunded_discount_usd": round(unfunded_disc, 2),
                    "projected_endowed_aid_usd": round(endow * (1.02**offset), 2),
                    "projected_net_tuition_usd": round(net_ntr, 2),
                }
            )
    return rows


def main() -> Path:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    anchors = load_baseline_anchors()
    forecast = project_5yr_sem(anchors)
    out = EXPORT_DIR / "sem_5yr_forecast.json"
    out.write_text(json.dumps({"anchors": anchors, "forecast": forecast}, indent=2), encoding="utf-8")
    print(f"Generated 5-year SEM forecast ({len(forecast)} rows) -> {out}")
    return out


if __name__ == "__main__":
    main()
