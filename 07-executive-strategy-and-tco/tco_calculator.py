#!/usr/bin/env python3
"""Higher-Education 5-Year TCO Scenario Calculator (EduOSS + Local AI vs. Commercial SaaS).

Models constant-dollar cash flows and OMB Circular A-94 Present Value of Costs (PVC)
tailored to higher-education budgeting realities:
  - Carnegie tier / team-size presets (Small College, Regional/R2, Brownfield, R1/System)
  - Already-owned campus or state-system master agreement exclusions (e.g., Power BI A5, ServiceNow)
  - Color-of-money separation (Year-1 one-time capital/grants vs. recurring E&G base budget)
  - Public (GASB 96 SBITA) vs. Private (FASB ASC 350-40) accounting treatment
  - Institutional fringe/pension rates, EDU consortium discounts, and renewal escalators
  - Campus-wide occasional BI viewer expansion (Deans, Chairs, Advisors)
  - Non-additive compliance staff capacity reclaim reported separately from hard budget savings

Zero third-party dependencies — runs with Python 3.11+ standard library.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import sys
from typing import Literal

InstitutionType = Literal["public", "private"]
OutputFormat = Literal["text", "markdown", "json"]

VALID_SAAS_TOWERS: tuple[str, ...] = (
    "compute",
    "dr_storage",
    "ingestion",
    "orchestration",
    "catalog",
    "bi",
    "itsm",
    "ai",
)

TOWER_LABELS: dict[str, str] = {
    "compute": "Compute & Storage Infrastructure",
    "dr_storage": "Off-Site WORM DR & Backup Storage",
    "ingestion": "Ingestion / CDC Connectors",
    "orchestration": "Transformation & Orchestration",
    "catalog": "Data Catalog & Governance",
    "bi": "BI & Visualization Licensing",
    "itsm": "ITSM / Knowledge Base / PM",
    "ai": "AI Hardware / Assistants",
}

SOFTWARE_SBITA_TOWERS: tuple[str, ...] = (
    "compute",
    "ingestion",
    "orchestration",
    "catalog",
    "bi",
    "itsm",
    "ai",
)


@dataclass(frozen=True)
class ScenarioConfig:
    """Parameterized higher-education TCO scenario configuration."""

    profile_name: str
    label: str
    institution_type: InstitutionType
    fall_headcount: int
    ir_team_fte: float
    horizon_years: int = 5
    real_discount_rate: float = 0.03

    # Commercial SaaS annual Year-1 list/quoted rates (constant FY dollars)
    saas_compute_annual: float = 65_000.0
    saas_dr_storage_annual: float = 3_000.0
    saas_ingestion_annual: float = 36_000.0
    saas_orchestration_annual: float = 48_000.0
    saas_catalog_annual: float = 90_000.0
    saas_bi_annual: float = 70_000.0
    saas_itsm_annual: float = 42_000.0
    saas_ai_annual: float = 9_000.0
    saas_si_year1: float = 55_000.0
    saas_training_annual: float = 3_000.0

    # Higher-ed procurement & contract mechanics (constant FY real dollars)
    already_owned_saas_towers: tuple[str, ...] = ()
    saas_edu_discount_rate: float = 0.0
    # Real above-CPI annual SaaS renewal escalation (e.g., 0.035 ~= 6%-6.5% nominal minus CPI)
    saas_annual_escalator: float = 0.0
    saas_extra_viewers: int = 0
    saas_viewer_annual_cost: float = 400.0

    # EduOSS + Local AI non-labor costs
    oss_vm_annual: float = 12_000.0
    oss_dr_storage_annual: float = 3_000.0
    oss_ai_hardware_year1: float = 7_000.0
    oss_y1_contractor: float = 0.0
    oss_training_annual: float = 5_000.0
    oss_contingency_rate: float = 0.10
    oss_one_time_grant_offset: float = 0.0

    # Optional enrollment trajectory (e.g., -0.03 for -3%/yr decline -> Year 1 vs. Year N $/student)
    annual_enrollment_change: float = 0.0

    # Higher-ed staffing & fringe benefits (constant real dollars; 0.0 real growth => tracks CPI)
    fringe_rate: float = 0.32
    labor_real_growth_rate: float = 0.0
    oss_eng_fte: float = 1.5
    oss_eng_base_salary: float = 140_000.0 / 1.32
    saas_admin_fte: float = 1.0
    saas_admin_base_salary: float = 125_000.0 / 1.32
    central_it_oss_fte: float = 0.15
    central_it_saas_fte: float = 0.05
    central_it_base_salary: float = 125_000.0 / 1.32

    # Stress-test / sensitivity parameters (OMB Circular A-94, applied incrementally)
    stress_edu_discount_rate: float = 0.20
    stress_extra_oss_eng_fte: float = 0.5
    high_growth_saas_escalator: float = 0.035
    high_growth_extra_viewers: int = 45

    # Non-additive capacity reinvestment (reported separately, never added to hard savings)
    reclaimed_compliance_fte: float = 1.2
    analyst_base_salary: float = 125_000.0 / 1.32

    def validate(self) -> None:
        """Validate domain constraints and parameter ranges.

        Raises:
            ValueError: If any rate, horizon, tower key, or numeric field is out of bounds.
        """
        # Guard accounting sector and multi-year analysis horizon bounds
        if self.institution_type not in ("public", "private"):
            raise ValueError(f"institution_type must be 'public' or 'private', got {self.institution_type!r}")
        if self.horizon_years < 1 or self.horizon_years > 15:
            # Continue validate step
            raise ValueError(f"horizon_years must be between 1 and 15, got {self.horizon_years}")
        # Enforce OMB A-94 discount rate and institutional fringe ceilings
        if not (0.0 <= self.real_discount_rate <= 0.25):
            raise ValueError(f"real_discount_rate must be in [0.0, 0.25], got {self.real_discount_rate}")
        if not (0.0 <= self.fringe_rate <= 0.75):
            # Continue validate step
            raise ValueError(f"fringe_rate must be in [0.0, 0.75], got {self.fringe_rate}")
        # Validate SaaS discount and real annual escalation bounds
        if not (0.0 <= self.saas_edu_discount_rate <= 0.90):
            raise ValueError(
                f"saas_edu_discount_rate must be in [0.0, 0.90], got {self.saas_edu_discount_rate}"
            # Continue validate step
            )
        if not (0.0 <= self.saas_annual_escalator <= 0.30):
            raise ValueError(
                # Continue validate step
                f"saas_annual_escalator must be in [0.0, 0.30], got {self.saas_annual_escalator}"
            )
        # Validate OSS contingency, enrollment change, and real labor growth bounds
        if not (0.0 <= self.oss_contingency_rate <= 0.50):
            raise ValueError(
                f"oss_contingency_rate must be in [0.0, 0.50], got {self.oss_contingency_rate}"
            # Continue validate step
            )
        if not (-0.25 <= self.annual_enrollment_change <= 0.25):
            raise ValueError(
                # Continue validate step
                f"annual_enrollment_change must be in [-0.25, 0.25], got {self.annual_enrollment_change}"
            )
        if not (-0.05 <= self.labor_real_growth_rate <= 0.15):
            # Continue validate step
            raise ValueError(
                f"labor_real_growth_rate must be in [-0.05, 0.15], got {self.labor_real_growth_rate}"
            )
        # Reject unrecognized already-owned tower keys early
        invalid_towers = [t for t in self.already_owned_saas_towers if t not in VALID_SAAS_TOWERS]
        if invalid_towers:
            raise ValueError(
                # Continue validate step
                f"Unknown already-owned SaaS tower(s): {invalid_towers}. Valid: {VALID_SAAS_TOWERS}"
            )
        # Enumerate every cost, headcount, and FTE field that must be >= 0
        non_negative_fields = (
            "fall_headcount",
            "ir_team_fte",
            # Continue validate step
            "saas_compute_annual",
            "saas_dr_storage_annual",
            # SaaS ELT, governance, BI, ITSM, AI, and implementation towers
            "saas_ingestion_annual",
            "saas_orchestration_annual",
            "saas_catalog_annual",
            # Continue validate step
            "saas_bi_annual",
            # Remaining SaaS operating and viewer parameters
            "saas_itsm_annual",
            "saas_ai_annual",
            "saas_si_year1",
            # Continue validate step
            "saas_training_annual",
            # OSS infrastructure, CapEx, contractor, and grant parameters
            "saas_extra_viewers",
            "saas_viewer_annual_cost",
            "oss_vm_annual",
            # Continue validate step
            "oss_dr_storage_annual",
            # OSS staffing, Central IT, and non-additive capacity parameters
            "oss_ai_hardware_year1",
            "oss_y1_contractor",
            "oss_training_annual",
            # Continue validate step
            "oss_one_time_grant_offset",
            # Loaded FTE counts and base salary inputs
            "oss_eng_fte",
            "oss_eng_base_salary",
            "saas_admin_fte",
            # Continue validate step
            "saas_admin_base_salary",
            # Shared IT and analyst reclaim inputs
            "central_it_oss_fte",
            "central_it_saas_fte",
            "central_it_base_salary",
            # Continue validate step
            "reclaimed_compliance_fte",
            "analyst_base_salary",
        )
        # Verify each numeric field is non-negative
        for field_name in non_negative_fields:
            if float(getattr(self, field_name)) < 0.0:
                raise ValueError(f"{field_name} must be non-negative")


@dataclass(frozen=True)
class YearlyCashFlow:
    """Single fiscal year cash-flow row."""

    year: int
    saas_cost: float
    oss_cost: float
    annual_savings: float
    cumulative_savings: float


@dataclass(frozen=True)
class TowerRow:
    """Multi-year TBM cost tower comparison row."""

    key: str
    label: str
    saas_total: float
    oss_total: float
    delta: float
    note: str


@dataclass(frozen=True)
class SensitivityRow:
    """OMB Circular A-94 sensitivity scenario summary."""

    name: str
    saas_total: float
    oss_total: float
    hard_savings: float
    hard_savings_pct: float
    pvc_savings: float
    pvc_savings_pct: float


@dataclass(frozen=True)
class ScenarioResult:
    """Complete computed output for a higher-education TCO scenario."""

    config: ScenarioConfig
    towers: tuple[TowerRow, ...]
    cash_flows: tuple[YearlyCashFlow, ...]
    saas_total: float
    oss_total: float
    hard_savings: float
    hard_savings_pct: float
    saas_pvc: float
    oss_pvc: float
    pvc_savings: float
    pvc_savings_pct: float
    saas_one_time_year1: float
    oss_one_time_year1_gross: float
    oss_one_time_year1_net: float
    grant_unapplied: float
    saas_recurring_annual_yr1: float
    oss_recurring_annual: float
    recurring_eg_annual_savings_yr1: float
    saas_sbita_exposure_total: float
    saas_sbita_share_pct: float
    headcount_end: int
    saas_cost_per_student_yr1: float
    saas_cost_per_student_end: float
    oss_cost_per_student_yr1: float
    oss_cost_per_student_end: float
    accounting_standard: str
    break_even_year: int | None
    reclaimed_capacity_annual_value: float
    sensitivity: tuple[SensitivityRow, ...]


PRESETS: dict[str, ScenarioConfig] = {
    "small-college": ScenarioConfig(
        profile_name="small-college",
        label="Community College / Small Liberal Arts (~4.5k Headcount, 3-FTE IR)",
        institution_type="public",
        fall_headcount=4_500,
        ir_team_fte=3.0,
        saas_compute_annual=30_000.0,
        saas_dr_storage_annual=2_000.0,
        saas_ingestion_annual=15_000.0,
        saas_orchestration_annual=18_000.0,
        saas_catalog_annual=25_000.0,
        saas_bi_annual=28_000.0,
        saas_itsm_annual=18_000.0,
        saas_ai_annual=4_500.0,
        saas_si_year1=25_000.0,
        saas_training_annual=2_000.0,
        oss_vm_annual=7_200.0,
        oss_dr_storage_annual=2_000.0,
        oss_ai_hardware_year1=4_000.0,
        oss_training_annual=3_000.0,
        fringe_rate=0.30,
        oss_eng_fte=0.75,
        oss_eng_base_salary=115_000.0 / 1.30,
        saas_admin_fte=0.50,
        saas_admin_base_salary=105_000.0 / 1.30,
        central_it_oss_fte=0.20,
        central_it_saas_fte=0.05,
        central_it_base_salary=105_000.0 / 1.30,
        stress_edu_discount_rate=0.20,
        stress_extra_oss_eng_fte=0.25,
        high_growth_saas_escalator=0.035,
        high_growth_extra_viewers=20,
        reclaimed_compliance_fte=0.6,
        analyst_base_salary=105_000.0 / 1.30,
    ),
    "regional-r2": ScenarioConfig(
        profile_name="regional-r2",
        label="Regional / R2 Public University (~18k Headcount, 6-FTE IR)",
        institution_type="public",
        fall_headcount=18_000,
        ir_team_fte=6.0,
    ),
    "brownfield-campus": ScenarioConfig(
        profile_name="brownfield-campus",
        label="Regional / R2 Brownfield (Already Owns Campus BI & ITSM Master Contracts)",
        institution_type="public",
        fall_headcount=18_000,
        ir_team_fte=6.0,
        saas_si_year1=38_000.0,
        already_owned_saas_towers=("bi", "itsm"),
        high_growth_extra_viewers=0,
    ),
    "r1-system": ScenarioConfig(
        profile_name="r1-system",
        label="R1 University / Multi-Campus System (~42k Headcount, ~8-10 FTE IR incl. GAs)",
        institution_type="public",
        fall_headcount=42_000,
        ir_team_fte=9.0,
        saas_compute_annual=135_000.0,
        saas_dr_storage_annual=8_000.0,
        saas_ingestion_annual=65_000.0,
        saas_orchestration_annual=85_000.0,
        saas_catalog_annual=140_000.0,
        saas_bi_annual=120_000.0,
        saas_itsm_annual=75_000.0,
        saas_ai_annual=18_000.0,
        saas_si_year1=110_000.0,
        saas_training_annual=8_000.0,
        oss_vm_annual=36_000.0,
        oss_dr_storage_annual=8_000.0,
        oss_ai_hardware_year1=14_000.0,
        oss_training_annual=10_000.0,
        fringe_rate=0.36,
        oss_eng_fte=3.0,
        oss_eng_base_salary=155_000.0 / 1.36,
        saas_admin_fte=2.0,
        saas_admin_base_salary=135_000.0 / 1.36,
        central_it_oss_fte=0.35,
        central_it_saas_fte=0.15,
        central_it_base_salary=135_000.0 / 1.36,
        stress_edu_discount_rate=0.20,
        stress_extra_oss_eng_fte=1.0,
        high_growth_saas_escalator=0.035,
        high_growth_extra_viewers=150,
        reclaimed_compliance_fte=2.5,
        analyst_base_salary=135_000.0 / 1.36,
    ),
}


def present_value(cash_flows: list[float], discount_rate: float) -> float:
    """Compute OMB Circular A-94 Present Value of Costs: sum(CF_t / (1 + r)^t).

    Args:
        cash_flows: Ordered annual cash outflows starting at Year 1.
        discount_rate: Real OMB Circular A-94 discount rate (e.g., 0.03).

    Returns:
        Discounted present value across all horizon years.
    """
    return sum(cf / ((1.0 + discount_rate) ** year) for year, cf in enumerate(cash_flows, start=1))


def _saas_tower_base_annual(config: ScenarioConfig, tower: str) -> float:
    """Return raw Year-1 annual SaaS cost for a tower, zeroed if already owned on campus.

    Args:
        config: Active higher-education TCO scenario configuration.
        tower: Canonical SaaS tower key from ``VALID_SAAS_TOWERS``.

    Returns:
        Year-1 annual list/quoted SaaS spend, or ``0.0`` when excluded as already owned.
    """
    # Exclude towers already covered by non-cancelable campus or system master contracts
    if tower in config.already_owned_saas_towers:
        return 0.0
    # Resolve the matching annual SaaS rate for each cost tower
    mapping = {
        "compute": config.saas_compute_annual,
        "dr_storage": config.saas_dr_storage_annual,
        # Continue saas tower base annual step
        "ingestion": config.saas_ingestion_annual,
        "orchestration": config.saas_orchestration_annual,
        # Governance, BI, ITSM, and AI licensing rates
        "catalog": config.saas_catalog_annual,
        "bi": config.saas_bi_annual,
        "itsm": config.saas_itsm_annual,
        # Continue saas tower base annual step
        "ai": config.saas_ai_annual,
    }
    return mapping[tower]


def _evaluate_core(config: ScenarioConfig) -> tuple[
    tuple[TowerRow, ...],
    tuple[YearlyCashFlow, ...],
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    float,
    int | None,
]:
    """Compute tower totals, annual cash flows, PVCs, and color-of-money splits.

    Args:
        config: Validated higher-education TCO scenario configuration.

    Returns:
        Tuple containing tower rows, yearly cash flows, totals, PVCs, one-time vs.
        recurring splits, SBITA exposure, and break-even year.
    """
    # Validate inputs and compute fringe and EDU discount multipliers
    config.validate()
    years = config.horizon_years
    fringe_mult = 1.0 + config.fringe_rate
    # Continue evaluate core step
    edu_mult = 1.0 - config.saas_edu_discount_rate

    # Compute Year-1 loaded annual compensation for internal engineering and Central IT
    oss_eng_yr1 = config.oss_eng_fte * config.oss_eng_base_salary * fringe_mult
    saas_admin_yr1 = config.saas_admin_fte * config.saas_admin_base_salary * fringe_mult
    it_oss_yr1 = config.central_it_oss_fte * config.central_it_base_salary * fringe_mult
    # Continue evaluate core step
    it_saas_yr1 = config.central_it_saas_fte * config.central_it_base_salary * fringe_mult

    # Active Year-1 SaaS software/DW annual spend after EDU discount
    tower_saas_totals: dict[str, float] = {t: 0.0 for t in VALID_SAAS_TOWERS}
    saas_cash_flows: list[float] = []
    oss_cash_flows: list[float] = []

    # Separate OSS Year-1 one-time outlays (CapEx + optional hiring-lag contractor) from recurring OpEx
    oss_one_time_base = config.oss_ai_hardware_year1 + config.oss_y1_contractor
    oss_capex_contingency = oss_one_time_base * config.oss_contingency_rate
    oss_one_time_gross = oss_one_time_base + oss_capex_contingency
    # Apply Year-1 grant strictly against one-time outlays and track any unapplied remainder
    grant_applied = min(config.oss_one_time_grant_offset, oss_one_time_gross)
    grant_unapplied = max(0.0, config.oss_one_time_grant_offset - grant_applied)
    oss_one_time_net = oss_one_time_gross - grant_applied

    # Compute recurring non-labor OSS operating spend and contingency
    oss_non_labor_recurring = config.oss_vm_annual + config.oss_dr_storage_annual + config.oss_training_annual
    oss_recurring_contingency = oss_non_labor_recurring * config.oss_contingency_rate

    # Initialize Year-1/Year-N recurring trackers and multi-year labor accumulators
    saas_recurring_yr1 = 0.0
    saas_recurring_end = 0.0
    oss_recurring_yr1 = 0.0
    # Continue evaluate core step
    oss_recurring_end = 0.0
    # Accumulate total labor and SBITA subscription exposure over the horizon
    labor_saas_total = 0.0
    labor_oss_total = 0.0
    it_saas_total = 0.0
    # Continue evaluate core step
    it_oss_total = 0.0
    sbita_total = 0.0

    # Iterate through each fiscal year to build discounted cash flows
    for yr in range(1, years + 1):
        esc_mult = (1.0 + config.saas_annual_escalator) ** (yr - 1)
        labor_mult = (1.0 + config.labor_real_growth_rate) ** (yr - 1)

        # Escalate real labor costs if real above-CPI wage growth is configured
        yr_oss_eng = oss_eng_yr1 * labor_mult
        yr_saas_admin = saas_admin_yr1 * labor_mult
        yr_it_oss = it_oss_yr1 * labor_mult
        # Continue evaluate core step
        yr_it_saas = it_saas_yr1 * labor_mult

        # Accumulate multi-year labor totals for TBM tower reporting
        labor_oss_total += yr_oss_eng
        labor_saas_total += yr_saas_admin
        it_oss_total += yr_it_oss
        # Continue evaluate core step
        it_saas_total += yr_it_saas

        # Sum active commercial SaaS software towers and optional Year 2+ BI viewer expansion
        yr_saas_software = 0.0
        for tower in SOFTWARE_SBITA_TOWERS:
            base = _saas_tower_base_annual(config, tower)
            # Continue evaluate core step
            amt = base * edu_mult * esc_mult
            # Add occasional campus BI viewer seats only when BI is not already owned
            if tower == "bi" and yr >= 2 and "bi" not in config.already_owned_saas_towers:
                amt += config.saas_extra_viewers * config.saas_viewer_annual_cost
            tower_saas_totals[tower] += amt
            # Continue evaluate core step
            yr_saas_software += amt
            sbita_total += amt

        # Add off-site DR storage and assemble Year-t recurring E&G totals
        dr_saas = _saas_tower_base_annual(config, "dr_storage")
        tower_saas_totals["dr_storage"] += dr_saas
        yr_saas_recurring = yr_saas_software + dr_saas + yr_saas_admin + yr_it_saas + config.saas_training_annual
        # Continue evaluate core step
        yr_oss_recurring = oss_non_labor_recurring + oss_recurring_contingency + yr_oss_eng + yr_it_oss

        # Capture pure recurring endpoints so unit-cost metrics exclude Year-1 SI/CapEx
        if yr == 1:
            saas_recurring_yr1 = yr_saas_recurring
            oss_recurring_yr1 = yr_oss_recurring
        # Continue evaluate core step
        if yr == years:
            saas_recurring_end = yr_saas_recurring
            oss_recurring_end = yr_oss_recurring

        # Append total cash outflow including Year-1 one-time SI/CapEx outlays
        yr_saas_total = yr_saas_recurring + (config.saas_si_year1 if yr == 1 else 0.0)
        yr_oss_total = yr_oss_recurring + (oss_one_time_net if yr == 1 else 0.0)
        saas_cash_flows.append(yr_saas_total)
        # Continue evaluate core step
        oss_cash_flows.append(yr_oss_total)

    # Build annual cash-flow schedule and detect first cumulative break-even year
    yearly_rows: list[YearlyCashFlow] = []
    cum = 0.0
    break_even_year: int | None = None
    # Continue evaluate core step
    for idx, (s_cf, o_cf) in enumerate(zip(saas_cash_flows, oss_cash_flows, strict=True), start=1):
        diff = s_cf - o_cf
        cum += diff
        # Continue evaluate core step
        if break_even_year is None and cum >= 0.0:
            break_even_year = idx
        # Record fiscal year cash-flow summary row
        yearly_rows.append(
            YearlyCashFlow(
                year=idx,
                # Continue evaluate core step
                saas_cost=s_cf,
                oss_cost=o_cf,
                annual_savings=diff,
                # Continue evaluate core step
                cumulative_savings=cum,
            )
        )

    # Assemble full-cost TBM tower rows
    oss_tower_totals = {
        "compute": config.oss_vm_annual * years,
        "dr_storage": config.oss_dr_storage_annual * years,
        # Continue evaluate core step
        "ingestion": 0.0,
        "orchestration": 0.0,
        # Zero-license OSS catalog, BI, ITSM, and one-time local AI hardware
        "catalog": 0.0,
        "bi": 0.0,
        "itsm": 0.0,
        # Continue evaluate core step
        "ai": config.oss_ai_hardware_year1,
    }
    # Pair SaaS and EduOSS totals for each infrastructure and software tower
    tower_rows: list[TowerRow] = []
    for key in VALID_SAAS_TOWERS:
        s_val = tower_saas_totals[key]
        # Continue evaluate core step
        o_val = oss_tower_totals[key]
        note = "Excluded (already owned on campus)" if key in config.already_owned_saas_towers else ""
        # Append tower comparison row with delta (OSS minus SaaS)
        tower_rows.append(
            TowerRow(
                key=key,
                # Continue evaluate core step
                label=TOWER_LABELS[key],
                saas_total=s_val,
                oss_total=o_val,
                # Continue evaluate core step
                delta=o_val - s_val,
                note=note,
            )
        # Continue evaluate core step
        )

    # Append internal platform engineering and SaaS admin labor row
    tower_rows.append(
        TowerRow(
            key="platform_labor",
            # Continue evaluate core step
            label=f"Internal Platform Labor (incl. {config.fringe_rate * 100:.0f}% fringe)",
            saas_total=labor_saas_total,
            oss_total=labor_oss_total,
            # Continue evaluate core step
            delta=labor_oss_total - labor_saas_total,
            note=f"{config.saas_admin_fte:g} FTE SaaS vs. {config.oss_eng_fte:g} FTE OSS",
        )
    # Continue evaluate core step
    )

    # Append Central IT shared infrastructure and security ops row
    tower_rows.append(
        TowerRow(
            key="central_it",
            # Continue evaluate core step
            label="Central IT Shared Infra & Security Ops",
            saas_total=it_saas_total,
            oss_total=it_oss_total,
            # Continue evaluate core step
            delta=it_oss_total - it_saas_total,
            note=f"{config.central_it_saas_fte:g} FTE vs. {config.central_it_oss_fte:g} FTE",
        )
    # Continue evaluate core step
    )

    # Append Year-1 implementation (SI / hiring-lag backfill) and annual training row
    impl_saas = config.saas_si_year1 + config.saas_training_annual * years
    impl_oss = config.oss_y1_contractor + config.oss_training_annual * years
    tower_rows.append(
        # Continue evaluate core step
        TowerRow(
            key="implementation_training",
            label="Implementation (SI / Backfill) & Upskilling",
            # Continue evaluate core step
            saas_total=impl_saas,
            oss_total=impl_oss,
            delta=impl_oss - impl_saas,
            # Continue evaluate core step
            note="",
        )
    )

    # Append OSS non-labor risk contingency row
    contingency_oss = oss_capex_contingency + oss_recurring_contingency * years
    tower_rows.append(
        TowerRow(
            # Continue evaluate core step
            key="contingency",
            label=f"Risk Contingency ({config.oss_contingency_rate * 100:.0f}% of OSS Non-Labor)",
            saas_total=0.0,
            # Continue evaluate core step
            oss_total=contingency_oss,
            delta=contingency_oss,
            note="",
        # Continue evaluate core step
        )
    )

    # Include Year-1 capital reserve or grant offset row only when applied
    if grant_applied > 0.0:
        tower_rows.append(
            TowerRow(
                # Continue evaluate core step
                key="grant_offset",
                label="Year-1 Capital Reserve / Grant Offset",
                saas_total=0.0,
                # Continue evaluate core step
                oss_total=-grant_applied,
                delta=-grant_applied,
                note="Reduces net Year-1 E&G cash outlay",
            # Continue evaluate core step
            )
        )

    # Compute undiscounted totals and OMB Circular A-94 Present Value of Costs
    saas_total = sum(saas_cash_flows)
    oss_total = sum(oss_cash_flows)
    saas_pvc = present_value(saas_cash_flows, config.real_discount_rate)
    # Continue evaluate core step
    oss_pvc = present_value(oss_cash_flows, config.real_discount_rate)

    # Return full tuple consumed by evaluate_scenario
    return (
        tuple(tower_rows),
        tuple(yearly_rows),
        # Continue evaluate core step
        saas_total,
        oss_total,
        # Present values and Year-1 one-time outlays
        saas_pvc,
        oss_pvc,
        config.saas_si_year1,
        # Continue evaluate core step
        oss_one_time_gross,
        # Net one-time outlay, unapplied grant, and recurring endpoints
        oss_one_time_net,
        grant_unapplied,
        saas_recurring_yr1,
        # Continue evaluate core step
        saas_recurring_end,
        # OSS recurring endpoints, SBITA exposure, and break-even year
        oss_recurring_yr1,
        oss_recurring_end,
        sbita_total,
        # Continue evaluate core step
        break_even_year,
    )


def evaluate_scenario(config: ScenarioConfig) -> ScenarioResult:
    """Evaluate a scenario along with its OMB Circular A-94 3-case sensitivity band.

    Args:
        config: Higher-education TCO scenario configuration.

    Returns:
        Complete ``ScenarioResult`` including towers, cash flows, unit costs, and sensitivity.
    """
    # Unpack core discounted totals, cash flows, and color-of-money splits
    (
        towers,
        cash_flows,
        # Continue evaluate scenario step
        saas_total,
        oss_total,
        # Present values and Year-1 one-time outlays
        saas_pvc,
        oss_pvc,
        saas_one_time,
        # Continue evaluate scenario step
        oss_one_time_gross,
        # Net one-time outlay, unapplied grant, and recurring endpoints
        oss_one_time_net,
        grant_unapplied,
        saas_rec_yr1,
        # Continue evaluate scenario step
        saas_rec_end,
        # OSS recurring endpoints, SBITA exposure, and break-even year
        oss_rec_yr1,
        oss_rec_end,
        sbita_total,
        # Continue evaluate scenario step
        break_even_year,
    ) = _evaluate_core(config)

    # Compute hard and present-value savings percentages
    hard_savings = saas_total - oss_total
    hard_pct = (100.0 * hard_savings / saas_total) if saas_total > 0 else 0.0
    pvc_savings = saas_pvc - oss_pvc
    # Continue evaluate scenario step
    pvc_pct = (100.0 * pvc_savings / saas_pvc) if saas_pvc > 0 else 0.0

    # OMB Circular A-94 sensitivity band (incremental relative to active scenario so bands never collapse)
    conservative_cfg = replace(
        config,
        saas_edu_discount_rate=min(0.60, config.saas_edu_discount_rate + config.stress_edu_discount_rate),
        # Continue evaluate scenario step
        oss_eng_fte=config.oss_eng_fte + config.stress_extra_oss_eng_fte,
    )
    high_growth_cfg = replace(
        # Continue evaluate scenario step
        config,
        saas_annual_escalator=min(0.15, config.saas_annual_escalator + config.high_growth_saas_escalator),
        saas_extra_viewers=config.saas_extra_viewers + (
            # Continue evaluate scenario step
            0 if "bi" in config.already_owned_saas_towers else config.high_growth_extra_viewers
        ),
    )

    # Evaluate Conservative, Base, and High-Growth sensitivity cases
    sensitivity_rows: list[SensitivityRow] = []
    for name, sub_cfg in (
        ("Conservative Stress Test", conservative_cfg),
        # Continue evaluate scenario step
        ("Base Case", config),
        ("High-Growth / Viewer Expansion", high_growth_cfg),
    ):
        # Continue evaluate scenario step
        _, _, s_tot, o_tot, s_pv, o_pv, *_ = _evaluate_core(sub_cfg)
        h_sav = s_tot - o_tot
        h_pct = (100.0 * h_sav / s_tot) if s_tot > 0 else 0.0
        # Continue evaluate scenario step
        p_sav = s_pv - o_pv
        p_pct = (100.0 * p_sav / s_pv) if s_pv > 0 else 0.0
        # Append sensitivity summary row
        sensitivity_rows.append(
            SensitivityRow(
                name=name,
                # Continue evaluate scenario step
                saas_total=s_tot,
                oss_total=o_tot,
                hard_savings=h_sav,
                # Continue evaluate scenario step
                hard_savings_pct=h_pct,
                pvc_savings=p_sav,
                pvc_savings_pct=p_pct,
            # Continue evaluate scenario step
            )
        )

    # Resolve public (GASB 96) vs. private (FASB ASC 350-40) accounting standard label
    accounting_standard = (
        "GASB Statement No. 96 (Public SBITA right-to-use asset & liability)"
        if config.institution_type == "public"
        # Continue evaluate scenario step
        else "FASB ASC 350-40 (Private cloud hosting arrangement)"
    )
    # Derive non-additive capacity reclaim, SBITA share, and projected ending headcount
    reclaimed_annual = config.reclaimed_compliance_fte * config.analyst_base_salary * (1.0 + config.fringe_rate)
    sbita_share_pct = (100.0 * sbita_total / saas_total) if saas_total > 0 else 0.0
    hc_yr1 = max(1, config.fall_headcount)
    # Continue evaluate scenario step
    hc_end = max(1, round(config.fall_headcount * ((1.0 + config.annual_enrollment_change) ** (config.horizon_years - 1))))

    # Assemble immutable ScenarioResult payload
    return ScenarioResult(
        config=config,
        towers=towers,
        # Continue evaluate scenario step
        cash_flows=cash_flows,
        # Undiscounted hard TCO totals and savings
        saas_total=saas_total,
        oss_total=oss_total,
        hard_savings=hard_savings,
        # Continue evaluate scenario step
        hard_savings_pct=hard_pct,
        # OMB Circular A-94 discounted present values
        saas_pvc=saas_pvc,
        oss_pvc=oss_pvc,
        pvc_savings=pvc_savings,
        # Continue evaluate scenario step
        pvc_savings_pct=pvc_pct,
        # Year-1 one-time outlays and unapplied grant remainder
        saas_one_time_year1=saas_one_time,
        oss_one_time_year1_gross=oss_one_time_gross,
        oss_one_time_year1_net=oss_one_time_net,
        # Continue evaluate scenario step
        grant_unapplied=grant_unapplied,
        # Recurring E&G base budget and SBITA exposure metrics
        saas_recurring_annual_yr1=saas_rec_yr1,
        oss_recurring_annual=oss_rec_yr1,
        recurring_eg_annual_savings_yr1=saas_rec_yr1 - oss_rec_yr1,
        # Continue evaluate scenario step
        saas_sbita_exposure_total=sbita_total,
        # Per-student recurring unit costs at Year 1 and Year N
        saas_sbita_share_pct=sbita_share_pct,
        headcount_end=hc_end,
        saas_cost_per_student_yr1=saas_rec_yr1 / hc_yr1,
        # Continue evaluate scenario step
        saas_cost_per_student_end=saas_rec_end / hc_end,
        # OSS unit costs, accounting standard, break-even, and sensitivity rows
        oss_cost_per_student_yr1=oss_rec_yr1 / hc_yr1,
        oss_cost_per_student_end=oss_rec_end / hc_end,
        accounting_standard=accounting_standard,
        # Continue evaluate scenario step
        break_even_year=break_even_year,
        reclaimed_capacity_annual_value=reclaimed_annual,
        sensitivity=tuple(sensitivity_rows),
    # Continue evaluate scenario step
    )


def _usd(amount: float) -> str:
    """Format a dollar value cleanly with sign before the currency symbol.

    Args:
        amount: Dollar amount to format.

    Returns:
        Formatted USD string rounded to the nearest whole dollar.
    """
    # Place minus sign before the dollar symbol for negative values
    rounded = round(amount)
    if rounded < 0:
        return f"-${abs(rounded):,}"
    # Continue usd step
    return f"${rounded:,}"


def _signed_usd(amount: float) -> str:
    """Format a signed dollar delta (+$X / -$X / $0).

    Args:
        amount: Signed dollar delta to format.

    Returns:
        Signed USD string with explicit leading ``+`` or ``-`` sign.
    """
    # Round to whole dollars and emit explicit sign prefix
    rounded = round(amount)
    if rounded > 0:
        return f"+${rounded:,}"
    # Format negative and zero deltas consistently
    if rounded < 0:
        return f"-${abs(rounded):,}"
    return "$0"


def format_text(result: ScenarioResult) -> str:
    """Render a clean terminal summary tailored for higher-ed cabinet review.

    Args:
        result: Evaluated ``ScenarioResult`` to format.

    Returns:
        Multi-line plain-text report suitable for terminal output.
    """
    # Prepare profile metadata and break-even summary label
    cfg = result.config
    owned = ", ".join(cfg.already_owned_saas_towers) if cfg.already_owned_saas_towers else "none"
    be_text = f"Year {result.break_even_year} (immediate)" if result.break_even_year == 1 else (
        # Continue format text step
        f"Year {result.break_even_year}" if result.break_even_year else f"> Year {cfg.horizon_years}"
    )

    # Build header and Color-of-Money executive summary lines
    lines = [
        f"EduOSS Higher-Ed TCO Scenario: {cfg.label}",
        "=" * 84,
        # Continue format text step
        f"Profile: {cfg.profile_name} | Sector: {cfg.institution_type.title()} | "
        f"Headcount: ~{cfg.fall_headcount:,} | IR Office: {cfg.ir_team_fte:g} FTE",
        # Discounting, fringe, and already-owned summary metadata
        f"Horizon: {cfg.horizon_years} yrs | OMB A-94 Real Discount: {cfg.real_discount_rate * 100:.1f}% | "
        f"Fringe: {cfg.fringe_rate * 100:.0f}% | Already-Owned SaaS: {owned}",
        f"Accounting: {result.accounting_standard}",
        # Continue format text step
        "",
        "Color-of-Money Summary (Cabinet Budget View)",
        "-" * 84,
        # Year-1 one-time outlays and recurring annual E&G comparison
        f"  Year-1 One-Time Outlay     : SaaS {_usd(result.saas_one_time_year1):>11} | "
        f"EduOSS {_usd(result.oss_one_time_year1_net):>11} (gross {_usd(result.oss_one_time_year1_gross)})",
        f"  Recurring Annual E&G (Y1)  : SaaS {_usd(result.saas_recurring_annual_yr1):>11} | "
        # Continue format text step
        f"EduOSS {_usd(result.oss_recurring_annual):>11} | "
        f"Delta {_signed_usd(result.oss_recurring_annual - result.saas_recurring_annual_yr1)}/yr",
        # Multi-year undiscounted and OMB A-94 discounted totals
        f"  {cfg.horizon_years}-Yr Undiscounted Hard TCO : SaaS {_usd(result.saas_total):>11} | "
        f"EduOSS {_usd(result.oss_total):>11} | "
        f"Savings {_usd(result.hard_savings)} ({result.hard_savings_pct:.1f}%)",
        # Continue format text step
        f"  OMB A-94 Present Value     : SaaS {_usd(result.saas_pvc):>11} | "
        f"EduOSS {_usd(result.oss_pvc):>11} | "
        f"PV Savings {_usd(result.pvc_savings)} ({result.pvc_savings_pct:.1f}%)",
        # Break-even timing and commercial SBITA lock-in share
        f"  Break-Even                 : {be_text}",
        f"  SaaS Subscription Exposure : {_usd(result.saas_sbita_exposure_total)} over {cfg.horizon_years} yrs "
        f"({result.saas_sbita_share_pct:.1f}% of SaaS TCO)",
    # Continue format text step
    ]
    # Surface any unapplied Year-1 grant amount explicitly
    if result.grant_unapplied > 0.0:
        lines.append(
            f"  Unapplied Grant Note       : {_usd(result.grant_unapplied)} exceeded gross Year-1 one-time outlay "
            # Continue format text step
            f"(not credited to recurring E&G)"
        )
    lines.append("")
    # Optionally render Year-1 vs. Year-N per-student recurring unit costs
    if cfg.annual_enrollment_change != 0.0:
        saas_per_stu_chg = (
            100.0 * (result.saas_cost_per_student_end - result.saas_cost_per_student_yr1)
            # Continue format text step
            / result.saas_cost_per_student_yr1
            if result.saas_cost_per_student_yr1 > 0
            else 0.0
        # Continue format text step
        )
        # Compute EduOSS per-student recurring change over the same horizon
        oss_per_stu_chg = (
            100.0 * (result.oss_cost_per_student_end - result.oss_cost_per_student_yr1)
            / result.oss_cost_per_student_yr1
            # Continue format text step
            if result.oss_cost_per_student_yr1 > 0
            else 0.0
        )
        # Append enrollment and recurring unit-cost lines
        lines.extend(
            [
                f"Enrollment Trajectory & Recurring Unit Cost ({cfg.annual_enrollment_change * 100:+.1f}%/yr Headcount)",
                # Continue format text step
                "-" * 84,
                f"  Projected Headcount        : Y1 {cfg.fall_headcount:,} -> Y{cfg.horizon_years} {result.headcount_end:,}",
                f"  SaaS Recurring / Student   : Y1 ${result.saas_cost_per_student_yr1:,.2f} -> "
                # Continue format text step
                f"Y{cfg.horizon_years} ${result.saas_cost_per_student_end:,.2f} ({saas_per_stu_chg:+.1f}%)",
                f"  EduOSS Recurring / Student : Y1 ${result.oss_cost_per_student_yr1:,.2f} -> "
                f"Y{cfg.horizon_years} ${result.oss_cost_per_student_end:,.2f} ({oss_per_stu_chg:+.1f}%)",
                # Continue format text step
                "",
            ]
        )
    # Render TBM full-cost tower table header
    lines.extend(
        [
            f"Full-Cost Towers ({cfg.horizon_years}-Year Constant Dollars)",
            # Continue format text step
            "-" * 84,
            f"  {'TBM Cost Tower':<46} {'SaaS':>11} {'EduOSS':>11} {'Delta':>12}",
            "-" * 84,
        # Continue format text step
        ]
    )
    # Format each cost tower row, tagging excluded campus towers cleanly
    for row in result.towers:
        suffix = " (already owned)" if "Excluded" in row.note else ""
        label = (row.label + suffix)[:46]
        # Continue format text step
        lines.append(
            f"  {label:<46} {_usd(row.saas_total):>11} {_usd(row.oss_total):>11} {_signed_usd(row.delta):>12}"
        )
    # Append undiscounted/PVC totals and sensitivity table header
    lines.extend(
        [
            "-" * 84,
            # Continue format text step
            f"  {'Total Undiscounted Hard TCO':<46} {_usd(result.saas_total):>11} "
            f"{_usd(result.oss_total):>11} {_signed_usd(result.oss_total - result.saas_total):>12}",
            f"  {'OMB A-94 Present Value (' + f'{cfg.real_discount_rate * 100:.1f}%)':<46} "
            # Continue format text step
            f"{_usd(result.saas_pvc):>11} {_usd(result.oss_pvc):>11} "
            f"{_signed_usd(result.oss_pvc - result.saas_pvc):>12}",
            "",
            # Sensitivity table header block
            "OMB Circular A-94 Sensitivity Band",
            "-" * 84,
            f"  {'Scenario':<32} {'SaaS':>11} {'EduOSS':>11} {'Hard Savings':>14} {'PVC Savings':>13}",
            # Continue format text step
            "-" * 84,
        ]
    )
    # Render Conservative, Base, and High-Growth sensitivity rows
    for s in result.sensitivity:
        lines.append(
            f"  {s.name:<32} {_usd(s.saas_total):>11} {_usd(s.oss_total):>11} "
            # Continue format text step
            f"{_usd(s.hard_savings) + f' ({s.hard_savings_pct:.1f}%)':>14} "
            f"{_usd(s.pvc_savings) + f' ({s.pvc_savings_pct:.1f}%)':>13}"
        )
    # Append non-additive staff capacity reclaim footnote
    lines.extend(
        [
            "",
            # Continue format text step
            f"Non-Additive Capacity Reclaim (not added to hard savings): "
            f"{cfg.reclaimed_compliance_fte:g} FTE/yr (~{_usd(result.reclaimed_capacity_annual_value)}/yr equivalent)",
        ]
    # Continue format text step
    )
    return "\n".join(lines)


def format_markdown(result: ScenarioResult) -> str:
    """Render clean, restrained Markdown tables ready for Board Finance Committee memos.

    Args:
        result: Evaluated ``ScenarioResult`` to serialize as Markdown.

    Returns:
        Markdown document fragment with Color-of-Money, tower, and sensitivity tables.
    """
    # Build scenario header and Color-of-Money summary table
    cfg = result.config
    owned = ", ".join(cfg.already_owned_saas_towers) if cfg.already_owned_saas_towers else "None"
    lines = [
        # Continue format markdown step
        f"## {cfg.label}",
        "",
        f"- Profile: `{cfg.profile_name}` ({cfg.institution_type.title()}, ~{cfg.fall_headcount:,} Fall headcount, {cfg.ir_team_fte:g}-FTE IR office)",
        # Continue format markdown step
        f"- Horizon & Discounting: {cfg.horizon_years} years at {cfg.real_discount_rate * 100:.1f}% real (OMB Circular A-94); fringe rate {cfg.fringe_rate * 100:.0f}%, real labor growth {cfg.labor_real_growth_rate * 100:+.1f}%/yr",
        # Already-owned exclusions and accounting treatment metadata
        f"- Already-Owned Campus SaaS Excluded: {owned}",
        f"- Accounting Treatment: {result.accounting_standard} ({_usd(result.saas_sbita_exposure_total)}, {result.saas_sbita_share_pct:.1f}% of SaaS TCO)",
        "",
        # Continue format markdown step
        "### Color-of-Money Summary (One-Time vs. Recurring E&G Base Budget)",
        # Color-of-Money table headers and budget buckets
        "",
        "| Budget Bucket | Enterprise SaaS | EduOSS + Local AI | Annual / Total Delta |",
        "| :--- | :---: | :---: | :---: |",
        # Continue format markdown step
        f"| Year-1 One-Time Outlay (SI / CapEx, net of grants) | {_usd(result.saas_one_time_year1)} | {_usd(result.oss_one_time_year1_net)} | {_signed_usd(result.oss_one_time_year1_net - result.saas_one_time_year1)} |",
        # Recurring annual E&G, undiscounted hard TCO, and OMB A-94 PVC rows
        f"| Recurring Annual E&G Base Budget (Year 1) | {_usd(result.saas_recurring_annual_yr1)}/yr | {_usd(result.oss_recurring_annual)}/yr | {_signed_usd(result.oss_recurring_annual - result.saas_recurring_annual_yr1)}/yr |",
        f"| {cfg.horizon_years}-Year Undiscounted Hard TCO | {_usd(result.saas_total)} | {_usd(result.oss_total)} | {_signed_usd(result.oss_total - result.saas_total)} ({result.hard_savings_pct:.1f}% savings) |",
        f"| OMB A-94 Present Value ({cfg.real_discount_rate * 100:.1f}% real) | {_usd(result.saas_pvc)} | {_usd(result.oss_pvc)} | {_signed_usd(result.oss_pvc - result.saas_pvc)} ({result.pvc_savings_pct:.1f}% PV savings) |",
    # Continue format markdown step
    ]
    # Note any unapplied portion of a Year-1 capital grant
    if result.grant_unapplied > 0.0:
        lines.extend(
            [
                # Continue format markdown step
                "",
                f"*Note: {_usd(result.grant_unapplied)} of the one-time grant exceeded gross Year-1 one-time outlay and was not credited against recurring E&G.*",
            ]
        # Continue format markdown step
        )
    # Append enrollment unit-cost table when headcount trajectory is non-zero
    if cfg.annual_enrollment_change != 0.0:
        saas_per_stu_chg = (
            100.0 * (result.saas_cost_per_student_end - result.saas_cost_per_student_yr1)
            # Continue format markdown step
            / result.saas_cost_per_student_yr1
            if result.saas_cost_per_student_yr1 > 0
            else 0.0
        # Continue format markdown step
        )
        # Compute EduOSS per-student recurring percentage change
        oss_per_stu_chg = (
            100.0 * (result.oss_cost_per_student_end - result.oss_cost_per_student_yr1)
            / result.oss_cost_per_student_yr1
            # Continue format markdown step
            if result.oss_cost_per_student_yr1 > 0
            else 0.0
        )
        # Render Markdown enrollment unit-cost comparison table
        lines.extend(
            [
                "",
                # Continue format markdown step
                f"### Enrollment Trajectory & Recurring Unit Cost ({cfg.annual_enrollment_change * 100:+.1f}%/yr Headcount)",
                "",
                f"| Metric | Year 1 ({cfg.fall_headcount:,} students) | Year {cfg.horizon_years} ({result.headcount_end:,} students) | Change |",
                # Continue format markdown step
                "| :--- | :---: | :---: | :---: |",
                f"| Enterprise SaaS Recurring / Student | ${result.saas_cost_per_student_yr1:,.2f} | ${result.saas_cost_per_student_end:,.2f} | {saas_per_stu_chg:+.1f}% |",
                f"| EduOSS Recurring / Student | ${result.oss_cost_per_student_yr1:,.2f} | ${result.oss_cost_per_student_end:,.2f} | {oss_per_stu_chg:+.1f}% |",
            # Continue format markdown step
            ]
        )
    # Append TBM full-cost tower table header
    lines.extend(
        [
            "",
            # Continue format markdown step
            f"### {cfg.horizon_years}-Year Full-Cost Towers",
            "",
            f"| TBM Cost Tower | Enterprise SaaS ({cfg.horizon_years}-Yr) | EduOSS + Local AI ({cfg.horizon_years}-Yr) | {cfg.horizon_years}-Yr Delta |",
            # Continue format markdown step
            "| :--- | :---: | :---: | :---: |",
        ]
    )
    # Render each cost tower row
    for row in result.towers:
        label = f"{row.label} *(already owned)*" if "Excluded" in row.note else row.label
        lines.append(
            # Continue format markdown step
            f"| {label} | {_usd(row.saas_total)} | {_usd(row.oss_total)} | {_signed_usd(row.delta)} |"
        )
    # Append TCO total rows and OMB A-94 sensitivity table header
    lines.extend(
        [
            f"| {cfg.horizon_years}-Year Undiscounted Hard TCO | {_usd(result.saas_total)} | {_usd(result.oss_total)} | {_signed_usd(result.oss_total - result.saas_total)} ({result.hard_savings_pct:.1f}%) |",
            # Continue format markdown step
            f"| OMB A-94 Present Value ({cfg.real_discount_rate * 100:.1f}%) | {_usd(result.saas_pvc)} | {_usd(result.oss_pvc)} | {_signed_usd(result.oss_pvc - result.saas_pvc)} ({result.pvc_savings_pct:.1f}%) |",
            "",
            "### OMB Circular A-94 Sensitivity Scenarios",
            # Sensitivity table columns
            "",
            f"| Scenario | {cfg.horizon_years}-Yr SaaS | {cfg.horizon_years}-Yr EduOSS | {cfg.horizon_years}-Yr Hard Savings | OMB A-94 PVC Savings |",
            "| :--- | :---: | :---: | :---: | :---: |",
        # Continue format markdown step
        ]
    )
    # Render each sensitivity row and append non-additive reclaim footnote
    for s in result.sensitivity:
        lines.append(
            f"| {s.name} | {_usd(s.saas_total)} | {_usd(s.oss_total)} | "
            # Continue format markdown step
            f"{_usd(s.hard_savings)} ({s.hard_savings_pct:.1f}%) | "
            f"{_usd(s.pvc_savings)} ({s.pvc_savings_pct:.1f}%) |"
        )
    # Close with non-additive compliance staff capacity reclaim note
    lines.extend(
        [
            "",
            # Continue format markdown step
            f"*Non-additive compliance capacity reclaim (reported separately): {cfg.reclaimed_compliance_fte:g} FTE/yr (~{_usd(result.reclaimed_capacity_annual_value)}/yr equivalent).*",
        ]
    )
    # Continue format markdown step
    return "\n".join(lines)


def format_comparison(results: list[ScenarioResult], output_format: OutputFormat) -> str:
    """Format side-by-side comparison across multiple higher-ed presets.

    Args:
        results: List of evaluated ``ScenarioResult`` instances to compare.
        output_format: Target output format (``text``, ``markdown``, or ``json``).

    Returns:
        Formatted comparison output string.
    """
    # Serialize full structured results when JSON output is requested
    if output_format == "json":
        return json.dumps([asdict(r) for r in results], indent=2)

    # Render a 6-column Markdown comparison table respecting Cookbook screen-fit width
    if output_format == "markdown":
        lines = [
            "| Institutional Profile | Y1 One-Time (SaaS / OSS) | Recurring E&G Delta | 5-Yr TCO (SaaS / OSS) | 5-Yr Hard Savings | OMB A-94 PVC Savings |",
            # Continue format comparison step
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
        ]
        # Append one row per preset with Y1 one-time, recurring E&G, and 5-year totals
        for r in results:
            lines.append(
                f"| {r.config.label} | {_usd(r.saas_one_time_year1)} / {_usd(r.oss_one_time_year1_net)} | "
                # Continue format comparison step
                f"{_signed_usd(r.oss_recurring_annual - r.saas_recurring_annual_yr1)}/yr | "
                f"{_usd(r.saas_total)} / {_usd(r.oss_total)} | "
                f"{_usd(r.hard_savings)} ({r.hard_savings_pct:.1f}%) | "
                # Continue format comparison step
                f"{_usd(r.pvc_savings)} ({r.pvc_savings_pct:.1f}%) |"
            )
        return "\n".join(lines)

    # Render aligned plain-text terminal comparison table
    lines = [
        "Higher-Education TCO Preset Comparison (5-Year Constant Dollars, OMB A-94 Real Discount)",
        "=" * 108,
        # Continue format comparison step
        f"{'Preset':<20} {'IR FTE':>6} {'Y1 One-Time':>12} {'Recurring E&G/yr':>17} {'5-Yr SaaS':>12} {'5-Yr EduOSS':>12} {'5-Yr Savings':>18}",
        "-" * 108,
    ]
    # Emit each preset summary line
    for r in results:
        lines.append(
            f"{r.config.profile_name:<20} {r.config.ir_team_fte:>6g} "
            # Continue format comparison step
            f"{_usd(r.oss_one_time_year1_net):>12} "
            f"{_signed_usd(r.oss_recurring_annual - r.saas_recurring_annual_yr1):>17} "
            f"{_usd(r.saas_total):>12} {_usd(r.oss_total):>12} "
            # Continue format comparison step
            f"{_usd(r.hard_savings) + f' ({r.hard_savings_pct:.1f}%)':>18}"
        )
    return "\n".join(lines)


def load_config_file(path: Path, base: ScenarioConfig) -> ScenarioConfig:
    """Overlay JSON campus overrides onto a base ScenarioConfig.

    Args:
        path: Path to a JSON object containing ``ScenarioConfig`` field overrides.
        base: Base ``ScenarioConfig`` preset to overlay onto.

    Returns:
        New ``ScenarioConfig`` with validated JSON overrides applied.
    """
    # Parse JSON file and enforce top-level mapping structure
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("JSON config file must contain a top-level object")
    # Reject unknown config keys to prevent silent typos in campus JSON files
    valid_fields = set(asdict(base).keys())
    unknown = sorted(set(raw.keys()) - valid_fields)
    if unknown:
        # Continue load config file step
        raise ValueError(f"Unknown config field(s): {unknown}")
    # Convert JSON list of owned towers back into an immutable tuple
    if "already_owned_saas_towers" in raw and isinstance(raw["already_owned_saas_towers"], list):
        raw["already_owned_saas_towers"] = tuple(raw["already_owned_saas_towers"])
    return replace(base, **raw)


def _parse_owned_towers(value: str | None) -> tuple[str, ...] | None:
    """Parse a comma-separated list of already-owned SaaS tower keys.

    Args:
        value: Raw CLI string (e.g., ``'bi,itsm'`` or ``'none'``), or ``None``.

    Returns:
        Tuple of normalized tower keys, or ``None`` if flag was omitted.
    """
    # Preserve omitted flag vs. explicit empty/none reset
    if value is None:
        return None
    stripped = value.strip().lower()
    # Continue parse owned towers step
    if stripped in ("", "none"):
        return ()
    # Split and trim comma-separated tower identifiers
    return tuple(part.strip() for part in stripped.split(",") if part.strip())


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for standalone higher-ed TCO scenario modeling.

    Returns:
        Configured ``argparse.ArgumentParser`` with preset, config, and cost-driver flags.
    """
    # Register preset selection and output formatting options
    parser = argparse.ArgumentParser(
        description="Higher-Education 5-Year TCO Calculator (EduOSS + Local AI vs. Commercial SaaS)",
    )
    # Continue build parser step
    parser.add_argument(
        "--profile",
        choices=tuple(PRESETS.keys()),
        # Continue build parser step
        default="regional-r2",
        help="Built-in higher-ed institutional preset (default: regional-r2)",
    )
    # Register multi-preset comparison and JSON config import/export flags
    parser.add_argument(
        "--compare-all",
        action="store_true",
        # Continue build parser step
        help="Compare all built-in institutional presets side by side",
    )
    parser.add_argument(
        # Continue build parser step
        "--config",
        type=Path,
        help="Path to a JSON campus override file (applied on top of --profile)",
    # Continue build parser step
    )
    # Register config export and output format flags
    parser.add_argument(
        "--export-config",
        type=Path,
        # Continue build parser step
        help="Write the resolved scenario parameters to a JSON file and exit",
    )
    parser.add_argument(
        # Continue build parser step
        "--format",
        choices=("text", "markdown", "json"),
        default="text",
        # Continue build parser step
        help="Output format (default: text)",
    )
    # Register sector accounting and already-owned master contract exclusions
    parser.add_argument(
        "--institution-type",
        choices=("public", "private"),
        # Continue build parser step
        help="Accounting & governance sector: public (GASB 96) or private (FASB ASC 350-40)",
    )
    parser.add_argument(
        # Continue build parser step
        "--already-own",
        help=f"Comma-separated SaaS towers already covered by campus/system contracts ({', '.join(VALID_SAAS_TOWERS)}, or 'none')",
    )
    # Register horizon, discounting, fringe, and real labor growth levers
    parser.add_argument("--years", type=int, help="Analysis horizon in years (1-15, default: 5)")
    parser.add_argument("--discount-rate", type=float, help="OMB A-94 real discount rate (e.g., 0.03)")
    parser.add_argument("--fringe-rate", type=float, help="Institutional fringe/benefits rate (e.g., 0.38)")
    # Continue build parser step
    parser.add_argument("--labor-real-growth", type=float, help="Annual real above-CPI labor growth rate (default: 0.0)")
    # Register SaaS procurement discounts, real escalators, SI fee, and BI viewer expansion
    parser.add_argument("--edu-discount", type=float, help="SaaS EDU consortium discount rate (e.g., 0.20)")
    parser.add_argument("--saas-escalator", type=float, help="Annual real above-CPI SaaS renewal escalator (e.g., 0.035)")
    parser.add_argument("--saas-si", type=float, help="Year-1 commercial SaaS Systems Integrator fee")
    # Continue build parser step
    parser.add_argument("--viewers", type=int, help="Incremental campus BI viewers in Years 2+ (Deans, Chairs, Advisors)")
    # Register internal engineering, SaaS admin, and Central IT staffing levers
    parser.add_argument("--oss-eng-fte", type=float, help="Internal EduOSS Data/Analytics Engineering FTE")
    parser.add_argument("--oss-eng-base", type=float, help="Base salary (excluding fringe) for EduOSS engineering FTE")
    parser.add_argument("--saas-admin-fte", type=float, help="Internal SaaS Platform Administration FTE")
    # Continue build parser step
    parser.add_argument("--central-it-oss-fte", type=float, help="Central IT shared ops FTE for EduOSS")
    # Register OSS infrastructure, contractor backfill, risk contingency, and hardware levers
    parser.add_argument("--oss-vm-annual", type=float, help="Annual EduOSS compute/VM spend (e.g., on-prem vs. cloud IaaS)")
    parser.add_argument("--oss-y1-contractor", type=float, help="One-time Year-1 implementation contractor / hiring-lag backfill")
    parser.add_argument("--contingency-rate", type=float, help="OSS non-labor risk contingency rate (e.g., 0.10 to 0.20)")
    # Continue build parser step
    parser.add_argument("--ai-hardware", type=float, help="Year-1 CapEx for local AI hardware (0 to disable)")
    # Register Year-1 grant offset and enrollment trajectory unit-cost flags
    parser.add_argument("--one-time-grant", type=float, help="Year-1 capital reserve / Title III / modernization grant offset")
    parser.add_argument("--enrollment-change", type=float, help="Annual headcount change rate (e.g., -0.03 for -3%%/yr decline) to track $/student")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for standalone higher-ed TCO scenario analysis.

    Args:
        argv: Optional CLI argument list; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit status code (``0`` on success).
    """
    # Parse CLI arguments and handle multi-preset comparison shortcut
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.compare_all:
        # Continue main step
        results = [evaluate_scenario(PRESETS[name]) for name in PRESETS]
        print(format_comparison(results, args.format))
        return 0

    # Resolve base preset and optional JSON campus override file
    cfg = PRESETS[args.profile]
    if args.config is not None:
        cfg = load_config_file(args.config, cfg)

    # Collect explicit CLI overrides, scaling Year-1 SI proportionally when towers are excluded
    overrides: dict[str, object] = {}
    if args.institution_type is not None:
        overrides["institution_type"] = args.institution_type
    # Continue main step
    parsed_owned = _parse_owned_towers(args.already_own)
    if parsed_owned is not None:
        overrides["already_owned_saas_towers"] = parsed_owned
        # Scale Year-1 SaaS SI proportionally unless explicitly overridden via --saas-si
        if args.saas_si is None:
            full_sw = sum(
                float(getattr(cfg, f"saas_{t}_annual")) for t in SOFTWARE_SBITA_TOWERS
            # Continue main step
            )
            active_sw = sum(
                float(getattr(cfg, f"saas_{t}_annual"))
                # Continue main step
                for t in SOFTWARE_SBITA_TOWERS
                if t not in parsed_owned
            )
            # Round proportional SI cleanly to the nearest $500
            if full_sw > 0:
                overrides["saas_si_year1"] = round((cfg.saas_si_year1 * (active_sw / full_sw)) / 500.0) * 500.0
    # Apply horizon, discount rate, fringe, and real labor growth overrides
    if args.years is not None:
        overrides["horizon_years"] = args.years
    if args.discount_rate is not None:
        # Continue main step
        overrides["real_discount_rate"] = args.discount_rate
    if args.fringe_rate is not None:
        overrides["fringe_rate"] = args.fringe_rate
    # Continue main step
    if args.labor_real_growth is not None:
        overrides["labor_real_growth_rate"] = args.labor_real_growth
    # Apply SaaS pricing, escalation, SI, and viewer overrides
    if args.edu_discount is not None:
        overrides["saas_edu_discount_rate"] = args.edu_discount
    if args.saas_escalator is not None:
        # Continue main step
        overrides["saas_annual_escalator"] = args.saas_escalator
    if args.saas_si is not None:
        overrides["saas_si_year1"] = args.saas_si
    # Continue main step
    if args.viewers is not None:
        overrides["saas_extra_viewers"] = args.viewers
    # Apply internal engineering and Central IT staffing overrides
    if args.oss_eng_fte is not None:
        overrides["oss_eng_fte"] = args.oss_eng_fte
    if args.oss_eng_base is not None:
        # Continue main step
        overrides["oss_eng_base_salary"] = args.oss_eng_base
    if args.saas_admin_fte is not None:
        overrides["saas_admin_fte"] = args.saas_admin_fte
    # Continue main step
    if args.central_it_oss_fte is not None:
        overrides["central_it_oss_fte"] = args.central_it_oss_fte
    # Apply OSS infrastructure, contractor backfill, contingency, and hardware overrides
    if args.oss_vm_annual is not None:
        overrides["oss_vm_annual"] = args.oss_vm_annual
    if args.oss_y1_contractor is not None:
        # Continue main step
        overrides["oss_y1_contractor"] = args.oss_y1_contractor
    if args.contingency_rate is not None:
        overrides["oss_contingency_rate"] = args.contingency_rate
    # Continue main step
    if args.ai_hardware is not None:
        overrides["oss_ai_hardware_year1"] = args.ai_hardware
    # Apply Year-1 grant offset and enrollment trajectory overrides
    if args.one_time_grant is not None:
        overrides["oss_one_time_grant_offset"] = args.one_time_grant
    if args.enrollment_change is not None:
        # Continue main step
        overrides["annual_enrollment_change"] = args.enrollment_change

    # Merge collected overrides and validate final configuration
    if overrides:
        cfg = replace(cfg, **overrides)  # type: ignore[arg-type]
    cfg.validate()

    # Export resolved JSON scenario config and exit if --export-config was passed
    if args.export_config is not None:
        payload = asdict(cfg)
        payload["already_owned_saas_towers"] = list(cfg.already_owned_saas_towers)
        # Continue main step
        args.export_config.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"Exported scenario config to {args.export_config}")
        return 0

    # Evaluate scenario and print in the requested output format
    result = evaluate_scenario(cfg)
    if args.format == "json":
        print(json.dumps(asdict(result), indent=2))
    # Continue main step
    elif args.format == "markdown":
        print(format_markdown(result))
    else:
        # Continue main step
        print(format_text(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
