"""Unit tests for the standalone higher-education 5-Year TCO scenario calculator."""

from __future__ import annotations

from dataclasses import replace
import importlib.util
import json
import math
from pathlib import Path
import sys
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CALC_PATH = REPO_ROOT / "07-executive-strategy-and-tco" / "tco_calculator.py"


def _load_calculator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("eduoss_tco_calculator", CALC_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tco = _load_calculator()


def test_regional_r2_matches_documented_omb_a94_baseline() -> None:
    res = tco.evaluate_scenario(tco.PRESETS["regional-r2"])

    assert math.isclose(res.saas_total, 2_541_250.0, rel_tol=0.0, abs_tol=1e-6)
    assert math.isclose(res.oss_total, 1_261_450.0, rel_tol=0.0, abs_tol=1e-6)
    assert math.isclose(res.hard_savings, 1_279_800.0, rel_tol=0.0, abs_tol=1e-6)
    assert round(res.saas_pvc) == 2_330_657
    assert round(res.oss_pvc) == 1_155_837
    assert round(res.pvc_savings) == 1_174_820
    assert res.break_even_year == 1
    assert math.isclose(res.saas_one_time_year1, 55_000.0, abs_tol=1e-6)
    assert math.isclose(res.oss_one_time_year1_net, 7_700.0, abs_tol=1e-6)
    assert math.isclose(res.saas_recurring_annual_yr1, 497_250.0, abs_tol=1e-6)
    assert math.isclose(res.oss_recurring_annual, 250_750.0, abs_tol=1e-6)
    assert math.isclose(res.saas_sbita_exposure_total, 1_800_000.0, abs_tol=1e-6)
    assert "GASB Statement No. 96" in res.accounting_standard

    sens = {row.name: row for row in res.sensitivity}
    assert round(sens["Conservative Stress Test"].hard_savings) == 569_800
    assert round(sens["Conservative Stress Test"].pvc_savings) == 524_502
    assert round(sens["High-Growth / Viewer Expansion"].saas_total) == 2_743_738


def test_brownfield_excludes_already_owned_campus_bi_and_itsm() -> None:
    base = tco.evaluate_scenario(tco.PRESETS["regional-r2"])
    brownfield = tco.evaluate_scenario(tco.PRESETS["brownfield-campus"])

    # BI ($350k) + ITSM ($210k) + proportional SI reduction ($17k) = $577k removed from SaaS
    assert math.isclose(base.saas_total - brownfield.saas_total, 577_000.0, abs_tol=1e-6)
    assert math.isclose(
        base.saas_sbita_exposure_total - brownfield.saas_sbita_exposure_total,
        560_000.0,
        abs_tol=1e-6,
    )
    assert math.isclose(brownfield.oss_total, base.oss_total, abs_tol=1e-6)
    assert brownfield.hard_savings > 0


def test_onprem_ods_baseline_computes_conservative_positive_savings() -> None:
    base = tco.evaluate_scenario(tco.PRESETS["regional-r2"])
    onprem = tco.evaluate_scenario(tco.PRESETS["onprem-ods"])

    # Includes 2-term Tick-Tock parallel overlap at 2 semesters/yr (1.0 full year = +$151,000 in Year 1)
    assert math.isclose(onprem.oss_total, base.oss_total + 151_000.0, abs_tol=1e-6)
    assert math.isclose(onprem.saas_total, 1_727_500.0, abs_tol=1e-6)
    assert math.isclose(onprem.hard_savings, 315_050.0, abs_tol=1e-6)
    assert round(onprem.pvc_savings) == 280_948
    assert onprem.hard_savings < base.hard_savings
    assert onprem.break_even_year == 2
    assert any(row.key == "parallel_run_overlap" and math.isclose(row.oss_total, 151_000.0, abs_tol=1e-6) for row in onprem.towers)


def test_parallel_run_overlap_prorates_across_terms_and_multiyear_spill() -> None:
    # 3 overlap terms at 2 semesters/yr = 1.5 years (1.0 yr in Y1 + 0.5 yr in Y2)
    cfg = replace(tco.PRESETS["onprem-ods"], parallel_run_terms=3, terms_per_year=2)
    res = tco.evaluate_scenario(cfg)
    overlap_row = next(r for r in res.towers if r.key == "parallel_run_overlap")
    assert math.isclose(overlap_row.oss_total, 151_000.0 * 1.5, abs_tol=1e-6)
    # Year 2 cash flow absorbs the remaining 0.5 yr ($75,500) of incumbent overlap
    assert math.isclose(res.cash_flows[1].oss_cost, 250_750.0 + 75_500.0, abs_tol=1e-6)

    # 2 overlap terms at 3 terms/yr (quarters or summer-inclusive) = 2/3 yr overlap
    cfg_3t = replace(tco.PRESETS["onprem-ods"], parallel_run_terms=2, terms_per_year=3)
    res_3t = tco.evaluate_scenario(cfg_3t)
    overlap_3t = next(r for r in res_3t.towers if r.key == "parallel_run_overlap")
    assert math.isclose(overlap_3t.oss_total, 151_000.0 * (2.0 / 3.0), abs_tol=1e-6)


def test_fringe_rate_private_accounting_and_grant_offset() -> None:
    cfg = replace(
        tco.PRESETS["small-college"],
        institution_type="private",
        fringe_rate=0.45,
        oss_one_time_grant_offset=50_000.0,
    )
    res = tco.evaluate_scenario(cfg)

    assert "FASB ASC 350-40" in res.accounting_standard
    # Grant offset is capped at gross Year-1 CapEx ($4,000 + $400 = $4,400) and reports unapplied balance
    assert math.isclose(res.oss_one_time_year1_gross, 4_400.0, abs_tol=1e-6)
    assert math.isclose(res.oss_one_time_year1_net, 0.0, abs_tol=1e-6)
    assert math.isclose(res.grant_unapplied, 45_600.0, abs_tol=1e-6)
    assert "Unapplied Grant Note" in tco.format_text(res)
    assert "not credited against recurring E&G" in tco.format_markdown(res)


def test_json_config_roundtrip_and_cli_formats(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg_file = tmp_path / "campus.json"
    assert tco.main(["--profile", "r1-system", "--fringe-rate", "0.40", "--export-config", str(cfg_file)]) == 0
    exported = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert exported["profile_name"] == "r1-system"
    assert math.isclose(exported["fringe_rate"], 0.40, abs_tol=1e-9)

    assert tco.main(["--config", str(cfg_file), "--already-own", "itsm", "--format", "json"]) == 0
    out_json = json.loads(capsys.readouterr().out.split("\n", 1)[1])
    assert out_json["config"]["already_owned_saas_towers"] == ["itsm"]
    assert out_json["hard_savings"] > 0

    assert tco.main(["--compare-all", "--format", "markdown"]) == 0
    md_out = capsys.readouterr().out
    assert "| Institutional Profile |" in md_out
    assert "Brownfield" in md_out


def test_validation_rejects_unknown_tower_and_negative_values() -> None:
    bad_tower = replace(tco.PRESETS["regional-r2"], already_owned_saas_towers=("unknown_tool",))
    with pytest.raises(ValueError, match="Unknown already-owned SaaS tower"):
        tco.evaluate_scenario(bad_tower)

    bad_fte = replace(tco.PRESETS["regional-r2"], oss_eng_fte=-0.5)
    with pytest.raises(ValueError, match="must be non-negative"):
        tco.evaluate_scenario(bad_fte)


def test_real_world_cost_drivers_contractor_cloud_vm_contingency_and_enrollment_cliff() -> None:
    cfg = replace(
        tco.PRESETS["regional-r2"],
        oss_vm_annual=28_000.0,
        oss_y1_contractor=45_000.0,
        oss_contingency_rate=0.15,
        saas_annual_escalator=0.06,
        annual_enrollment_change=-0.03,
    )
    res = tco.evaluate_scenario(cfg)

    # Year-1 one-time includes AI hardware ($7k) + contractor ($45k) + 15% contingency = $59,800
    assert math.isclose(res.oss_one_time_year1_net, 52_000.0 * 1.15, abs_tol=1e-6)
    # Declining enrollment (-3%/yr over 4 intervals) reduces headcount and raises per-student cost
    assert res.headcount_end < cfg.fall_headcount
    assert res.saas_cost_per_student_end > res.saas_cost_per_student_yr1
    assert res.oss_cost_per_student_end < res.saas_cost_per_student_end
    rendered = tco.format_text(res)
    assert "Enrollment Trajectory & Recurring Unit Cost" in rendered
    rendered_md = tco.format_markdown(res)
    assert "### Enrollment Trajectory & Recurring Unit Cost" in rendered_md


def test_sensitivity_no_collapse_one_year_unit_cost_and_real_labor_growth() -> None:
    # 1. Brownfield with pre-applied escalator still produces three distinct sensitivity scenarios
    cfg = replace(
        tco.PRESETS["brownfield-campus"],
        saas_annual_escalator=0.035,
        labor_real_growth_rate=0.02,
    )
    res = tco.evaluate_scenario(cfg)
    sens = {row.name: row for row in res.sensitivity}
    assert sens["Conservative Stress Test"].hard_savings < sens["Base Case"].hard_savings
    assert sens["High-Growth / Viewer Expansion"].hard_savings > sens["Base Case"].hard_savings
    # Real labor growth increases OSS labor above flat 5-yr baseline ($1,050,000)
    labor_row = next(r for r in res.towers if r.key == "platform_labor")
    assert labor_row.oss_total > 1_050_000.0

    # 2. One-year horizon compares recurring-to-recurring (never mixing Year-1 SI into end unit cost)
    one_yr = tco.evaluate_scenario(replace(tco.PRESETS["regional-r2"], horizon_years=1))
    assert math.isclose(one_yr.saas_cost_per_student_yr1, one_yr.saas_cost_per_student_end, abs_tol=1e-9)
    assert math.isclose(one_yr.oss_cost_per_student_yr1, one_yr.oss_cost_per_student_end, abs_tol=1e-9)
