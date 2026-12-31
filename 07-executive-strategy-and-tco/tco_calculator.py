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

    # Planned 5-term Tick-Tock parallel shadow-run & historical backfill overlap
    # (0 for greenfield SaaS comparisons; 2 for Term 2 Tock backfill + Term 3 full-term parallel run on incumbent ODS)
    parallel_run_terms: int = 0
    # Conservative default of 2 major semesters/yr (2 terms = 1.0 full year of incumbent software/infra overlap)
    terms_per_year: int = 2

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
        """Validate domain constraints and parameter ranges."""
        if self.institution_type not in ("public", "private"):
            raise ValueError(f"institution_type must be 'public' or 'private', got {self.institution_type!r}")
        # Keep multi-year planning horizon within 1 to 15 fiscal years
        if self.horizon_years < 1 or self.horizon_years > 15:
            raise ValueError(f"horizon_years must be between 1 and 15, got {self.horizon_years}")
        # Validate Tick-Tock parallel shadow-run overlap terms and academic calendar cadence
        if self.parallel_run_terms < 0 or self.parallel_run_terms > 12:
            raise ValueError(f"parallel_run_terms must be between 0 and 12, got {self.parallel_run_terms}")
        if self.terms_per_year < 1 or self.terms_per_year > 4:
            raise ValueError(f"terms_per_year must be between 1 and 4, got {self.terms_per_year}")
        # Guard OMB Circular A-94 real discount rate ceiling (0% to 25%)
        if not (0.0 <= self.real_discount_rate <= 0.25):
            raise ValueError(f"real_discount_rate must be in [0.0, 0.25], got {self.real_discount_rate}")
        # Guard institutional fringe/pension benefit rate (0% to 75%)
        if not (0.0 <= self.fringe_rate <= 0.75):
            raise ValueError(f"fringe_rate must be in [0.0, 0.75], got {self.fringe_rate}")
        # Bound EDU consortium discount rate (0% to 90%)
        if not (0.0 <= self.saas_edu_discount_rate <= 0.90):
            raise ValueError(
                f"saas_edu_discount_rate must be in [0.0, 0.90], got {self.saas_edu_discount_rate}"
            )
        # Bound annual real above-CPI SaaS renewal escalator (0% to 30%)
        if not (0.0 <= self.saas_annual_escalator <= 0.30):
            raise ValueError(
                f"saas_annual_escalator must be in [0.0, 0.30], got {self.saas_annual_escalator}"
            )
        # Bound Forrester TEI non-labor risk contingency rate (0% to 50%)
        if not (0.0 <= self.oss_contingency_rate <= 0.50):
            raise ValueError(
                f"oss_contingency_rate must be in [0.0, 0.50], got {self.oss_contingency_rate}"
            )
        # Bound annual enrollment growth/contraction rate (-25% to +25%)
        if not (-0.25 <= self.annual_enrollment_change <= 0.25):
            raise ValueError(
                f"annual_enrollment_change must be in [-0.25, 0.25], got {self.annual_enrollment_change}"
            )
        # Bound real above-CPI wage growth rate (-5% to +15%)
        if not (-0.05 <= self.labor_real_growth_rate <= 0.15):
            raise ValueError(
                f"labor_real_growth_rate must be in [-0.05, 0.15], got {self.labor_real_growth_rate}"
            )
        # Reject unknown --already-own SaaS tower keys immediately
        invalid_towers = [t for t in self.already_owned_saas_towers if t not in VALID_SAAS_TOWERS]
        if invalid_towers:
            raise ValueError(
                f"Unknown already-owned SaaS tower(s): {invalid_towers}. Valid: {VALID_SAAS_TOWERS}"
            )
        # List all headcount, SaaS tower, OSS cost, and staffing fields that must be >= 0
        non_negative_fields = (
            "fall_headcount",
            "ir_team_fte",
            # Commercial SaaS annual tower rates and one-time SI/training fields.
            "saas_compute_annual",
            "saas_dr_storage_annual",
            "saas_ingestion_annual",
            "saas_orchestration_annual",
            # Remaining SaaS catalog, BI, ITSM, AI, and viewer pricing fields.
            "saas_catalog_annual",
            "saas_bi_annual",
            "saas_itsm_annual",
            "saas_ai_annual",
            # SaaS implementation, training, and extra viewer counts/costs.
            "saas_si_year1",
            "saas_training_annual",
            "saas_extra_viewers",
            "saas_viewer_annual_cost",
            # EduOSS non-labor VM, DR, AI hardware, backfill, and grant fields.
            "oss_vm_annual",
            "oss_dr_storage_annual",
            "oss_ai_hardware_year1",
            "oss_y1_contractor",
            # OSS upskilling, grant offset, and internal staffing FTE/salary inputs.
            "oss_training_annual",
            "oss_one_time_grant_offset",
            "oss_eng_fte",
            "oss_eng_base_salary",
            # SaaS admin, Central IT shared ops, and compliance reclaim inputs.
            "saas_admin_fte",
            "saas_admin_base_salary",
            "central_it_oss_fte",
            "central_it_saas_fte",
            # Base salaries for Central IT and compliance capacity reclaim.
            "central_it_base_salary",
            "reclaimed_compliance_fte",
            "analyst_base_salary",
        )
        # Ensure every enumerated financial and staffing input is non-negative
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
    "onprem-ods": ScenarioConfig(
        profile_name="onprem-ods",
        label="Regional / R2 On-Prem Reporting ODS (Licensed SQL Server / Oracle ODS + Legacy BI)",
        institution_type="public",
        fall_headcount=18_000,
        ir_team_fte=6.0,
        saas_compute_annual=42_000.0,
        saas_dr_storage_annual=3_000.0,
        saas_ingestion_annual=18_000.0,
        saas_orchestration_annual=0.0,
        saas_catalog_annual=0.0,
        saas_bi_annual=55_000.0,
        saas_itsm_annual=24_000.0,
        saas_ai_annual=9_000.0,
        saas_si_year1=20_000.0,
        saas_training_annual=3_000.0,
        saas_admin_fte=1.25,
        central_it_saas_fte=0.25,
        parallel_run_terms=2,
        terms_per_year=2,
        high_growth_extra_viewers=30,
    ),
    "r1-system": ScenarioConfig(
        profile_name="r1-system",
        label="R1 University / Multi-Campus System (42k Headcount, 8-10 FTE IR incl. GAs)",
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
    """Compute OMB Circular A-94 Present Value of Costs: sum(CF_t / (1 + r)^t)."""
    return sum(cf / ((1.0 + discount_rate) ** year) for year, cf in enumerate(cash_flows, start=1))


def _saas_tower_base_annual(config: ScenarioConfig, tower: str) -> float:
    """Return raw Year-1 annual SaaS cost for a tower, zeroed if already owned.

    Args:
        config: Parameterized higher-education TCO scenario configuration.
        tower: Canonical SaaS tower identifier from ``VALID_SAAS_TOWERS``.

    Returns:
        Year-1 commercial rate in constant dollars, or ``0.0`` if already owned.
    """
    if tower in config.already_owned_saas_towers:
        return 0.0
    # Map each canonical tower identifier to its annual Year-1 commercial rate.
    mapping = {
        "compute": config.saas_compute_annual,
        "dr_storage": config.saas_dr_storage_annual,
        # Include commercial CDC ingestion and transformation/orchestration rates.
        "ingestion": config.saas_ingestion_annual,
        "orchestration": config.saas_orchestration_annual,
        # Include catalog, BI, ITSM, and AI assistant tower base rates.
        "catalog": config.saas_catalog_annual,
        "bi": config.saas_bi_annual,
        "itsm": config.saas_itsm_annual,
        # Include AI hardware/assistant annual commercial rate.
        "ai": config.saas_ai_annual,
    }
    # Return the base annual rate for the requested tower key.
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
        config: Parameterized higher-education TCO scenario configuration.

    Returns:
        Tuple containing TBM tower rows, yearly cash flows, undiscounted/PVC totals,
        one-time vs. recurring buckets, SBITA exposure, and break-even fiscal year.
    """
    config.validate()
    years = config.horizon_years
    fringe_mult = 1.0 + config.fringe_rate
    edu_mult = 1.0 - config.saas_edu_discount_rate

    # Compute Year-1 fully loaded internal engineering, SaaS admin, and Central IT costs
    oss_eng_yr1 = config.oss_eng_fte * config.oss_eng_base_salary * fringe_mult
    saas_admin_yr1 = config.saas_admin_fte * config.saas_admin_base_salary * fringe_mult
    it_oss_yr1 = config.central_it_oss_fte * config.central_it_base_salary * fringe_mult
    it_saas_yr1 = config.central_it_saas_fte * config.central_it_base_salary * fringe_mult

    # Initialize per-tower SaaS accumulators and annual cash-flow vectors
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

    # Compute steady-state recurring OSS non-labor operating costs and contingency
    oss_non_labor_recurring = config.oss_vm_annual + config.oss_dr_storage_annual + config.oss_training_annual
    oss_recurring_contingency = oss_non_labor_recurring * config.oss_contingency_rate

    # Initialize recurring endpoint trackers for Year-1 vs. Year-N unit-cost comparison
    saas_recurring_yr1 = 0.0
    saas_recurring_end = 0.0
    oss_recurring_yr1 = 0.0
    oss_recurring_end = 0.0
    # Initialize multi-year internal labor, Central IT, and SBITA exposure totals
    labor_saas_total = 0.0
    labor_oss_total = 0.0
    it_saas_total = 0.0
    # Track SaaS Central IT allocation and total SBITA subscription commitments
    it_oss_total = 0.0
    sbita_total = 0.0
    overlap_years = config.parallel_run_terms / config.terms_per_year
    overlap_total = 0.0

    # Simulate each fiscal year in constant FY dollars
    for yr in range(1, years + 1):
        esc_mult = (1.0 + config.saas_annual_escalator) ** (yr - 1)
        labor_mult = (1.0 + config.labor_real_growth_rate) ** (yr - 1)

        # Apply optional real above-CPI wage growth to Year-t compensation
        yr_oss_eng = oss_eng_yr1 * labor_mult
        yr_saas_admin = saas_admin_yr1 * labor_mult
        yr_it_oss = it_oss_yr1 * labor_mult
        yr_it_saas = it_saas_yr1 * labor_mult

        # Accumulate multi-year labor totals for full-cost tower reporting
        labor_oss_total += yr_oss_eng
        labor_saas_total += yr_saas_admin
        it_oss_total += yr_it_oss
        it_saas_total += yr_it_saas

        # Sum active commercial SaaS subscriptions and Year 2+ incremental BI viewers
        yr_saas_software = 0.0
        for tower in SOFTWARE_SBITA_TOWERS:
            base = _saas_tower_base_annual(config, tower)
            amt = base * edu_mult * esc_mult
            # Charge incremental BI viewers only if campus does not already own BI
            if tower == "bi" and yr >= 2 and "bi" not in config.already_owned_saas_towers:
                amt += config.saas_extra_viewers * config.saas_viewer_annual_cost
            # Accumulate per-tower totals, annual SaaS software sum, and SBITA exposure
            tower_saas_totals[tower] += amt
            yr_saas_software += amt
            sbita_total += amt

        # Combine off-site DR storage, software, labor, and training into Year-t recurring E&G
        dr_saas = _saas_tower_base_annual(config, "dr_storage")
        tower_saas_totals["dr_storage"] += dr_saas

        yr_saas_recurring = yr_saas_software + dr_saas + yr_saas_admin + yr_it_saas + config.saas_training_annual
        yr_oss_recurring = oss_non_labor_recurring + oss_recurring_contingency + yr_oss_eng + yr_it_oss

        # Capture pure recurring Year-1 and Year-N amounts (excluding one-time SI/CapEx)
        if yr == 1:
            saas_recurring_yr1 = yr_saas_recurring
            oss_recurring_yr1 = yr_oss_recurring
        # Store final-year recurring figures for per-student trajectory comparisons
        if yr == years:
            saas_recurring_end = yr_saas_recurring
            oss_recurring_end = yr_oss_recurring

        # Prorate incumbent software/DR dual-run overlap across planned Tick-Tock shadow terms
        yr_overlap_frac = max(0.0, min(1.0, overlap_years - (yr - 1)))
        yr_overlap_cost = (yr_saas_software + dr_saas) * yr_overlap_frac
        overlap_total += yr_overlap_cost

        # Add Year-1 one-time outlays (SaaS SI vs. net OSS CapEx/backfill) and dual-run overlap
        yr_saas_total = yr_saas_recurring + (config.saas_si_year1 if yr == 1 else 0.0)
        yr_oss_total = yr_oss_recurring + (oss_one_time_net if yr == 1 else 0.0) + yr_overlap_cost

        saas_cash_flows.append(yr_saas_total)
        oss_cash_flows.append(yr_oss_total)

    # Assemble fiscal-year cash-flow schedule and identify cumulative break-even year
    yearly_rows: list[YearlyCashFlow] = []
    cum = 0.0
    break_even_year: int | None = None
    # Walk annual cash flows to compute running cumulative hard savings
    for idx, s_cf in enumerate(saas_cash_flows, start=1):
        o_cf = oss_cash_flows[idx - 1]
        diff = s_cf - o_cf
        cum += diff
        # Record first year cumulative savings turn non-negative
        if break_even_year is None and cum >= 0.0:
            break_even_year = idx
        # Append fiscal year cash-flow summary row
        yearly_rows.append(
            YearlyCashFlow(
                year=idx,
                saas_cost=s_cf,
                # Record Year-t EduOSS outlay, annual hard savings, and running sum.
                oss_cost=o_cf,
                annual_savings=diff,
                cumulative_savings=cum,
            )
        )

    # Map multi-year EduOSS non-labor totals across TBM cost towers
    oss_tower_totals = {
        "compute": config.oss_vm_annual * years,
        "dr_storage": config.oss_dr_storage_annual * years,
        "ingestion": 0.0,
        # Open-source orchestration and data catalog carry zero software license fees.
        "orchestration": 0.0,
        "catalog": 0.0,
        "bi": 0.0,
        "itsm": 0.0,
        # Local AI hardware is budgeted as a one-time Year-1 capital purchase.
        "ai": config.oss_ai_hardware_year1,
    }
    # Build side-by-side TBM comparison rows for each infrastructure and software tower
    tower_rows: list[TowerRow] = []
    for key in VALID_SAAS_TOWERS:
        s_val = tower_saas_totals[key]
        o_val = oss_tower_totals[key]
        # Flag towers excluded due to existing campus/system master agreements
        note = "Excluded (already owned on campus)" if key in config.already_owned_saas_towers else ""
        # Append side-by-side TBM comparison row for the current tower.
        tower_rows.append(
            TowerRow(
                key=key,
                label=TOWER_LABELS[key],
                # Record multi-year SaaS vs. EduOSS totals, net delta, and exclusion note.
                saas_total=s_val,
                oss_total=o_val,
                delta=o_val - s_val,
                note=note,
            )
        )

    # Append internal platform engineering vs. commercial SaaS administration labor row
    tower_rows.append(
        TowerRow(
            key="platform_labor",
            label=f"Internal Platform Labor (incl. {config.fringe_rate * 100:.0f}% fringe)",
            # Compare total loaded internal FTE costs across SaaS and EduOSS models.
            saas_total=labor_saas_total,
            oss_total=labor_oss_total,
            delta=labor_oss_total - labor_saas_total,
            note=f"{config.saas_admin_fte:g} FTE SaaS vs. {config.oss_eng_fte:g} FTE OSS",
        )
    )

    # Append Central IT shared infrastructure and security operations row
    tower_rows.append(
        TowerRow(
            key="central_it",
            label="Central IT Shared Infra & Security Ops",
            # Compare Central IT shared support allocations and net cost delta.
            saas_total=it_saas_total,
            oss_total=it_oss_total,
            delta=it_oss_total - it_saas_total,
            note=f"{config.central_it_saas_fte:g} FTE vs. {config.central_it_oss_fte:g} FTE",
        )
    )

    # Append Year-1 implementation (SI vs. hiring-lag contractor) and ongoing training row
    impl_saas = config.saas_si_year1 + config.saas_training_annual * years
    impl_oss = config.oss_y1_contractor + config.oss_training_annual * years
    # Add combined implementation & upskilling tower row to TBM table.
    tower_rows.append(
        TowerRow(
            key="implementation_training",
            label="Implementation (SI / Backfill) & Upskilling",
            # Record Year-1 implementation/backfill plus multi-year training spend.
            saas_total=impl_saas,
            oss_total=impl_oss,
            delta=impl_oss - impl_saas,
            note="",
        )
    )

    # Emit an explicit TBM tower row when Tick-Tock parallel-run overlap is active
    if overlap_total > 0.0:
        # Track prorated incumbent dual-run cost separately from recurring OSS spend
        tower_rows.append(
            TowerRow(
                key="parallel_run_overlap",
                label="Tick-Tock Parallel-Run & Backfill Overlap",
                # SaaS baseline incurs zero dual-run overlap; OSS carries the transition delta.
                saas_total=0.0,
                oss_total=overlap_total,
                delta=overlap_total,
                # Format overlap terms and annualized duration into the TBM tower note.
                note=(
                    f"{config.parallel_run_terms} term(s) at {config.terms_per_year}/yr "
                    f"({overlap_years:.2g} yr incumbent dual-run)"
                ),
            )
        )

    # Append Forrester TEI risk contingency applied to OSS non-labor costs
    contingency_oss = oss_capex_contingency + oss_recurring_contingency * years
    # Record OSS non-labor risk contingency as a dedicated TBM line item.
    tower_rows.append(
        TowerRow(
            key="contingency",
            label=f"Risk Contingency ({config.oss_contingency_rate * 100:.0f}% of OSS Non-Labor)",
            # Apply risk reserve solely on EduOSS non-labor CapEx and OpEx items.
            saas_total=0.0,
            oss_total=contingency_oss,
            delta=contingency_oss,
            note="",
        )
    )

    # Include Year-1 capital reserve or Title III / modernization grant offset when active
    if grant_applied > 0.0:
        # Credit applied Year-1 grant offset as a negative EduOSS tower line item.
        tower_rows.append(
            TowerRow(
                key="grant_offset",
                label="Year-1 Capital Reserve / Grant Offset",
                # Credit applied Year-1 grant offset as a negative EduOSS cost row.
                saas_total=0.0,
                oss_total=-grant_applied,
                delta=-grant_applied,
                note="Reduces net Year-1 E&G cash outlay",
            )
        )

    # Compute undiscounted totals and OMB Circular A-94 discounted Present Value of Costs
    saas_total = sum(saas_cash_flows)
    oss_total = sum(oss_cash_flows)
    saas_pvc = present_value(saas_cash_flows, config.real_discount_rate)
    oss_pvc = present_value(oss_cash_flows, config.real_discount_rate)

    # Return full tuple of computed metrics for evaluate_scenario assembly
    return (
        tuple(tower_rows),
        tuple(yearly_rows),
        # Include total undiscounted SaaS and EduOSS multi-year expenditures.
        saas_total,
        oss_total,
        # Include OMB A-94 present values and Year-1 one-time SI/CapEx totals.
        saas_pvc,
        oss_pvc,
        config.saas_si_year1,
        oss_one_time_gross,
        # Include net Year-1 outlay, unapplied grant remainder, and recurring baselines.
        oss_one_time_net,
        grant_unapplied,
        saas_recurring_yr1,
        saas_recurring_end,
        # Include EduOSS recurring endpoints, SBITA exposure, and break-even year.
        oss_recurring_yr1,
        oss_recurring_end,
        sbita_total,
        break_even_year,
    )


def evaluate_scenario(config: ScenarioConfig) -> ScenarioResult:
    """Evaluate a scenario along with its OMB Circular A-94 3-case sensitivity band.

    Args:
        config: Parameterized higher-education TCO scenario configuration.

    Returns:
        ``ScenarioResult`` containing towers, cash flows, PVC, unit costs, and sensitivity.
    """
    # Compute base-case cost towers, cash flows, and OMB A-94 present values.
    (
        towers,
        cash_flows,
        saas_total,
        oss_total,
        # Unpack discounted PVC totals and Year-1 one-time outlays.
        saas_pvc,
        oss_pvc,
        saas_one_time,
        oss_one_time_gross,
        # Unpack net one-time outlay, grant overflow, and recurring endpoints.
        oss_one_time_net,
        grant_unapplied,
        saas_rec_yr1,
        saas_rec_end,
        # Unpack EduOSS recurring figures, SBITA exposure, and break-even year.
        oss_rec_yr1,
        oss_rec_end,
        # Unpack multi-year SBITA software exposure and break-even fiscal year.
        sbita_total,
        break_even_year,
    ) = _evaluate_core(config)

    # Compute hard and present-value savings percentages
    hard_savings = saas_total - oss_total
    hard_pct = (100.0 * hard_savings / saas_total) if saas_total > 0 else 0.0
    pvc_savings = saas_pvc - oss_pvc
    pvc_pct = (100.0 * pvc_savings / saas_pvc) if saas_pvc > 0 else 0.0

    # Build incremental Conservative stress config (steeper EDU discount + extra OSS engineering)
    conservative_cfg = replace(
        config,
        # Cap total EDU discount at 60% and add stress-test engineering FTE.
        saas_edu_discount_rate=min(0.60, config.saas_edu_discount_rate + config.stress_edu_discount_rate),
        oss_eng_fte=config.oss_eng_fte + config.stress_extra_oss_eng_fte,
    )
    # Build incremental High-Growth stress config (above-CPI SaaS renewal hikes + BI viewers)
    high_growth_cfg = replace(
        config,
        saas_annual_escalator=min(0.15, config.saas_annual_escalator + config.high_growth_saas_escalator),
        # Skip adding incremental BI viewer fees when campus already owns BI.
        saas_extra_viewers=config.saas_extra_viewers + (
            0 if "bi" in config.already_owned_saas_towers else config.high_growth_extra_viewers
        ),
    )

    # Evaluate Conservative, Base, and High-Growth sensitivity cases
    sensitivity_rows: list[SensitivityRow] = []
    for name, sub_cfg in (
        ("Conservative Stress Test", conservative_cfg),
        ("Base Case", config),
        # Evaluate high-growth escalation and viewer expansion case.
        ("High-Growth / Viewer Expansion", high_growth_cfg),
    ):
        # Compute totals and savings percentages for this sensitivity branch
        _, _, s_tot, o_tot, s_pv, o_pv, *_ = _evaluate_core(sub_cfg)
        h_sav = s_tot - o_tot
        h_pct = (100.0 * h_sav / s_tot) if s_tot > 0 else 0.0
        # Compute OMB A-94 present-value savings percentage
        p_sav = s_pv - o_pv
        p_pct = (100.0 * p_sav / s_pv) if s_pv > 0 else 0.0
        # Append sensitivity summary row for the current stress scenario.
        sensitivity_rows.append(
            SensitivityRow(
                name=name,
                # Store multi-year undiscounted SaaS and EduOSS scenario totals.
                saas_total=s_tot,
                oss_total=o_tot,
                # Record undiscounted hard savings and OMB A-94 PVC savings.
                hard_savings=h_sav,
                hard_savings_pct=h_pct,
                pvc_savings=p_sav,
                pvc_savings_pct=p_pct,
            )
        )

    # Select applicable higher-ed accounting standard for public vs. private sector
    accounting_standard = (
        "GASB Statement No. 96 (Public SBITA right-to-use asset & liability)"
        if config.institution_type == "public"
        # Use FASB ASC 350-40 cloud-hosting standard for private non-profit campuses.
        else "FASB ASC 350-40 (Private cloud hosting arrangement)"
    )
    # Compute non-additive staff capacity reclaim, SBITA share, and ending headcount
    reclaimed_annual = config.reclaimed_compliance_fte * config.analyst_base_salary * (1.0 + config.fringe_rate)
    sbita_share_pct = (100.0 * sbita_total / saas_total) if saas_total > 0 else 0.0
    hc_yr1 = max(1, config.fall_headcount)
    hc_end = max(1, round(config.fall_headcount * ((1.0 + config.annual_enrollment_change) ** (config.horizon_years - 1))))

    # Package all computed tables and metrics into an immutable ScenarioResult
    return ScenarioResult(
        config=config,
        towers=towers,
        # Attach fiscal-year cash-flow schedule and undiscounted SaaS total.
        cash_flows=cash_flows,
        saas_total=saas_total,
        # Attach multi-year EduOSS total and hard-dollar savings metrics.
        oss_total=oss_total,
        hard_savings=hard_savings,
        hard_savings_pct=hard_pct,
        saas_pvc=saas_pvc,
        # Attach OMB A-94 present-value totals and Year-1 one-time outlays.
        oss_pvc=oss_pvc,
        pvc_savings=pvc_savings,
        pvc_savings_pct=pvc_pct,
        saas_one_time_year1=saas_one_time,
        # Attach net/gross OSS CapEx, unapplied grant remainder, and recurring E&G.
        oss_one_time_year1_gross=oss_one_time_gross,
        oss_one_time_year1_net=oss_one_time_net,
        grant_unapplied=grant_unapplied,
        saas_recurring_annual_yr1=saas_rec_yr1,
        # Attach recurring savings, GASB/FASB SBITA exposure, and ending headcount.
        oss_recurring_annual=oss_rec_yr1,
        recurring_eg_annual_savings_yr1=saas_rec_yr1 - oss_rec_yr1,
        saas_sbita_exposure_total=sbita_total,
        saas_sbita_share_pct=sbita_share_pct,
        # Attach per-student recurring unit costs across Year 1 and Year N.
        headcount_end=hc_end,
        saas_cost_per_student_yr1=saas_rec_yr1 / hc_yr1,
        saas_cost_per_student_end=saas_rec_end / hc_end,
        oss_cost_per_student_yr1=oss_rec_yr1 / hc_yr1,
        # Attach accounting label, break-even year, capacity reclaim, and sensitivity band.
        oss_cost_per_student_end=oss_rec_end / hc_end,
        accounting_standard=accounting_standard,
        break_even_year=break_even_year,
        # Include non-additive staff capacity reclaim and 3-scenario sensitivity band.
        reclaimed_capacity_annual_value=reclaimed_annual,
        sensitivity=tuple(sensitivity_rows),
    )


def _usd(amount: float) -> str:
    """Format a dollar value cleanly with sign before the currency symbol.

    Args:
        amount: Dollar amount to format.

    Returns:
        Comma-separated USD string with leading minus sign when negative.
    """
    rounded = round(amount)
    if rounded < 0:
        return f"-${abs(rounded):,}"
    return f"${rounded:,}"


def _signed_usd(amount: float) -> str:
    """Format a signed dollar delta (``+$X`` / ``-$X`` / ``$0``).

    Args:
        amount: Dollar delta value to format.

    Returns:
        Signed comma-separated USD string.
    """
    rounded = round(amount)
    if rounded > 0:
        return f"+${rounded:,}"
    # Format negative deltas cleanly; fall back to '$0' for exact zero
    if rounded < 0:
        return f"-${abs(rounded):,}"
    return "$0"


def format_text(result: ScenarioResult) -> str:
    """Render a clean terminal summary tailored for higher-ed cabinet review.

    Args:
        result: Evaluated ``ScenarioResult`` containing towers, cash flows, and PVC.

    Returns:
        Multi-line terminal report string.
    """
    cfg = result.config
    owned = ", ".join(cfg.already_owned_saas_towers) if cfg.already_owned_saas_towers else "none"
    be_text = f"Year {result.break_even_year} (immediate)" if result.break_even_year == 1 else (
        f"Year {result.break_even_year}" if result.break_even_year else f"> Year {cfg.horizon_years}"
    )

    # Assemble banner and Color-of-Money cabinet summary lines
    lines = [
        f"EduOSS Higher-Ed TCO Scenario: {cfg.label}",
        "=" * 84,
        f"Profile: {cfg.profile_name} | Sector: {cfg.institution_type.title()} | "
        # Display institutional headcount and IR staffing context.
        f"Headcount: ~{cfg.fall_headcount:,} | IR Office: {cfg.ir_team_fte:g} FTE",
        f"Horizon: {cfg.horizon_years} yrs | OMB A-94 Real Discount: {cfg.real_discount_rate * 100:.1f}% | "
        f"Fringe: {cfg.fringe_rate * 100:.0f}% | Already-Owned SaaS: {owned}",
        f"Accounting: {result.accounting_standard}",
        # Start Color-of-Money section comparing one-time vs. recurring E&G.
        "",
        "Color-of-Money Summary (Cabinet Budget View)",
        "-" * 84,
        f"  Year-1 One-Time Outlay     : SaaS {_usd(result.saas_one_time_year1):>11} | "
        # Contrast SaaS SI outlay with net and gross EduOSS Year-1 CapEx.
        f"EduOSS {_usd(result.oss_one_time_year1_net):>11} (gross {_usd(result.oss_one_time_year1_gross)})",
        f"  Recurring Annual E&G (Y1)  : SaaS {_usd(result.saas_recurring_annual_yr1):>11} | "
        f"EduOSS {_usd(result.oss_recurring_annual):>11} | "
        f"Delta {_signed_usd(result.oss_recurring_annual - result.saas_recurring_annual_yr1)}/yr",
        # Display total undiscounted multi-year TCO and percentage hard savings.
        f"  {cfg.horizon_years}-Yr Undiscounted Hard TCO : SaaS {_usd(result.saas_total):>11} | "
        f"EduOSS {_usd(result.oss_total):>11} | "
        f"Savings {_usd(result.hard_savings)} ({result.hard_savings_pct:.1f}%)",
        f"  OMB A-94 Present Value     : SaaS {_usd(result.saas_pvc):>11} | "
        # Display OMB A-94 discounted present-value costs and break-even milestone.
        f"EduOSS {_usd(result.oss_pvc):>11} | "
        f"PV Savings {_usd(result.pvc_savings)} ({result.pvc_savings_pct:.1f}%)",
        f"  Break-Even                 : {be_text}",
        f"  SaaS Subscription Exposure : {_usd(result.saas_sbita_exposure_total)} over {cfg.horizon_years} yrs "
        # Show SBITA/cloud commitment share of total commercial SaaS spend.
        f"({result.saas_sbita_share_pct:.1f}% of SaaS TCO)",
    ]
    # Surface any excess Year-1 grant amount that could not be credited to recurring E&G
    if result.grant_unapplied > 0.0:
        lines.append(
            f"  Unapplied Grant Note       : {_usd(result.grant_unapplied)} exceeded gross Year-1 one-time outlay "
            f"(not credited to recurring E&G)"
        )
    # Blank separator before enrollment or cost-tower tables
    lines.append("")
    # Render enrollment trajectory and per-student unit costs only when headcount change is modeled
    if cfg.annual_enrollment_change != 0.0:
        # Compute commercial SaaS recurring cost-per-student percentage change.
        saas_per_stu_chg = (
            100.0 * (result.saas_cost_per_student_end - result.saas_cost_per_student_yr1)
            / result.saas_cost_per_student_yr1
            # Guard against zero Year-1 SaaS recurring cost per student.
            if result.saas_cost_per_student_yr1 > 0
            else 0.0
        )
        # Compute EduOSS recurring cost-per-student percentage change
        oss_per_stu_chg = (
            100.0 * (result.oss_cost_per_student_end - result.oss_cost_per_student_yr1)
            / result.oss_cost_per_student_yr1
            if result.oss_cost_per_student_yr1 > 0
            # Guard against division by zero when Year-1 EduOSS unit cost is zero.
            else 0.0
        )
        lines.extend(
            [
                f"Enrollment Trajectory & Recurring Unit Cost ({cfg.annual_enrollment_change * 100:+.1f}%/yr Headcount)",
                "-" * 84,
                # Compare Year-1 vs. Year-N headcount and per-student recurring unit costs.
                f"  Projected Headcount        : Y1 {cfg.fall_headcount:,} -> Y{cfg.horizon_years} {result.headcount_end:,}",
                f"  SaaS Recurring / Student   : Y1 ${result.saas_cost_per_student_yr1:,.2f} -> "
                f"Y{cfg.horizon_years} ${result.saas_cost_per_student_end:,.2f} ({saas_per_stu_chg:+.1f}%)",
                f"  EduOSS Recurring / Student : Y1 ${result.oss_cost_per_student_yr1:,.2f} -> "
                # Finish enrollment section with EduOSS per-student cost comparison.
                f"Y{cfg.horizon_years} ${result.oss_cost_per_student_end:,.2f} ({oss_per_stu_chg:+.1f}%)",
                "",
            ]
        )
    # Render TBM full-cost tower table header
    lines.extend(
        [
            f"Full-Cost Towers ({cfg.horizon_years}-Year Constant Dollars)",
            "-" * 84,
            # Align SaaS, EduOSS, and Delta currency columns across TBM rows.
            f"  {'TBM Cost Tower':<46} {'SaaS':>11} {'EduOSS':>11} {'Delta':>12}",
            "-" * 84,
        ]
    )
    # Format each cost tower row and annotate excluded already-owned towers
    for row in result.towers:
        suffix = " (already owned)" if "Excluded" in row.note else ""
        label = (row.label + suffix)[:46]
        # Emit aligned tower row with SaaS, EduOSS, and net delta columns
        lines.append(
            f"  {label:<46} {_usd(row.saas_total):>11} {_usd(row.oss_total):>11} {_signed_usd(row.delta):>12}"
        )
    # Append undiscounted/PVC summary rows and OMB A-94 sensitivity header
    lines.extend(
        [
            "-" * 84,
            f"  {'Total Undiscounted Hard TCO':<46} {_usd(result.saas_total):>11} "
            # Show multi-year undiscounted delta alongside OMB A-94 present-value delta.
            f"{_usd(result.oss_total):>11} {_signed_usd(result.oss_total - result.saas_total):>12}",
            f"  {'OMB A-94 Present Value (' + f'{cfg.real_discount_rate * 100:.1f}%)':<46} "
            f"{_usd(result.saas_pvc):>11} {_usd(result.oss_pvc):>11} "
            # Finish PVC summary row before opening the sensitivity table header.
            f"{_signed_usd(result.oss_pvc - result.saas_pvc):>12}",
            # Start OMB Circular A-94 sensitivity table header.
            "",
            "OMB Circular A-94 Sensitivity Band",
            "-" * 84,
            # Align scenario label and savings columns across sensitivity rows.
            f"  {'Scenario':<32} {'SaaS':>11} {'EduOSS':>11} {'Hard Savings':>14} {'PVC Savings':>13}",
            "-" * 84,
        ]
    )
    # Format Conservative, Base, and High-Growth sensitivity rows
    for s in result.sensitivity:
        lines.append(
            # Align scenario name, total spend, hard savings %, and PVC savings %.
            f"  {s.name:<32} {_usd(s.saas_total):>11} {_usd(s.oss_total):>11} "
            f"{_usd(s.hard_savings) + f' ({s.hard_savings_pct:.1f}%)':>14} "
            # Include discounted OMB A-94 present-value savings and percentage.
            f"{_usd(s.pvc_savings) + f' ({s.pvc_savings_pct:.1f}%)':>13}"
        )
    # Append non-additive staff capacity reclaim footnote
    lines.extend(
        [
            "",
            # Report reclaimed FTE value separately from hard budget savings.
            f"Non-Additive Capacity Reclaim (not added to hard savings): "
            f"{cfg.reclaimed_compliance_fte:g} FTE/yr (~{_usd(result.reclaimed_capacity_annual_value)}/yr equivalent)",
        ]
    )
    return "\n".join(lines)


def format_markdown(result: ScenarioResult) -> str:
    """Render clean, restrained Markdown tables ready for Board Finance Committee memos.

    Args:
        result: Evaluated ``ScenarioResult`` containing towers, cash flows, and PVC.

    Returns:
        Markdown-formatted multi-section summary string.
    """
    # Build scenario metadata bullets and Color-of-Money Markdown summary table.
    cfg = result.config
    owned = ", ".join(cfg.already_owned_saas_towers) if cfg.already_owned_saas_towers else "None"
    # Initialize Markdown output with heading and blank separator line.
    lines = [
        f"## {cfg.label}",
        "",
        # Summarize institutional profile, horizon, discounting, and SBITA exposure.
        f"- Profile: `{cfg.profile_name}` ({cfg.institution_type.title()}, ~{cfg.fall_headcount:,} Fall headcount, {cfg.ir_team_fte:g}-FTE IR office)",
        f"- Horizon & Discounting: {cfg.horizon_years} years at {cfg.real_discount_rate * 100:.1f}% real (OMB Circular A-94); fringe rate {cfg.fringe_rate * 100:.0f}%, real labor growth {cfg.labor_real_growth_rate * 100:+.1f}%/yr",
        f"- Already-Owned Campus SaaS Excluded: {owned}",
        f"- Accounting Treatment: {result.accounting_standard} ({_usd(result.saas_sbita_exposure_total)}, {result.saas_sbita_share_pct:.1f}% of SaaS TCO)",
        # Emit Color-of-Money table separating Year-1 outlays from recurring E&G.
        "",
        "### Color-of-Money Summary (One-Time vs. Recurring E&G Base Budget)",
        "",
        "| Budget Bucket | Enterprise SaaS | EduOSS + Local AI | Annual / Total Delta |",
        # Center-align numeric budget columns while left-aligning bucket labels.
        "| :--- | :---: | :---: | :---: |",
        f"| Year-1 One-Time Outlay (SI / CapEx, net of grants) | {_usd(result.saas_one_time_year1)} | {_usd(result.oss_one_time_year1_net)} | {_signed_usd(result.oss_one_time_year1_net - result.saas_one_time_year1)} |",
        f"| Recurring Annual E&G Base Budget (Year 1) | {_usd(result.saas_recurring_annual_yr1)}/yr | {_usd(result.oss_recurring_annual)}/yr | {_signed_usd(result.oss_recurring_annual - result.saas_recurring_annual_yr1)}/yr |",
        f"| {cfg.horizon_years}-Year Undiscounted Hard TCO | {_usd(result.saas_total)} | {_usd(result.oss_total)} | {_signed_usd(result.oss_total - result.saas_total)} ({result.hard_savings_pct:.1f}% savings) |",
        # Finish Color-of-Money table with OMB Circular A-94 present value comparison.
        f"| OMB A-94 Present Value ({cfg.real_discount_rate * 100:.1f}% real) | {_usd(result.saas_pvc)} | {_usd(result.oss_pvc)} | {_signed_usd(result.oss_pvc - result.saas_pvc)} ({result.pvc_savings_pct:.1f}% PV savings) |",
    ]
    # Add italic note whenever an oversized Year-1 grant was capped at gross one-time CapEx
    if result.grant_unapplied > 0.0:
        lines.extend(
            [
                "",
                f"*Note: {_usd(result.grant_unapplied)} of the one-time grant exceeded gross Year-1 one-time outlay and was not credited against recurring E&G.*",
            ]
        )
    # Render enrollment unit-cost Markdown table when enrollment trajectory is non-zero
    if cfg.annual_enrollment_change != 0.0:
        # Compute commercial SaaS recurring cost-per-student percentage change.
        saas_per_stu_chg = (
            100.0 * (result.saas_cost_per_student_end - result.saas_cost_per_student_yr1)
            / result.saas_cost_per_student_yr1
            # Guard against zero Year-1 SaaS recurring cost per student.
            if result.saas_cost_per_student_yr1 > 0
            else 0.0
        )
        # Compute EduOSS per-student percentage change across the planning horizon
        oss_per_stu_chg = (
            100.0 * (result.oss_cost_per_student_end - result.oss_cost_per_student_yr1)
            / result.oss_cost_per_student_yr1
            if result.oss_cost_per_student_yr1 > 0
            # Guard against division by zero when Year-1 EduOSS unit cost is zero.
            else 0.0
        )
        lines.extend(
            [
                "",
                f"### Enrollment Trajectory & Recurring Unit Cost ({cfg.annual_enrollment_change * 100:+.1f}%/yr Headcount)",
                # Emit per-student recurring cost comparison table across Year 1 and Year N.
                "",
                f"| Metric | Year 1 ({cfg.fall_headcount:,} students) | Year {cfg.horizon_years} ({result.headcount_end:,} students) | Change |",
                "| :--- | :---: | :---: | :---: |",
                # Populate SaaS and EduOSS recurring unit-cost rows.
                f"| Enterprise SaaS Recurring / Student | ${result.saas_cost_per_student_yr1:,.2f} | ${result.saas_cost_per_student_end:,.2f} | {saas_per_stu_chg:+.1f}% |",
                f"| EduOSS Recurring / Student | ${result.oss_cost_per_student_yr1:,.2f} | ${result.oss_cost_per_student_end:,.2f} | {oss_per_stu_chg:+.1f}% |",
            ]
        )
    # Render TBM full-cost tower table header
    lines.extend(
        [
            "",
            f"### {cfg.horizon_years}-Year Full-Cost Towers",
            # Emit 4-column TBM cost-tower Markdown header.
            "",
            f"| TBM Cost Tower | Enterprise SaaS ({cfg.horizon_years}-Yr) | EduOSS + Local AI ({cfg.horizon_years}-Yr) | {cfg.horizon_years}-Yr Delta |",
            "| :--- | :---: | :---: | :---: |",
        ]
    )
    # Render each cost tower row, italicizing already-owned exclusions
    for row in result.towers:
        label = f"{row.label} *(already owned)*" if "Excluded" in row.note else row.label
        lines.append(
            f"| {label} | {_usd(row.saas_total)} | {_usd(row.oss_total)} | {_signed_usd(row.delta)} |"
        )
    # Append undiscounted/PVC totals and sensitivity table header
    lines.extend(
        [
            f"| {cfg.horizon_years}-Year Undiscounted Hard TCO | {_usd(result.saas_total)} | {_usd(result.oss_total)} | {_signed_usd(result.oss_total - result.saas_total)} ({result.hard_savings_pct:.1f}%) |",
            f"| OMB A-94 Present Value ({cfg.real_discount_rate * 100:.1f}%) | {_usd(result.saas_pvc)} | {_usd(result.oss_pvc)} | {_signed_usd(result.oss_pvc - result.saas_pvc)} ({result.pvc_savings_pct:.1f}%) |",
            # Start OMB Circular A-94 3-case sensitivity table.
            "",
            "### OMB Circular A-94 Sensitivity Scenarios",
            # Emit 5-column sensitivity table header.
            "",
            f"| Scenario | {cfg.horizon_years}-Yr SaaS | {cfg.horizon_years}-Yr EduOSS | {cfg.horizon_years}-Yr Hard Savings | OMB A-94 PVC Savings |",
            "| :--- | :---: | :---: | :---: | :---: |",
        ]
    )
    # Render each sensitivity scenario row
    for s in result.sensitivity:
        lines.append(
            f"| {s.name} | {_usd(s.saas_total)} | {_usd(s.oss_total)} | "
            # Format both hard-dollar savings % and OMB A-94 present-value savings %.
            f"{_usd(s.hard_savings)} ({s.hard_savings_pct:.1f}%) | "
            f"{_usd(s.pvc_savings)} ({s.pvc_savings_pct:.1f}%) |"
        )
    # Append non-additive staff capacity reclaim footnote
    lines.extend(
        [
            "",
            f"*Non-additive compliance capacity reclaim (reported separately): {cfg.reclaimed_compliance_fte:g} FTE/yr (~{_usd(result.reclaimed_capacity_annual_value)}/yr equivalent).*",
        ]
    )
    return "\n".join(lines)


def format_comparison(results: list[ScenarioResult], output_format: OutputFormat) -> str:
    """Format side-by-side comparison across multiple higher-ed presets.

    Args:
        results: List of evaluated ``ScenarioResult`` instances to compare.
        output_format: Target rendering format (``"text"``, ``"markdown"``, or ``"json"``).

    Returns:
        Formatted comparison report string.
    """
    if output_format == "json":
        return json.dumps([asdict(r) for r in results], indent=2)

    # Emit 6-column Markdown preset table fitting Cookbook screen-width rules
    if output_format == "markdown":
        lines = [
            "| Institutional Profile | Y1 One-Time (SaaS / OSS) | Recurring E&G Delta | 5-Yr TCO (SaaS / OSS) | 5-Yr Hard Savings | OMB A-94 PVC Savings |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
        ]
        # Format each preset row with Y1 one-time, recurring E&G, and 5-year totals
        for r in results:
            lines.append(
                f"| {r.config.label} | {_usd(r.saas_one_time_year1)} / {_usd(r.oss_one_time_year1_net)} | "
                # Include recurring E&G delta, 5-year TCO pair, hard savings, and PVC savings.
                f"{_signed_usd(r.oss_recurring_annual - r.saas_recurring_annual_yr1)}/yr | "
                f"{_usd(r.saas_total)} / {_usd(r.oss_total)} | "
                f"{_usd(r.hard_savings)} ({r.hard_savings_pct:.1f}%) | "
                f"{_usd(r.pvc_savings)} ({r.pvc_savings_pct:.1f}%) |"
            )
        return "\n".join(lines)

    # Render aligned plain-text comparison table for terminal output
    lines = [
        "Higher-Education TCO Preset Comparison (5-Year Constant Dollars, OMB A-94 Real Discount)",
        "=" * 108,
        # Align column headers for preset name, staffing, Y1 outlay, E&G, and 5-yr totals.
        f"{'Preset':<20} {'IR FTE':>6} {'Y1 One-Time':>12} {'Recurring E&G/yr':>17} {'5-Yr SaaS':>12} {'5-Yr EduOSS':>12} {'5-Yr Savings':>18}",
        "-" * 108,
    ]
    # Emit one aligned row per institutional preset
    for r in results:
        lines.append(
            f"{r.config.profile_name:<20} {r.config.ir_team_fte:>6g} "
            f"{_usd(r.oss_one_time_year1_net):>12} "
            # Format recurring E&G delta, 5-year totals, and percentage hard savings.
            f"{_signed_usd(r.oss_recurring_annual - r.saas_recurring_annual_yr1):>17} "
            f"{_usd(r.saas_total):>12} {_usd(r.oss_total):>12} "
            f"{_usd(r.hard_savings) + f' ({r.hard_savings_pct:.1f}%)':>18}"
        )
    return "\n".join(lines)


def load_config_file(path: Path, base: ScenarioConfig) -> ScenarioConfig:
    """Overlay JSON campus overrides onto a base ``ScenarioConfig``.

    Args:
        path: Path to a JSON file containing ``ScenarioConfig`` field overrides.
        base: Baseline ``ScenarioConfig`` preset receiving the overrides.

    Returns:
        Updated ``ScenarioConfig`` with campus JSON overrides applied.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("JSON config file must contain a top-level object")
    # Fail fast on unrecognized keys to catch typos in campus budget files
    valid_fields = set(asdict(base).keys())
    unknown = sorted(set(raw.keys()) - valid_fields)
    if unknown:
        raise ValueError(f"Unknown config field(s): {unknown}")
    # Normalize JSON array of already-owned towers into an immutable tuple
    if "already_owned_saas_towers" in raw and isinstance(raw["already_owned_saas_towers"], list):
        raw["already_owned_saas_towers"] = tuple(raw["already_owned_saas_towers"])
    return replace(base, **raw)


def _parse_owned_towers(value: str | None) -> tuple[str, ...] | None:
    """Parse a comma-separated list of already-owned SaaS tower keys.

    Args:
        value: Raw CLI flag string, or ``None`` if omitted.

    Returns:
        Tuple of trimmed tower keys, ``()`` for ``"none"``/empty, or ``None``.
    """
    if value is None:
        return None
    stripped = value.strip().lower()
    # Treat 'none' or blank input as clearing all already-owned exclusions
    if stripped in ("", "none"):
        return ()
    return tuple(part.strip() for part in stripped.split(",") if part.strip())


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for standalone higher-ed TCO scenario modeling.

    Returns:
        Configured ``argparse.ArgumentParser`` instance.
    """
    parser = argparse.ArgumentParser(
        description="Higher-Education 5-Year TCO Calculator (EduOSS + Local AI vs. Commercial SaaS)",
    )
    # Register institutional preset selector
    parser.add_argument(
        "--profile",
        choices=tuple(PRESETS.keys()),
        # Default to the canonical regional public university preset.
        default="regional-r2",
        help="Built-in higher-ed institutional preset (default: regional-r2)",
    )
    # Register side-by-side multi-preset comparison switch
    parser.add_argument(
        "--compare-all",
        action="store_true",
        help="Compare all built-in institutional presets side by side",
    )
    # Register JSON campus override input file path
    parser.add_argument(
        "--config",
        type=Path,
        help="Path to a JSON campus override file (applied on top of --profile)",
    )
    # Register JSON baseline export file path
    parser.add_argument(
        "--export-config",
        type=Path,
        help="Write the resolved scenario parameters to a JSON file and exit",
    )
    # Register terminal, Markdown, or JSON output format selector
    parser.add_argument(
        "--format",
        choices=("text", "markdown", "json"),
        # Emit human-readable terminal summary unless Markdown or JSON is requested.
        default="text",
        help="Output format (default: text)",
    )
    # Register public (GASB 96) vs. private (FASB ASC 350-40) sector flag
    parser.add_argument(
        "--institution-type",
        choices=("public", "private"),
        help="Accounting & governance sector: public (GASB 96) or private (FASB ASC 350-40)",
    )
    # Register already-owned campus/system SaaS exclusion list
    parser.add_argument(
        "--already-own",
        help=f"Comma-separated SaaS towers already covered by campus/system contracts ({', '.join(VALID_SAAS_TOWERS)}, or 'none')",
    )
    # Register horizon, OMB A-94 discount rate, fringe, and real wage growth levers
    parser.add_argument("--years", type=int, help="Analysis horizon in years (1-15, default: 5)")
    parser.add_argument("--discount-rate", type=float, help="OMB A-94 real discount rate (e.g., 0.03)")
    parser.add_argument("--fringe-rate", type=float, help="Institutional fringe/benefits rate (e.g., 0.38)")
    parser.add_argument("--labor-real-growth", type=float, help="Annual real above-CPI labor growth rate (default: 0.0)")
    # Register SaaS EDU discount, real escalation, SI fee, and BI viewer expansion levers
    parser.add_argument("--edu-discount", type=float, help="SaaS EDU consortium discount rate (e.g., 0.20)")
    parser.add_argument("--saas-escalator", type=float, help="Annual real above-CPI SaaS renewal escalator (e.g., 0.035)")
    parser.add_argument("--saas-si", type=float, help="Year-1 commercial SaaS Systems Integrator fee")
    parser.add_argument("--viewers", type=int, help="Incremental campus BI viewers in Years 2+ (Deans, Chairs, Advisors)")
    # Register internal engineering, SaaS administration, and Central IT staffing levers
    parser.add_argument("--oss-eng-fte", type=float, help="Internal EduOSS Data/Analytics Engineering FTE")
    parser.add_argument("--oss-eng-base", type=float, help="Base salary (excluding fringe) for EduOSS engineering FTE")
    parser.add_argument("--saas-admin-fte", type=float, help="Internal SaaS Platform Administration FTE")
    parser.add_argument("--central-it-oss-fte", type=float, help="Central IT shared ops FTE for EduOSS")
    # Register OSS VM compute, hiring-lag contractor backfill, risk contingency, and AI hardware levers
    parser.add_argument("--oss-vm-annual", type=float, help="Annual EduOSS compute/VM spend (e.g., on-prem vs. cloud IaaS)")
    parser.add_argument("--oss-y1-contractor", type=float, help="One-time Year-1 implementation contractor / hiring-lag backfill")
    parser.add_argument("--contingency-rate", type=float, help="OSS non-labor risk contingency rate (e.g., 0.10 to 0.20)")
    parser.add_argument("--ai-hardware", type=float, help="Year-1 CapEx for local AI hardware (0 to disable)")
    # Register Year-1 capital grant offset and parallel shadow-run overlap flags
    parser.add_argument("--one-time-grant", type=float, help="Year-1 capital reserve / Title III / modernization grant offset")
    parser.add_argument("--parallel-run-terms", type=int, help="Planned Tick-Tock parallel shadow-run & backfill overlap terms (e.g., 2 for Term 2 Tock + Term 3)")
    # Register academic term cadence and enrollment trajectory unit-cost flags
    parser.add_argument("--terms-per-year", type=int, help="Major academic terms per fiscal year for overlap proration (conservative default: 2 semesters/yr)")
    parser.add_argument("--enrollment-change", type=float, help="Annual headcount change rate (e.g., -0.03 for -3%%/yr decline) to track $/student")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the standalone TCO calculator CLI and emit formatted scenario results.

    Args:
        argv: Optional argument list overriding ``sys.argv[1:]``.

    Returns:
        Exit status code (``0`` on success).
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    # Run all four built-in presets side by side when --compare-all is requested
    if args.compare_all:
        results = [evaluate_scenario(PRESETS[name]) for name in PRESETS]
        print(format_comparison(results, args.format))
        return 0

    # Load selected institutional preset and apply optional JSON campus config
    cfg = PRESETS[args.profile]
    if args.config is not None:
        cfg = load_config_file(args.config, cfg)

    # Apply sector type and already-owned SaaS tower overrides from CLI flags.
    if args.institution_type is not None:
        cfg = replace(cfg, institution_type=str(args.institution_type))
    # Parse comma-separated already-owned tower overrides if provided on CLI.
    parsed_owned = _parse_owned_towers(args.already_own)
    if parsed_owned is not None:
        cfg = replace(cfg, already_owned_saas_towers=parsed_owned)
        # Scale Year-1 SaaS SI fee proportionally when not explicitly overridden.
        if args.saas_si is None:
            # Sum full commercial software baseline across all SBITA-covered towers.
            full_sw = sum(
                float(getattr(cfg, f"saas_{t}_annual")) for t in SOFTWARE_SBITA_TOWERS
            )
            # Sum remaining commercial software towers not covered by campus agreements
            active_sw = sum(
                float(getattr(cfg, f"saas_{t}_annual"))
                for t in SOFTWARE_SBITA_TOWERS
                if t not in parsed_owned
            )
            # Round proportional SI fee to the nearest $500
            if full_sw > 0:
                cfg = replace(
                    cfg,
                    saas_si_year1=round((cfg.saas_si_year1 * (active_sw / full_sw)) / 500.0) * 500.0,
                )
    # Apply planning horizon and OMB A-94 real discount rate overrides.
    if args.years is not None:
        cfg = replace(cfg, horizon_years=int(args.years))
    if args.discount_rate is not None:
        cfg = replace(cfg, real_discount_rate=float(args.discount_rate))
    # Apply institutional fringe rate and real wage growth overrides.
    if args.fringe_rate is not None:
        cfg = replace(cfg, fringe_rate=float(args.fringe_rate))
    if args.labor_real_growth is not None:
        cfg = replace(cfg, labor_real_growth_rate=float(args.labor_real_growth))
    # Apply SaaS EDU consortium discount and real annual renewal escalator overrides.
    if args.edu_discount is not None:
        cfg = replace(cfg, saas_edu_discount_rate=float(args.edu_discount))
    if args.saas_escalator is not None:
        cfg = replace(cfg, saas_annual_escalator=float(args.saas_escalator))
    # Apply Year-1 commercial SI fee and Year 2+ BI viewer count overrides.
    if args.saas_si is not None:
        cfg = replace(cfg, saas_si_year1=float(args.saas_si))
    if args.viewers is not None:
        cfg = replace(cfg, saas_extra_viewers=int(args.viewers))
    # Apply internal EduOSS data engineering FTE and base salary overrides.
    if args.oss_eng_fte is not None:
        cfg = replace(cfg, oss_eng_fte=float(args.oss_eng_fte))
    if args.oss_eng_base is not None:
        cfg = replace(cfg, oss_eng_base_salary=float(args.oss_eng_base))
    # Apply commercial SaaS admin FTE and Central IT support FTE overrides.
    if args.saas_admin_fte is not None:
        cfg = replace(cfg, saas_admin_fte=float(args.saas_admin_fte))
    if args.central_it_oss_fte is not None:
        cfg = replace(cfg, central_it_oss_fte=float(args.central_it_oss_fte))
    # Apply EduOSS VM compute and Year-1 implementation contractor overrides.
    if args.oss_vm_annual is not None:
        cfg = replace(cfg, oss_vm_annual=float(args.oss_vm_annual))
    if args.oss_y1_contractor is not None:
        cfg = replace(cfg, oss_y1_contractor=float(args.oss_y1_contractor))
    # Apply non-labor risk contingency and Year-1 local AI hardware overrides.
    if args.contingency_rate is not None:
        cfg = replace(cfg, oss_contingency_rate=float(args.contingency_rate))
    if args.ai_hardware is not None:
        cfg = replace(cfg, oss_ai_hardware_year1=float(args.ai_hardware))
    # Apply Year-1 capital/grant offset and Tick-Tock parallel shadow-run overlap overrides.
    if args.one_time_grant is not None:
        cfg = replace(cfg, oss_one_time_grant_offset=float(args.one_time_grant))
    if args.parallel_run_terms is not None:
        cfg = replace(cfg, parallel_run_terms=int(args.parallel_run_terms))
    # Apply academic term cadence and enrollment headcount trajectory overrides.
    if args.terms_per_year is not None:
        cfg = replace(cfg, terms_per_year=int(args.terms_per_year))
    if args.enrollment_change is not None:
        cfg = replace(cfg, annual_enrollment_change=float(args.enrollment_change))

    # Validate the resolved configuration before exporting or evaluating scenarios.
    cfg.validate()

    # Export resolved JSON campus configuration and exit early when requested
    if args.export_config is not None:
        payload = asdict(cfg)
        payload["already_owned_saas_towers"] = list(cfg.already_owned_saas_towers)
        # Write pretty-printed JSON config file with trailing newline
        args.export_config.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"Exported scenario config to {args.export_config}")
        return 0

    # Evaluate scenario and emit output in JSON, Markdown, or plain-text format
    result = evaluate_scenario(cfg)
    if args.format == "json":
        print(json.dumps(asdict(result), indent=2))
    # Emit Markdown tables or terminal summary
    elif args.format == "markdown":
        print(format_markdown(result))
    else:
        print(format_text(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
