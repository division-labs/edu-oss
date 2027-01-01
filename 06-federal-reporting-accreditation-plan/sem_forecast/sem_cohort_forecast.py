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
    """Read latest official census headcount, retention, and NTR anchors from Gold marts.

    Args:
        duckdb_path: Path to ``university_lakehouse.duckdb``.

    Returns:
        Dictionary of baseline numeric anchors (``base_headcount``,
        ``base_retention_pct``, ``tuition_per_student``, ``discount_rate``,
        ``endowed_aid_usd``).
    """
    # Query latest official census headcount, FTFT retention, and NTR baseline anchors.
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        # Sum latest official census headcount across campuses.
        hc_row = con.execute(
            "SELECT COALESCE(SUM(unduplicated_headcount), 0) "
            "FROM main_gold.mart_census_control_totals "
            "WHERE snapshot_type = 'census' "
            "  AND term_code = (SELECT MAX(term_code) FROM main_gold.mart_census_control_totals WHERE snapshot_type = 'census')"
        # Fetch single aggregated financial baseline tuple before closing DB.
        ).fetchone()
        # Average non-NULL IPEDS FTFT retention rate across available entry cohorts.
        ret_row = con.execute(
            "SELECT COALESCE(AVG(retention_rate_pct), 78.0) FROM main_gold.mart_ipeds_retention "
            "WHERE retention_rate_pct IS NOT NULL"
        ).fetchone()
        # Sum latest academic year's gross tuition, unfunded discount, and endowed aid.
        ntr_row = con.execute(
            "SELECT COALESCE(SUM(gross_tuition_fees), 0), "
            "COALESCE(SUM(unfunded_institutional_discount), 0), "
            # Also retrieve endowed aid offset and anchor academic year dynamically.
            "COALESCE(SUM(endowed_aid_offset), 0), "
            "MAX(academic_year) "
            "FROM main_gold.mart_net_tuition_aid "
            "WHERE academic_year = (SELECT MAX(academic_year) FROM main_gold.mart_net_tuition_aid)"
        ).fetchone()
    finally:
        con.close()

    # Apply conservative fallbacks when mart rows are empty; normalize per-student tuition & discount rate.
    base_hc = float(hc_row[0]) if hc_row and hc_row[0] else 10000.0
    base_ret = float(ret_row[0]) if ret_row and ret_row[0] else 78.0
    gross = float(ntr_row[0]) if ntr_row and ntr_row[0] else 120_000_000.0
    disc = float(ntr_row[1]) if ntr_row and ntr_row[1] else 4_500_000.0
    # Default endowed aid anchor to $500k and academic year to 2025 when NTR mart has zero rows.
    endow = float(ntr_row[2]) if ntr_row and ntr_row[2] else 500_000.0
    latest_ay = float(ntr_row[3]) if ntr_row and ntr_row[3] is not None else 2025.0
    # Assemble normalized baseline dictionary for multi-year SEM cohort projections.
    return {
        "base_headcount": base_hc,
        "base_retention_pct": base_ret,
        # Guard denominators with `max(..., 1.0)` against zero headcount or gross tuition.
        "tuition_per_student": gross / max(base_hc, 1.0),
        "discount_rate": disc / max(gross, 1.0),
        # Propagate endowed aid offset and dynamic baseline academic year.
        "endowed_aid_usd": endow,
        "latest_academic_year": latest_ay,
    }


def project_5yr_sem(
    anchors: dict[str, float],
    start_year: int | None = None,
) -> list[ForecastYearRow]:
    """Generate 5-year cohort-survival and NTR projections for Baseline, Target, and Downside.

    Args:
        anchors: Baseline numeric anchors from ``load_baseline_anchors``.
        start_year: First academic year of the 5-year projection horizon.

    Returns:
        List of 15 ``ForecastYearRow`` records (3 scenarios × 5 years).
    """
    resolved_start = (
        int(start_year)
        if start_year is not None
        else int(anchors.get("latest_academic_year", 2025.0)) + 1
    )
    # Enforce finiteness and physical domain bounds on baseline SEM anchors before projecting.
    for key in ("base_headcount", "base_retention_pct", "tuition_per_student", "discount_rate", "endowed_aid_usd"):
        val = float(anchors[key])
        if not math.isfinite(val) or val < 0.0:
            raise ValueError(f"SEM anchor {key!r} must be finite and non-negative (got {val!r}).")
    # Validate percentage retention and fractional discount bounds.
    if anchors["base_retention_pct"] > 100.0:
        raise ValueError(f"base_retention_pct must be <= 100.0 (got {anchors['base_retention_pct']!r}).")
    if anchors["discount_rate"] > 1.0:
        raise ValueError(f"discount_rate must be <= 1.0 (got {anchors['discount_rate']!r}).")

    # Define Baseline, Target, and Downside annual enrollment/tuition/discount drivers.
    scenarios = {
        "Baseline": {"hc_growth": 0.005, "ret_delta": 0.3, "grad_base": 62.0, "tuition_infl": 0.025, "disc_shift": 0.002},
        "Target": {"hc_growth": 0.022, "ret_delta": 1.1, "grad_base": 65.5, "tuition_infl": 0.030, "disc_shift": -0.003},
        "Downside": {"hc_growth": -0.020, "ret_delta": -0.6, "grad_base": 59.0, "tuition_infl": 0.015, "disc_shift": 0.008},
    }
    # Accumulate 15 annual scenario rows (3 scenarios × 5 academic years).
    rows: list[ForecastYearRow] = []
    for name, params in scenarios.items():
        # Initialize mutable scenario state from shared baseline anchors.
        hc = anchors["base_headcount"]
        ret = anchors["base_retention_pct"]
        # Track compounding per-student tuition, discount rate, and base endowed aid.
        tuition_rate = anchors["tuition_per_student"]
        disc_rate = anchors["discount_rate"]
        endow = anchors["endowed_aid_usd"]
        for offset in range(5):
            # Step headcount, clamped retention/grad rates, tuition inflation, and discount shift.
            yr = resolved_start + offset
            prev_ret = max(ret, 1.0)
            ret = min(95.0, max(50.0, ret + params["ret_delta"]))
            # Couple continuing-cohort retention ratio into headcount alongside new-cohort growth.
            hc = hc * (1.0 + params["hc_growth"]) * (ret / prev_ret)
            grad_6yr = min(90.0, params["grad_base"] + offset * (params["ret_delta"] * 0.7))
            # Compound tuition rate and bound discount rate within [1%, 55%].
            tuition_rate = tuition_rate * (1.0 + params["tuition_infl"])
            disc_rate = min(0.55, max(0.01, disc_rate + params["disc_shift"]))
            gross = hc * tuition_rate
            # Derive unfunded tuition discount and net tuition revenue.
            unfunded_disc = gross * disc_rate
            net_ntr = gross - unfunded_disc
            # Append rounded forecast row keeping endowed aid separate from unfunded discount.
            rows.append(
                {
                    "scenario": name,
                    "academic_year": yr,
                    # Round projected headcount to integer and rates to 2 decimals.
                    "projected_headcount": round(hc),
                    "projected_retention_pct": round(ret, 2),
                    # Rounded 6-year graduation rate and gross/discount/endowed/net USD figures.
                    "projected_grad_6yr_pct": round(grad_6yr, 2),
                    "projected_gross_tuition_usd": round(gross, 2),
                    "projected_unfunded_discount_usd": round(unfunded_disc, 2),
                    # Grow endowed scholarship offset by 2% per year independently of NTR.
                    "projected_endowed_aid_usd": round(endow * (1.02**offset), 2),
                    "projected_net_tuition_usd": round(net_ntr, 2),
                }
            )
    return rows


def main() -> Path:
    """Write the 5-year SEM scenario forecast JSON to ``data/exports/sem_5yr_forecast.json``.

    Returns:
        Path to the generated forecast JSON file.
    """
    # Ensure export directory exists, compute 3x5 scenario table, and write JSON artifact.
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    anchors = load_baseline_anchors()
    forecast = project_5yr_sem(anchors)
    # Persist combined anchors + 15-row forecast table to JSON.
    out = EXPORT_DIR / "sem_5yr_forecast.json"
    out.write_text(json.dumps({"anchors": anchors, "forecast": forecast}, indent=2), encoding="utf-8")
    print(f"Generated 5-year SEM forecast ({len(forecast)} rows) -> {out}")
    return out


if __name__ == "__main__":
    main()
