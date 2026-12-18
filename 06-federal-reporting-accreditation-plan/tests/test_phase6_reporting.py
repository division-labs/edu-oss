"""Verification tests for Phase 6 State SLDS 10-rule edit checks, SEM forecast, and Evidence-as-Code."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_state_slds_10_rule_edit_checks_pass_and_catch_violations() -> None:
    mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "state_slds" / "state_slds_export.py"))
    psv_path = mod["export_slds_pipe_delimited"]("20253")
    assert psv_path.exists()
    receipt = json.loads((psv_path.parent / "state_slds_20253_edit_checks.json").read_text(encoding="utf-8"))
    assert len(receipt["checks"]) == 10
    assert receipt["all_passed"] is True

    bad_rows = [
        {
            "person_id": "P1",
            "term_code": "BADTERM",
            "student_campus_code": "INVALID",
            "career_code": "UG",
            "admit_type_code": "FTFT",
            "cip_code_6": "123",
            "attempted_credits": 45.0,
            "ipeds_race_ethnicity_code": 99,
            "sex_code": "Z",
        }
    ]
    bad_checks = {c["rule_id"]: c for c in mod["run_10_rule_edit_checks"](bad_rows, expected_control_headcount=2)}
    assert bad_checks["SLDS-03"]["passed"] is False
    assert bad_checks["SLDS-04"]["passed"] is False
    assert bad_checks["SLDS-06"]["passed"] is False
    assert bad_checks["SLDS-10"]["passed"] is False


def test_sem_5yr_forecast_scenarios() -> None:
    mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "sem_forecast" / "sem_cohort_forecast.py"))
    out_path = mod["main"]()
    payload = json.loads(out_path.read_text(encoding="utf-8"))
    rows = payload["forecast"]
    assert len(rows) == 15
    target_yr5 = next(r for r in rows if r["scenario"] == "Target" and r["academic_year"] == 2030)
    down_yr5 = next(r for r in rows if r["scenario"] == "Downside" and r["academic_year"] == 2030)
    assert target_yr5["projected_headcount"] > down_yr5["projected_headcount"]
    assert target_yr5["projected_net_tuition_usd"] > down_yr5["projected_net_tuition_usd"]


def test_accreditation_evidence_matrix_rendered() -> None:
    mod = runpy.run_path(
        str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "dbt_marts" / "render_accreditation_matrix.py")
    )
    mod["main"]()
    md = (REPO_ROOT / "06-federal-reporting-accreditation-plan" / "Accreditation-Evidence-Matrix.md").read_text(
        encoding="utf-8"
    )
    assert "mart_ipeds_fall_enrollment_gr" in md
    assert "mart_ipeds_ef_key_value_upload" in md
    assert "mart_cds_enrollment_admissions" in md


def test_nsc_studenttracker_request_and_return_audit() -> None:
    mod = runpy.run_path(
        str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "nsc" / "nsc_studenttracker_exchange.py")
    )
    req_path = mod["generate_nsc_request_file"]("20203")
    lines = req_path.read_text(encoding="utf-8").strip().splitlines()
    assert lines[0].startswith("H1\t")
    assert lines[-1] == f"T1\t{len(lines)}"
    assert all(line.startswith("D1\t") for line in lines[1:-1])

    audit_path = mod["validate_nsc_return_file"]()
    audit = json.loads(audit_path.read_text(encoding="utf-8"))
    assert audit["passed"] is True
    assert audit["total_records"] > 0


def test_export_all_reporting_packages_and_sed_gating(tmp_path: Path) -> None:
    mod = runpy.run_path(
        str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "exports" / "export_reporting_packages.py")
    )
    out_default = tmp_path / "default_pkg"
    manifest_default = json.loads(
        mod["export_all_reporting_packages"](out_dir=out_default, include_restricted_sed=False).read_text(
            encoding="utf-8"
        )
    )
    files_default = {a["file"] for a in manifest_default["artifacts"]}
    assert "ipeds_dcs_batch_upload.txt" in files_default
    assert "cgs_graduate_survey.csv" in files_default
    assert "usnews_statistical_survey.json" in files_default
    assert "nsf_sed_summary.json" in files_default
    assert "cds_complete_sections.json" in files_default
    assert "cupahr_faculty_survey.csv" in files_default
    assert "delaware_cost_study.csv" in files_default
    assert "sam_outcomes.csv" in files_default
    assert "nsf_sed_doctoral_roster_RESTRICTED.csv" not in files_default

    dcs_lines = (out_default / "ipeds_dcs_batch_upload.txt").read_text(encoding="utf-8").splitlines()
    assert any("SURVSECT=IC|" in line for line in dcs_lines)
    assert any("SURVSECT=ADM|" in line for line in dcs_lines)
    assert any("SURVSECT=EF1|" in line for line in dcs_lines)
    assert any("SURVSECT=E12|" in line for line in dcs_lines)
    assert any("SURVSECT=C|" in line for line in dcs_lines)

    out_sed = tmp_path / "with_sed"
    manifest_sed = json.loads(
        mod["export_all_reporting_packages"](out_dir=out_sed, include_restricted_sed=True).read_text(
            encoding="utf-8"
        )
    )
    files_sed = {a["file"] for a in manifest_sed["artifacts"]}
    assert "nsf_sed_doctoral_roster_RESTRICTED.csv" in files_sed
