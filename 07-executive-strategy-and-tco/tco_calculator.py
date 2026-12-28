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
        """Validate domain constraints and parameter ranges.

        Raises:
            ValueError: If any rate, horizon, tower key, or numeric field is out of bounds.
        """
        # Enforce supported public (GASB 96) vs. private (FASB ASC 350-40) sector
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
            "fall_headcount",  # Campus enrollment headcount
            "ir_team_fte",  # Central IR office FTE
            "saas_compute_annual",  # Cloud DW annual spend
            "saas_dr_storage_annual",  # Off-site WORM DR annual spend
            "saas_ingestion_annual",  # Commercial ELT connector spend
            "saas_orchestration_annual",  # Commercial dbt/orchestrator spend
            "saas_catalog_annual",  # Commercial governance catalog spend
            "saas_bi_annual",  # Commercial BI base licensing spend
            "saas_itsm_annual",  # Commercial ITSM/KB/PM spend
            "saas_ai_annual",  # Commercial enterprise AI seat spend
            "saas_si_year1",  # Year-1 commercial SI fee
            "saas_training_annual",  # Annual SaaS user training spend
            "saas_extra_viewers",  # Incremental campus BI viewer count
            "saas_viewer_annual_cost",  # Annual marginal BI viewer price
            "oss_vm_annual",  # On-prem or VPC VM annual spend
            "oss_dr_storage_annual",  # Off-site S3/WORM DR annual spend
            "oss_ai_hardware_year1",  # Year-1 local Ollama hardware CapEx
            "oss_y1_contractor",  # Optional Year-1 hiring-lag backfill
            "oss_training_annual",  # Annual OSS engineering upskilling
            "oss_one_time_grant_offset",  # Year-1 capital reserve / grant offset
            "oss_eng_fte",  # Internal EduOSS engineering FTE
            "oss_eng_base_salary",  # Engineering base salary before fringe
            "saas_admin_fte",  # Commercial SaaS admin FTE
            "saas_admin_base_salary",  # SaaS admin base salary before fringe
            "central_it_oss_fte",  # Shared Central IT ops FTE (OSS)
            "central_it_saas_fte",  # Shared Central IT ops FTE (SaaS)
            "central_it_base_salary",  # Central IT base salary before fringe
            "reclaimed_compliance_fte",  # Non-additive compliance FTE reclaim
            "analyst_base_salary",  # IR analyst base salary before fringe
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
    # Zero out any commercial tower already funded under a campus/system master agreement
    if tower in config.already_owned_saas_towers:
        return 0.0
    # Map each canonical tower identifier to its annual Year-1 commercial rate
    mapping = {
        "compute": config.saas_compute_annual,  # Cloud DW spend
        "dr_storage": config.saas_dr_storage_annual,  # WORM DR backup spend
        "ingestion": config.saas_ingestion_annual,  # CDC/ELT connector spend
        "orchestration": config.saas_orchestration_annual,  # Transformation/orchestration spend
        "catalog": config.saas_catalog_annual,  # Governance catalog spend
        "bi": config.saas_bi_annual,  # Commercial BI licensing
        "itsm": config.saas_itsm_annual,  # Commercial ITSM/KB licensing
        "ai": config.saas_ai_annual,  # Commercial enterprise AI seats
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
    # Validate inputs and compute fringe and EDU consortium discount multipliers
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
                year=idx,  # Fiscal year index
                saas_cost=s_cf,  # Commercial SaaS annual outlay
                oss_cost=o_cf,  # EduOSS annual outlay
                annual_savings=diff,  # Net annual hard savings
                cumulative_savings=cum,  # Cumulative hard savings through Year idx
            )
        )

    # Map multi-year EduOSS non-labor totals across TBM cost towers
    oss_tower_totals = {
        "compute": config.oss_vm_annual * years,  # Dual-server or VPC VM compute
        "dr_storage": config.oss_dr_storage_annual * years,  # S3 Object-Lock WORM DR
        "ingestion": 0.0,  # OSS dlt / Debezium ($0 license)
        "orchestration": 0.0,  # OSS dbt Core + Dagster ($0 license)
        "catalog": 0.0,  # OSS OpenMetadata ($0 license)
        "bi": 0.0,  # OSS Apache Superset ($0 license)
        "itsm": 0.0,  # OSS Frappe + Zensical ($0 license)
        "ai": config.oss_ai_hardware_year1,  # Year-1 local Ollama AI node CapEx
    }
    # Build side-by-side TBM comparison rows for each infrastructure and software tower
    tower_rows: list[TowerRow] = []
    for key in VALID_SAAS_TOWERS:
        s_val = tower_saas_totals[key]
        o_val = oss_tower_totals[key]
        # Flag towers excluded due to existing campus/system master agreements
        note = "Excluded (already owned on campus)" if key in config.already_owned_saas_towers else ""
        tower_rows.append(
            TowerRow(
                key=key,  # Canonical tower key
                label=TOWER_LABELS[key],  # TBM tower display name
                saas_total=s_val,  # Horizon SaaS total
                oss_total=o_val,  # Horizon EduOSS total
                delta=o_val - s_val,  # EduOSS minus SaaS delta
                note=note,  # Exclusion annotation if already owned
            )
        )

    # Append internal platform engineering vs. commercial SaaS administration labor row
    tower_rows.append(
        TowerRow(
            key="platform_labor",  # Internal platform labor tower
            label=f"Internal Platform Labor (incl. {config.fringe_rate * 100:.0f}% fringe)",
            saas_total=labor_saas_total,  # Commercial SaaS admin labor
            oss_total=labor_oss_total,  # Internal OSS engineering labor
            delta=labor_oss_total - labor_saas_total,  # Incremental labor cost
            note=f"{config.saas_admin_fte:g} FTE SaaS vs. {config.oss_eng_fte:g} FTE OSS",
        )
    )

    # Append Central IT shared infrastructure and security operations row
    tower_rows.append(
        TowerRow(
            key="central_it",  # Shared Central IT operations tower
            label="Central IT Shared Infra & Security Ops",
            saas_total=it_saas_total,  # SaaS Central IT allocation
            oss_total=it_oss_total,  # OSS Central IT allocation
            delta=it_oss_total - it_saas_total,  # Incremental Central IT ops cost
            note=f"{config.central_it_saas_fte:g} FTE vs. {config.central_it_oss_fte:g} FTE",
        )
    )

    # Append Year-1 implementation (SI vs. hiring-lag contractor) and ongoing training row
    impl_saas = config.saas_si_year1 + config.saas_training_annual * years
    impl_oss = config.oss_y1_contractor + config.oss_training_annual * years
    tower_rows.append(
        TowerRow(
            key="implementation_training",  # Implementation and staff upskilling tower
            label="Implementation (SI / Backfill) & Upskilling",
            saas_total=impl_saas,  # Commercial SI + training total
            oss_total=impl_oss,  # Optional backfill contractor + training total
            delta=impl_oss - impl_saas,  # Net implementation delta
            note="",  # Standard row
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
    tower_rows.append(
        TowerRow(
            key="contingency",  # OSS non-labor risk contingency tower
            label=f"Risk Contingency ({config.oss_contingency_rate * 100:.0f}% of OSS Non-Labor)",
            saas_total=0.0,  # SaaS risk modeled via escalation sensitivity
            oss_total=contingency_oss,  # Total multi-year OSS contingency reserve
            delta=contingency_oss,  # Net contingency addition
            note="",  # Standard row
        )
    )

    # Include Year-1 capital reserve or Title III / modernization grant offset when active
    if grant_applied > 0.0:
        tower_rows.append(
            TowerRow(
                key="grant_offset",  # One-time grant credit tower
                label="Year-1 Capital Reserve / Grant Offset",
                saas_total=0.0,  # Not applied to commercial SaaS
                oss_total=-grant_applied,  # Credit reducing net OSS Year-1 outlay
                delta=-grant_applied,  # Net savings increase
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
        tuple(tower_rows),  # TBM cost tower rows
        tuple(yearly_rows),  # Annual cash-flow schedule
        saas_total,  # Undiscounted SaaS total
        oss_total,  # Undiscounted EduOSS total
        saas_pvc,  # Discounted SaaS PVC
        oss_pvc,  # Discounted EduOSS PVC
        config.saas_si_year1,  # Year-1 SaaS SI outlay
        oss_one_time_gross,  # Gross Year-1 OSS one-time outlay
        oss_one_time_net,  # Net Year-1 OSS one-time outlay after grant
        grant_unapplied,  # Excess grant not credited to recurring E&G
        saas_recurring_yr1,  # Year-1 SaaS recurring E&G spend
        saas_recurring_end,  # Final-year SaaS recurring E&G spend
        oss_recurring_yr1,  # Year-1 EduOSS recurring E&G spend
        oss_recurring_end,  # Final-year EduOSS recurring E&G spend
        sbita_total,  # Total multi-year commercial subscription exposure
        break_even_year,  # First year cumulative savings >= 0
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
        towers,  # TBM tower breakdown
        cash_flows,  # Fiscal year schedule
        saas_total,  # Undiscounted SaaS total
        oss_total,  # Undiscounted EduOSS total
        saas_pvc,  # Discounted SaaS PVC
        oss_pvc,  # Discounted EduOSS PVC
        saas_one_time,  # Year-1 SaaS SI fee
        oss_one_time_gross,  # Gross Year-1 OSS one-time outlay
        oss_one_time_net,  # Net Year-1 OSS one-time outlay
        grant_unapplied,  # Unapplied grant remainder
        saas_rec_yr1,  # Year-1 SaaS recurring E&G
        saas_rec_end,  # Final-year SaaS recurring E&G
        oss_rec_yr1,  # Year-1 EduOSS recurring E&G
        oss_rec_end,  # Final-year EduOSS recurring E&G
        sbita_total,  # Commercial subscription lock-in total
        break_even_year,  # Cumulative break-even year
    ) = _evaluate_core(config)

    # Compute hard and present-value savings percentages
    hard_savings = saas_total - oss_total
    hard_pct = (100.0 * hard_savings / saas_total) if saas_total > 0 else 0.0
    pvc_savings = saas_pvc - oss_pvc
    pvc_pct = (100.0 * pvc_savings / saas_pvc) if saas_pvc > 0 else 0.0

    # Build incremental Conservative stress config (steeper EDU discount + extra OSS engineering)
    conservative_cfg = replace(
        config,
        saas_edu_discount_rate=min(0.60, config.saas_edu_discount_rate + config.stress_edu_discount_rate),
        oss_eng_fte=config.oss_eng_fte + config.stress_extra_oss_eng_fte,
    )
    # Build incremental High-Growth stress config (above-CPI SaaS renewal hikes + BI viewers)
    high_growth_cfg = replace(
        config,  # Active scenario base
        saas_annual_escalator=min(0.15, config.saas_annual_escalator + config.high_growth_saas_escalator),
        saas_extra_viewers=config.saas_extra_viewers + (  # Add incremental campus viewers if BI not owned
            0 if "bi" in config.already_owned_saas_towers else config.high_growth_extra_viewers
        ),
    )

    # Evaluate Conservative, Base, and High-Growth sensitivity cases
    sensitivity_rows: list[SensitivityRow] = []
    for name, sub_cfg in (
        ("Conservative Stress Test", conservative_cfg),  # Downside OSS stress
        ("Base Case", config),  # Active base scenario
        ("High-Growth / Viewer Expansion", high_growth_cfg),  # Upside SaaS escalation stress
    ):
        # Compute totals and savings percentages for this sensitivity branch
        _, _, s_tot, o_tot, s_pv, o_pv, *_ = _evaluate_core(sub_cfg)
        h_sav = s_tot - o_tot
        h_pct = (100.0 * h_sav / s_tot) if s_tot > 0 else 0.0
        # Compute OMB A-94 present-value savings percentage
        p_sav = s_pv - o_pv
        p_pct = (100.0 * p_sav / s_pv) if s_pv > 0 else 0.0
        sensitivity_rows.append(
            SensitivityRow(
                name=name,  # Scenario label
                saas_total=s_tot,  # Horizon SaaS total
                oss_total=o_tot,  # Horizon EduOSS total
                hard_savings=h_sav,  # Undiscounted savings
                hard_savings_pct=h_pct,  # Undiscounted savings %
                pvc_savings=p_sav,  # OMB A-94 PVC savings
                pvc_savings_pct=p_pct,  # OMB A-94 PVC savings %
            )
        )

    # Select applicable higher-ed accounting standard for public vs. private sector
    accounting_standard = (
        "GASB Statement No. 96 (Public SBITA right-to-use asset & liability)"
        if config.institution_type == "public"
        else "FASB ASC 350-40 (Private cloud hosting arrangement)"
    )
    # Compute non-additive staff capacity reclaim, SBITA share, and ending headcount
    reclaimed_annual = config.reclaimed_compliance_fte * config.analyst_base_salary * (1.0 + config.fringe_rate)
    sbita_share_pct = (100.0 * sbita_total / saas_total) if saas_total > 0 else 0.0
    hc_yr1 = max(1, config.fall_headcount)
    hc_end = max(1, round(config.fall_headcount * ((1.0 + config.annual_enrollment_change) ** (config.horizon_years - 1))))

    # Package all computed tables and metrics into an immutable ScenarioResult
    return ScenarioResult(
        config=config,  # Input scenario parameters
        towers=towers,  # TBM cost towers
        cash_flows=cash_flows,  # Fiscal year cash flows
        saas_total=saas_total,  # Undiscounted SaaS total
        oss_total=oss_total,  # Undiscounted EduOSS total
        hard_savings=hard_savings,  # Undiscounted hard savings
        hard_savings_pct=hard_pct,  # Undiscounted savings %
        saas_pvc=saas_pvc,  # Discounted SaaS PVC
        oss_pvc=oss_pvc,  # Discounted EduOSS PVC
        pvc_savings=pvc_savings,  # Discounted PVC savings
        pvc_savings_pct=pvc_pct,  # Discounted PVC savings %
        saas_one_time_year1=saas_one_time,  # Year-1 SaaS SI outlay
        oss_one_time_year1_gross=oss_one_time_gross,  # Gross Year-1 OSS one-time outlay
        oss_one_time_year1_net=oss_one_time_net,  # Net Year-1 OSS one-time outlay
        grant_unapplied=grant_unapplied,  # Unapplied Year-1 grant amount
        saas_recurring_annual_yr1=saas_rec_yr1,  # Year-1 SaaS recurring E&G
        oss_recurring_annual=oss_rec_yr1,  # Year-1 EduOSS recurring E&G
        recurring_eg_annual_savings_yr1=saas_rec_yr1 - oss_rec_yr1,  # Year-1 recurring E&G savings
        saas_sbita_exposure_total=sbita_total,  # Total commercial SBITA exposure
        saas_sbita_share_pct=sbita_share_pct,  # Commercial SBITA share of SaaS TCO
        headcount_end=hc_end,  # Projected final-year Fall headcount
        saas_cost_per_student_yr1=saas_rec_yr1 / hc_yr1,  # Year-1 SaaS recurring cost/student
        saas_cost_per_student_end=saas_rec_end / hc_end,  # Final-year SaaS recurring cost/student
        oss_cost_per_student_yr1=oss_rec_yr1 / hc_yr1,  # Year-1 OSS recurring cost/student
        oss_cost_per_student_end=oss_rec_end / hc_end,  # Final-year OSS recurring cost/student
        accounting_standard=accounting_standard,  # GASB 96 or FASB ASC 350-40 label
        break_even_year=break_even_year,  # First break-even fiscal year
        reclaimed_capacity_annual_value=reclaimed_annual,  # Non-additive capacity value
        sensitivity=tuple(sensitivity_rows),  # 3-case OMB A-94 sensitivity band
    )


def _usd(amount: float) -> str:
    """Format a dollar value cleanly with sign before the currency symbol.

    Args:
        amount: Dollar amount to format.

    Returns:
        Formatted USD string rounded to the nearest whole dollar.
    """
    # Place minus sign before currency symbol for negative dollar amounts
    rounded = round(amount)
    if rounded < 0:
        return f"-${abs(rounded):,}"
    return f"${rounded:,}"


def _signed_usd(amount: float) -> str:
    """Format a signed dollar delta (+$X / -$X / $0).

    Args:
        amount: Signed dollar delta to format.

    Returns:
        Signed USD string with explicit leading ``+`` or ``-`` sign.
    """
    # Prefix positive deltas with '+' and negative deltas with '-'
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
        result: Evaluated ``ScenarioResult`` to format.

    Returns:
        Multi-line plain-text report suitable for terminal output.
    """
    # Extract profile metadata and human-readable break-even summary
    cfg = result.config
    owned = ", ".join(cfg.already_owned_saas_towers) if cfg.already_owned_saas_towers else "none"
    be_text = f"Year {result.break_even_year} (immediate)" if result.break_even_year == 1 else (
        f"Year {result.break_even_year}" if result.break_even_year else f"> Year {cfg.horizon_years}"
    )

    # Assemble banner and Color-of-Money cabinet summary lines
    lines = [
        f"EduOSS Higher-Ed TCO Scenario: {cfg.label}",  # Scenario banner
        "=" * 84,  # Section rule
        f"Profile: {cfg.profile_name} | Sector: {cfg.institution_type.title()} | "  # Profile metadata
        f"Headcount: ~{cfg.fall_headcount:,} | IR Office: {cfg.ir_team_fte:g} FTE",  # Enrollment & IR size
        f"Horizon: {cfg.horizon_years} yrs | OMB A-94 Real Discount: {cfg.real_discount_rate * 100:.1f}% | "  # Discounting
        f"Fringe: {cfg.fringe_rate * 100:.0f}% | Already-Owned SaaS: {owned}",  # Fringe & exclusions
        f"Accounting: {result.accounting_standard}",  # GASB 96 / FASB standard
        "",  # Spacer
        "Color-of-Money Summary (Cabinet Budget View)",  # Summary heading
        "-" * 84,  # Divider
        f"  Year-1 One-Time Outlay     : SaaS {_usd(result.saas_one_time_year1):>11} | "  # One-time SaaS SI
        f"EduOSS {_usd(result.oss_one_time_year1_net):>11} (gross {_usd(result.oss_one_time_year1_gross)})",  # One-time OSS CapEx
        f"  Recurring Annual E&G (Y1)  : SaaS {_usd(result.saas_recurring_annual_yr1):>11} | "  # Recurring SaaS E&G
        f"EduOSS {_usd(result.oss_recurring_annual):>11} | "  # Recurring OSS E&G
        f"Delta {_signed_usd(result.oss_recurring_annual - result.saas_recurring_annual_yr1)}/yr",  # Annual E&G relief
        f"  {cfg.horizon_years}-Yr Undiscounted Hard TCO : SaaS {_usd(result.saas_total):>11} | "  # Undiscounted SaaS
        f"EduOSS {_usd(result.oss_total):>11} | "  # Undiscounted OSS
        f"Savings {_usd(result.hard_savings)} ({result.hard_savings_pct:.1f}%)",  # Undiscounted savings
        f"  OMB A-94 Present Value     : SaaS {_usd(result.saas_pvc):>11} | "  # Discounted SaaS PVC
        f"EduOSS {_usd(result.oss_pvc):>11} | "  # Discounted OSS PVC
        f"PV Savings {_usd(result.pvc_savings)} ({result.pvc_savings_pct:.1f}%)",  # Discounted PV savings
        f"  Break-Even                 : {be_text}",  # Cumulative break-even year
        f"  SaaS Subscription Exposure : {_usd(result.saas_sbita_exposure_total)} over {cfg.horizon_years} yrs "  # SBITA exposure
        f"({result.saas_sbita_share_pct:.1f}% of SaaS TCO)",  # SBITA lock-in share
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
        saas_per_stu_chg = (
            100.0 * (result.saas_cost_per_student_end - result.saas_cost_per_student_yr1)  # SaaS unit delta
            / result.saas_cost_per_student_yr1  # Divided by Year-1 SaaS unit cost
            if result.saas_cost_per_student_yr1 > 0  # Guard divide-by-zero
            else 0.0  # Zero fallback
        )
        # Compute EduOSS recurring cost-per-student percentage change
        oss_per_stu_chg = (
            100.0 * (result.oss_cost_per_student_end - result.oss_cost_per_student_yr1)  # OSS unit delta
            / result.oss_cost_per_student_yr1  # Divided by Year-1 OSS unit cost
            if result.oss_cost_per_student_yr1 > 0  # Guard divide-by-zero
            else 0.0  # Zero fallback
        )
        lines.extend(
            [
                f"Enrollment Trajectory & Recurring Unit Cost ({cfg.annual_enrollment_change * 100:+.1f}%/yr Headcount)",
                "-" * 84,  # Section rule
                f"  Projected Headcount        : Y1 {cfg.fall_headcount:,} -> Y{cfg.horizon_years} {result.headcount_end:,}",
                f"  SaaS Recurring / Student   : Y1 ${result.saas_cost_per_student_yr1:,.2f} -> "  # Year-1 SaaS unit cost
                f"Y{cfg.horizon_years} ${result.saas_cost_per_student_end:,.2f} ({saas_per_stu_chg:+.1f}%)",  # Year-N SaaS unit cost
                f"  EduOSS Recurring / Student : Y1 ${result.oss_cost_per_student_yr1:,.2f} -> "  # Year-1 OSS unit cost
                f"Y{cfg.horizon_years} ${result.oss_cost_per_student_end:,.2f} ({oss_per_stu_chg:+.1f}%)",  # Year-N OSS unit cost
                "",  # Spacer
            ]
        )
    # Render TBM full-cost tower table header
    lines.extend(
        [
            f"Full-Cost Towers ({cfg.horizon_years}-Year Constant Dollars)",  # Tower section heading
            "-" * 84,  # Top border
            f"  {'TBM Cost Tower':<46} {'SaaS':>11} {'EduOSS':>11} {'Delta':>12}",  # Column headers
            "-" * 84,  # Header divider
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
            "-" * 84,  # Subtotal rule
            f"  {'Total Undiscounted Hard TCO':<46} {_usd(result.saas_total):>11} "  # Undiscounted row
            f"{_usd(result.oss_total):>11} {_signed_usd(result.oss_total - result.saas_total):>12}",  # Undiscounted delta
            f"  {'OMB A-94 Present Value (' + f'{cfg.real_discount_rate * 100:.1f}%)':<46} "  # PVC row label
            f"{_usd(result.saas_pvc):>11} {_usd(result.oss_pvc):>11} "  # PVC figures
            f"{_signed_usd(result.oss_pvc - result.saas_pvc):>12}",  # PVC delta
            "",  # Spacer
            "OMB Circular A-94 Sensitivity Band",  # Sensitivity heading
            "-" * 84,  # Top border
            f"  {'Scenario':<32} {'SaaS':>11} {'EduOSS':>11} {'Hard Savings':>14} {'PVC Savings':>13}",  # Headers
            "-" * 84,  # Header divider
        ]
    )
    # Format Conservative, Base, and High-Growth sensitivity rows
    for s in result.sensitivity:
        lines.append(
            f"  {s.name:<32} {_usd(s.saas_total):>11} {_usd(s.oss_total):>11} "  # Scenario totals
            f"{_usd(s.hard_savings) + f' ({s.hard_savings_pct:.1f}%)':>14} "  # Hard savings
            f"{_usd(s.pvc_savings) + f' ({s.pvc_savings_pct:.1f}%)':>13}"  # PVC savings
        )
    # Append non-additive staff capacity reclaim footnote
    lines.extend(
        [
            "",  # Spacer
            f"Non-Additive Capacity Reclaim (not added to hard savings): "  # Footnote lead-in
            f"{cfg.reclaimed_compliance_fte:g} FTE/yr (~{_usd(result.reclaimed_capacity_annual_value)}/yr equivalent)",
        ]
    )
    return "\n".join(lines)


def format_markdown(result: ScenarioResult) -> str:
    """Render clean, restrained Markdown tables ready for Board Finance Committee memos.

    Args:
        result: Evaluated ``ScenarioResult`` to serialize as Markdown.

    Returns:
        Markdown document fragment with Color-of-Money, tower, and sensitivity tables.
    """
    # Build scenario metadata bullets and Color-of-Money Markdown table
    cfg = result.config
    owned = ", ".join(cfg.already_owned_saas_towers) if cfg.already_owned_saas_towers else "None"
    lines = [
        f"## {cfg.label}",  # Scenario heading
        "",  # Blank separator
        f"- Profile: `{cfg.profile_name}` ({cfg.institution_type.title()}, ~{cfg.fall_headcount:,} Fall headcount, {cfg.ir_team_fte:g}-FTE IR office)",
        f"- Horizon & Discounting: {cfg.horizon_years} years at {cfg.real_discount_rate * 100:.1f}% real (OMB Circular A-94); fringe rate {cfg.fringe_rate * 100:.0f}%, real labor growth {cfg.labor_real_growth_rate * 100:+.1f}%/yr",
        f"- Already-Owned Campus SaaS Excluded: {owned}",  # Excluded master agreements
        f"- Accounting Treatment: {result.accounting_standard} ({_usd(result.saas_sbita_exposure_total)}, {result.saas_sbita_share_pct:.1f}% of SaaS TCO)",
        "",  # Blank separator
        "### Color-of-Money Summary (One-Time vs. Recurring E&G Base Budget)",  # Budget section
        "",  # Blank separator
        "| Budget Bucket | Enterprise SaaS | EduOSS + Local AI | Annual / Total Delta |",  # Table headers
        "| :--- | :---: | :---: | :---: |",  # Alignment row
        f"| Year-1 One-Time Outlay (SI / CapEx, net of grants) | {_usd(result.saas_one_time_year1)} | {_usd(result.oss_one_time_year1_net)} | {_signed_usd(result.oss_one_time_year1_net - result.saas_one_time_year1)} |",
        f"| Recurring Annual E&G Base Budget (Year 1) | {_usd(result.saas_recurring_annual_yr1)}/yr | {_usd(result.oss_recurring_annual)}/yr | {_signed_usd(result.oss_recurring_annual - result.saas_recurring_annual_yr1)}/yr |",
        f"| {cfg.horizon_years}-Year Undiscounted Hard TCO | {_usd(result.saas_total)} | {_usd(result.oss_total)} | {_signed_usd(result.oss_total - result.saas_total)} ({result.hard_savings_pct:.1f}% savings) |",
        f"| OMB A-94 Present Value ({cfg.real_discount_rate * 100:.1f}% real) | {_usd(result.saas_pvc)} | {_usd(result.oss_pvc)} | {_signed_usd(result.oss_pvc - result.saas_pvc)} ({result.pvc_savings_pct:.1f}% PV savings) |",
    ]
    # Add italic note whenever an oversized Year-1 grant was capped at gross one-time CapEx
    if result.grant_unapplied > 0.0:
        lines.extend(
            [
                "",  # Spacer
                f"*Note: {_usd(result.grant_unapplied)} of the one-time grant exceeded gross Year-1 one-time outlay and was not credited against recurring E&G.*",
            ]
        )
    # Render enrollment unit-cost Markdown table when enrollment trajectory is non-zero
    if cfg.annual_enrollment_change != 0.0:
        saas_per_stu_chg = (
            100.0 * (result.saas_cost_per_student_end - result.saas_cost_per_student_yr1)  # SaaS unit delta
            / result.saas_cost_per_student_yr1  # Year-1 SaaS denominator
            if result.saas_cost_per_student_yr1 > 0  # Guard zero
            else 0.0  # Zero fallback
        )
        # Compute EduOSS per-student percentage change across the planning horizon
        oss_per_stu_chg = (
            100.0 * (result.oss_cost_per_student_end - result.oss_cost_per_student_yr1)  # OSS unit delta
            / result.oss_cost_per_student_yr1  # Year-1 OSS denominator
            if result.oss_cost_per_student_yr1 > 0  # Guard zero
            else 0.0  # Zero fallback
        )
        lines.extend(
            [
                "",  # Spacer
                f"### Enrollment Trajectory & Recurring Unit Cost ({cfg.annual_enrollment_change * 100:+.1f}%/yr Headcount)",
                "",  # Spacer
                f"| Metric | Year 1 ({cfg.fall_headcount:,} students) | Year {cfg.horizon_years} ({result.headcount_end:,} students) | Change |",
                "| :--- | :---: | :---: | :---: |",  # Table alignment
                f"| Enterprise SaaS Recurring / Student | ${result.saas_cost_per_student_yr1:,.2f} | ${result.saas_cost_per_student_end:,.2f} | {saas_per_stu_chg:+.1f}% |",
                f"| EduOSS Recurring / Student | ${result.oss_cost_per_student_yr1:,.2f} | ${result.oss_cost_per_student_end:,.2f} | {oss_per_stu_chg:+.1f}% |",
            ]
        )
    # Render TBM full-cost tower table header
    lines.extend(
        [
            "",  # Spacer
            f"### {cfg.horizon_years}-Year Full-Cost Towers",  # Tower heading
            "",  # Spacer
            f"| TBM Cost Tower | Enterprise SaaS ({cfg.horizon_years}-Yr) | EduOSS + Local AI ({cfg.horizon_years}-Yr) | {cfg.horizon_years}-Yr Delta |",
            "| :--- | :---: | :---: | :---: |",  # Table alignment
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
            "",  # Spacer
            "### OMB Circular A-94 Sensitivity Scenarios",  # Sensitivity heading
            "",  # Spacer
            f"| Scenario | {cfg.horizon_years}-Yr SaaS | {cfg.horizon_years}-Yr EduOSS | {cfg.horizon_years}-Yr Hard Savings | OMB A-94 PVC Savings |",
            "| :--- | :---: | :---: | :---: | :---: |",  # Table alignment
        ]
    )
    # Render each sensitivity scenario row
    for s in result.sensitivity:
        lines.append(
            f"| {s.name} | {_usd(s.saas_total)} | {_usd(s.oss_total)} | "  # Scenario totals
            f"{_usd(s.hard_savings)} ({s.hard_savings_pct:.1f}%) | "  # Undiscounted savings
            f"{_usd(s.pvc_savings)} ({s.pvc_savings_pct:.1f}%) |"  # Discounted PVC savings
        )
    # Append non-additive staff capacity reclaim footnote
    lines.extend(
        [
            "",  # Spacer
            f"*Non-additive compliance capacity reclaim (reported separately): {cfg.reclaimed_compliance_fte:g} FTE/yr (~{_usd(result.reclaimed_capacity_annual_value)}/yr equivalent).*",
        ]
    )
    return "\n".join(lines)


def format_comparison(results: list[ScenarioResult], output_format: OutputFormat) -> str:
    """Format side-by-side comparison across multiple higher-ed presets.

    Args:
        results: List of evaluated ``ScenarioResult`` instances to compare.
        output_format: Target output format (``text``, ``markdown``, or ``json``).

    Returns:
        Formatted comparison output string.
    """
    # Emit structured JSON list when machine-readable output is requested
    if output_format == "json":
        return json.dumps([asdict(r) for r in results], indent=2)

    # Emit 6-column Markdown preset table fitting Cookbook screen-width rules
    if output_format == "markdown":
        lines = [
            "| Institutional Profile | Y1 One-Time (SaaS / OSS) | Recurring E&G Delta | 5-Yr TCO (SaaS / OSS) | 5-Yr Hard Savings | OMB A-94 PVC Savings |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",  # Alignment row
        ]
        # Format each preset row with Y1 one-time, recurring E&G, and 5-year totals
        for r in results:
            lines.append(
                f"| {r.config.label} | {_usd(r.saas_one_time_year1)} / {_usd(r.oss_one_time_year1_net)} | "
                f"{_signed_usd(r.oss_recurring_annual - r.saas_recurring_annual_yr1)}/yr | "  # Recurring E&G delta
                f"{_usd(r.saas_total)} / {_usd(r.oss_total)} | "  # 5-Yr TCO pair
                f"{_usd(r.hard_savings)} ({r.hard_savings_pct:.1f}%) | "  # Hard savings
                f"{_usd(r.pvc_savings)} ({r.pvc_savings_pct:.1f}%) |"  # OMB A-94 PVC savings
            )
        return "\n".join(lines)

    # Render aligned plain-text comparison table for terminal output
    lines = [
        "Higher-Education TCO Preset Comparison (5-Year Constant Dollars, OMB A-94 Real Discount)",
        "=" * 108,  # Top rule
        f"{'Preset':<20} {'IR FTE':>6} {'Y1 One-Time':>12} {'Recurring E&G/yr':>17} {'5-Yr SaaS':>12} {'5-Yr EduOSS':>12} {'5-Yr Savings':>18}",
        "-" * 108,  # Header divider
    ]
    # Emit one aligned row per institutional preset
    for r in results:
        lines.append(
            f"{r.config.profile_name:<20} {r.config.ir_team_fte:>6g} "  # Preset name and IR FTE
            f"{_usd(r.oss_one_time_year1_net):>12} "  # Net Year-1 OSS outlay
            f"{_signed_usd(r.oss_recurring_annual - r.saas_recurring_annual_yr1):>17} "  # Recurring E&G delta
            f"{_usd(r.saas_total):>12} {_usd(r.oss_total):>12} "  # 5-Yr SaaS and EduOSS totals
            f"{_usd(r.hard_savings) + f' ({r.hard_savings_pct:.1f}%)':>18}"  # 5-Yr savings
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
    # Parse campus override JSON and require a top-level object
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
        value: Raw CLI string (e.g., ``'bi,itsm'`` or ``'none'``), or ``None``.

    Returns:
        Tuple of normalized tower keys, or ``None`` if flag was omitted.
    """
    # Distinguish omitted flag (None) from explicit reset ('none' or '')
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
        Configured ``argparse.ArgumentParser`` with preset, config, and cost-driver flags.
    """
    # Create top-level CLI parser for standalone higher-ed TCO scenarios
    parser = argparse.ArgumentParser(
        description="Higher-Education 5-Year TCO Calculator (EduOSS + Local AI vs. Commercial SaaS)",
    )
    # Register institutional preset selector
    parser.add_argument(
        "--profile",  # Built-in Carnegie tier preset
        choices=tuple(PRESETS.keys()),  # Supported presets
        default="regional-r2",  # Default Regional/R2 baseline
        help="Built-in higher-ed institutional preset (default: regional-r2)",
    )
    # Register side-by-side multi-preset comparison switch
    parser.add_argument(
        "--compare-all",  # Compare all presets together
        action="store_true",  # Boolean switch
        help="Compare all built-in institutional presets side by side",
    )
    # Register JSON campus override input file path
    parser.add_argument(
        "--config",  # Campus JSON override file
        type=Path,  # Filesystem path
        help="Path to a JSON campus override file (applied on top of --profile)",
    )
    # Register JSON baseline export file path
    parser.add_argument(
        "--export-config",  # Write resolved parameters as JSON
        type=Path,  # Destination path
        help="Write the resolved scenario parameters to a JSON file and exit",
    )
    # Register terminal, Markdown, or JSON output format selector
    parser.add_argument(
        "--format",  # Output format flag
        choices=("text", "markdown", "json"),  # Supported renderers
        default="text",  # Human-readable terminal default
        help="Output format (default: text)",
    )
    # Register public (GASB 96) vs. private (FASB ASC 350-40) sector flag
    parser.add_argument(
        "--institution-type",  # Accounting sector
        choices=("public", "private"),  # Public or private
        help="Accounting & governance sector: public (GASB 96) or private (FASB ASC 350-40)",
    )
    # Register already-owned campus/system SaaS exclusion list
    parser.add_argument(
        "--already-own",  # Comma-separated excluded SaaS towers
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
    """CLI entrypoint for standalone higher-ed TCO scenario analysis.

    Args:
        argv: Optional CLI argument list; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit status code (``0`` on success).
    """
    # Parse CLI arguments and handle --compare-all shortcut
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

    # Collect CLI overrides; scale Year-1 SI proportionally if --already-own is passed without --saas-si
    overrides: dict[str, object] = {}
    if args.institution_type is not None:
        overrides["institution_type"] = args.institution_type
    # Parse comma-separated already-owned campus contract exclusions
    parsed_owned = _parse_owned_towers(args.already_own)
    if parsed_owned is not None:
        overrides["already_owned_saas_towers"] = parsed_owned
        # Adjust SaaS Year-1 SI to match the active share of commercial software towers
        if args.saas_si is None:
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
                overrides["saas_si_year1"] = round((cfg.saas_si_year1 * (active_sw / full_sw)) / 500.0) * 500.0
    # Apply horizon, real discount rate, institutional fringe, and real wage growth overrides
    if args.years is not None:
        overrides["horizon_years"] = args.years
    if args.discount_rate is not None:
        overrides["real_discount_rate"] = args.discount_rate
    # Apply fringe and real above-CPI labor growth overrides
    if args.fringe_rate is not None:
        overrides["fringe_rate"] = args.fringe_rate
    if args.labor_real_growth is not None:
        overrides["labor_real_growth_rate"] = args.labor_real_growth
    # Apply commercial EDU discount and real SaaS renewal escalator overrides
    if args.edu_discount is not None:
        overrides["saas_edu_discount_rate"] = args.edu_discount
    if args.saas_escalator is not None:
        overrides["saas_annual_escalator"] = args.saas_escalator
    # Apply explicit SaaS SI fee and campus BI viewer count overrides
    if args.saas_si is not None:
        overrides["saas_si_year1"] = args.saas_si
    if args.viewers is not None:
        overrides["saas_extra_viewers"] = args.viewers
    # Apply internal OSS engineering FTE and base salary overrides
    if args.oss_eng_fte is not None:
        overrides["oss_eng_fte"] = args.oss_eng_fte
    if args.oss_eng_base is not None:
        overrides["oss_eng_base_salary"] = args.oss_eng_base
    # Apply commercial SaaS admin and Central IT shared ops FTE overrides
    if args.saas_admin_fte is not None:
        overrides["saas_admin_fte"] = args.saas_admin_fte
    if args.central_it_oss_fte is not None:
        overrides["central_it_oss_fte"] = args.central_it_oss_fte
    # Apply OSS compute VM and Year-1 hiring-lag contractor overrides
    if args.oss_vm_annual is not None:
        overrides["oss_vm_annual"] = args.oss_vm_annual
    if args.oss_y1_contractor is not None:
        overrides["oss_y1_contractor"] = args.oss_y1_contractor
    # Apply OSS risk contingency and local Ollama hardware CapEx overrides
    if args.contingency_rate is not None:
        overrides["oss_contingency_rate"] = args.contingency_rate
    if args.ai_hardware is not None:
        overrides["oss_ai_hardware_year1"] = args.ai_hardware
    # Apply Year-1 capital grant offset and Tick-Tock parallel shadow-run overrides
    if args.one_time_grant is not None:
        overrides["oss_one_time_grant_offset"] = args.one_time_grant
    if args.parallel_run_terms is not None:
        overrides["parallel_run_terms"] = args.parallel_run_terms
    # Apply academic term cadence and annual enrollment trajectory overrides
    if args.terms_per_year is not None:
        overrides["terms_per_year"] = args.terms_per_year
    if args.enrollment_change is not None:
        overrides["annual_enrollment_change"] = args.enrollment_change

    # Merge collected overrides and validate final scenario constraints
    if overrides:
        cfg = replace(cfg, **overrides)  # type: ignore[arg-type]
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
