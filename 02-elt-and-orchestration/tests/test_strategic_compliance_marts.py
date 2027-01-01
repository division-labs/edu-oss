"""Independent mathematical and dbt verification for all 6 #286 institutional compliance & planning Gold marts."""

from __future__ import annotations

import csv
import math
import os
import subprocess
import sys
from pathlib import Path

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
DBT_DIR = ELT_ROOT / "university_analytics"
COLLECTOR_PKG_ROOT = REPO_ROOT / "modules" / "public-collector"
for p in (ELT_ROOT, COLLECTOR_PKG_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


def _dbt_bin() -> str:
    venv_dbt = REPO_ROOT / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("dbt.exe" if os.name == "nt" else "dbt")
    return str(venv_dbt) if venv_dbt.exists() else "dbt"


def _seed_minimal_lakehouse(db_path: Path, bench_dir: Path) -> None:
    """Populate realistic raw_sis and verified raw_public tables for end-to-end dbt Gold verification."""
    from orchestration.assets_public_enrichment import load_verified_public_benchmarks_to_duckdb
    from public_collector.collector import collect_public_enrichment
    from public_collector.contracts import PublicCollectorConfig

    collect_public_enrichment(PublicCollectorConfig(mode="cached", output_dir=bench_dir))
    load_verified_public_benchmarks_to_duckdb(bench_dir, db_path)

    con = duckdb.connect(str(db_path))
    try:
        con.execute("CREATE SCHEMA IF NOT EXISTS raw_sis;")
        con.execute(
            """
            CREATE OR REPLACE TABLE raw_sis.ref_terms (
                term_code VARCHAR, term_name VARCHAR, academic_year INTEGER, term_seq INTEGER,
                start_date DATE, end_date DATE, census_date DATE
            );
            INSERT INTO raw_sis.ref_terms VALUES
                ('20243', 'Fall 2024', 2025, 1, DATE '2024-08-26', DATE '2024-12-13', DATE '2024-09-09'),
                ('20253', 'Fall 2025', 2026, 1, DATE '2025-08-25', DATE '2025-12-12', DATE '2025-09-08');

            CREATE OR REPLACE TABLE raw_sis.ref_reg_status_codes (
                reg_status_code VARCHAR, counts_as_enrolled BOOLEAN, counts_in_census BOOLEAN, counts_as_withdrawal BOOLEAN
            );
            INSERT INTO raw_sis.ref_reg_status_codes VALUES
                ('ENRL', TRUE, TRUE, FALSE),
                ('WDRW', FALSE, TRUE, TRUE);

            CREATE OR REPLACE TABLE raw_sis.ref_grade_codes (
                grade_code VARCHAR, grade_points DOUBLE, counts_in_gpa BOOLEAN, counts_as_earned BOOLEAN, counts_as_dfw BOOLEAN
            );
            INSERT INTO raw_sis.ref_grade_codes VALUES
                ('A', 4.0, TRUE, TRUE, FALSE),
                ('B', 3.0, TRUE, TRUE, FALSE),
                ('D', 1.0, TRUE, TRUE, TRUE),
                ('F', 0.0, TRUE, FALSE, TRUE),
                ('W', NULL, FALSE, FALSE, TRUE);

            CREATE OR REPLACE TABLE raw_sis.sis_course_catalog (
                course_id INTEGER, subject_code VARCHAR, course_number VARCHAR, course_title VARCHAR,
                college_code VARCHAR, dept_code VARCHAR, course_level_code VARCHAR, cip_code_6 VARCHAR,
                is_gateway_course BOOLEAN, is_gen_ed BOOLEAN, is_developmental BOOLEAN
            );
            INSERT INTO raw_sis.sis_course_catalog VALUES
                (1, 'MATH', '0095', 'Developmental Algebra', 'ARTS', 'MATH', 'DEV', '27.0101', FALSE, FALSE, TRUE),
                (2, 'MATH', '1410', 'Calculus I', 'ARTS', 'MATH', 'UG', '27.0101', TRUE, TRUE, FALSE),
                (3, 'CSCI', '1100', 'Intro to Computer Science', 'ENG', 'CS', 'UG', '11.0701', TRUE, FALSE, FALSE),
                (4, 'DATA', '5100', 'Statistical Computing', 'ENG', 'CS', 'GR', '30.7001', FALSE, FALSE, FALSE);

            CREATE OR REPLACE TABLE raw_sis.sis_class_sections (
                term_code VARCHAR, crn VARCHAR, course_id INTEGER, class_campus_code VARCHAR,
                instructional_method_code VARCHAR, component_code VARCHAR, is_primary_component BOOLEAN,
                session_code VARCHAR, combined_section_id VARCHAR, is_combined_primary BOOLEAN
            );
            INSERT INTO raw_sis.sis_class_sections VALUES
                ('20253', '10001', 1, 'CAMP_01', 'IN_PERSON', 'LEC', TRUE, 'REG', NULL, TRUE),
                ('20253', '10002', 2, 'CAMP_01', 'IN_PERSON', 'LEC', TRUE, 'REG', NULL, TRUE),
                ('20253', '10003', 2, 'CAMP_ONL', 'ONLINE', 'LEC', TRUE, 'REG', NULL, TRUE),
                ('20253', '10004', 3, 'CAMP_01', 'IN_PERSON', 'LEC', TRUE, 'REG', NULL, TRUE);

            CREATE OR REPLACE TABLE raw_sis.sis_student_registrations (
                person_id INTEGER, career_id INTEGER, term_code VARCHAR, crn VARCHAR,
                reg_status_code VARCHAR, credit_hours_billed DOUBLE, grade_mode_code VARCHAR,
                midterm_grade VARCHAR, final_grade VARCHAR, amended_grade VARCHAR,
                amended_grade_at TIMESTAMP, amended_grade_by VARCHAR, repeat_status_code VARCHAR,
                enrolled_at TIMESTAMP, dropped_at TIMESTAMP, withdrawn_at TIMESTAMP,
                last_attendance_date DATE, is_frozen BOOLEAN
            );
            INSERT INTO raw_sis.sis_student_registrations VALUES
                (101, 1, '20253', '10001', 'ENRL', 3.0, 'STD', 'D', 'F', NULL, NULL, NULL, NULL, TIMESTAMP '2025-08-20', NULL, NULL, NULL, TRUE),
                (102, 2, '20253', '10002', 'ENRL', 4.0, 'STD', 'A', 'A', NULL, NULL, NULL, NULL, TIMESTAMP '2025-08-20', NULL, NULL, NULL, TRUE),
                (103, 3, '20253', '10002', 'ENRL', 4.0, 'STD', 'B', 'B', NULL, NULL, NULL, NULL, TIMESTAMP '2025-08-20', NULL, NULL, NULL, TRUE),
                (104, 4, '20253', '10003', 'ENRL', 4.0, 'STD', 'D', 'F', NULL, NULL, NULL, NULL, TIMESTAMP '2025-08-20', NULL, NULL, NULL, TRUE),
                (105, 5, '20253', '10003', 'ENRL', 4.0, 'STD', 'B', 'B', NULL, NULL, NULL, NULL, TIMESTAMP '2025-08-20', NULL, NULL, NULL, TRUE),
                (102, 2, '20253', '10004', 'ENRL', 3.0, 'STD', 'A', 'A', NULL, NULL, NULL, NULL, TIMESTAMP '2025-08-20', NULL, NULL, NULL, TRUE);

            CREATE OR REPLACE TABLE raw_sis.sis_section_instructors (
                term_code VARCHAR, crn VARCHAR, person_id INTEGER, instructional_role_code VARCHAR,
                is_primary_instructor BOOLEAN, responsibility_pct DOUBLE, workload_fte DOUBLE
            );
            INSERT INTO raw_sis.sis_section_instructors VALUES
                ('20253', '10004', 9001, 'PRIMARY', TRUE, 100.0, 0.25);

            CREATE OR REPLACE TABLE raw_sis.sis_faculty_appointments (
                person_id INTEGER, term_code VARCHAR, appointment_campus_code VARCHAR,
                primary_dept_code VARCHAR, primary_college_code VARCHAR, rank_code VARCHAR,
                tenure_status_code VARCHAR, highest_degree_code VARCHAR, fte_allocation DOUBLE,
                contract_months INTEGER, ipeds_hr_category VARCHAR, is_adjunct BOOLEAN,
                secondary_dept_code VARCHAR, secondary_college_code VARCHAR,
                primary_dept_fte_pct DOUBLE, salary_base_annual DOUBLE,
                salary_9mo_equated DOUBLE, salary_band VARCHAR
            );
            INSERT INTO raw_sis.sis_faculty_appointments VALUES
                (9001, '20253', 'CAMP_01', 'CS', 'ENG', 'PROF', 'TEN', 'PHD', 1.0, 9, 'INST', FALSE, NULL, NULL, 100.0, 115000.0, 115000.0, 'BAND_4');

            CREATE OR REPLACE TABLE raw_sis.sis_person_identity (
                person_id INTEGER, university_id VARCHAR, ssn_hash VARCHAR,
                legal_first_name VARCHAR, legal_last_name VARCHAR, birth_date DATE,
                is_hispanic_latino BOOLEAN, is_race_aian BOOLEAN, is_race_asian BOOLEAN,
                is_race_black BOOLEAN, is_race_nhpi BOOLEAN, is_race_white BOOLEAN,
                sex_code VARCHAR, citizenship_code VARCHAR, visa_type VARCHAR,
                is_first_gen BOOLEAN, veteran_status_code VARCHAR, has_ferpa_directory_opt_out BOOLEAN,
                high_school_ceeb VARCHAR, hs_gpa DOUBLE, sat_composite INTEGER, act_composite INTEGER,
                home_state_code VARCHAR, home_county_fips VARCHAR, home_postal_prefix VARCHAR,
                origin_country_code VARCHAR, merged_into_person_id INTEGER, merged_at TIMESTAMP,
                merged_by VARCHAR, source_system_code VARCHAR, source_user_id VARCHAR,
                created_at TIMESTAMP, created_by VARCHAR, updated_at TIMESTAMP, updated_by VARCHAR
            );
            INSERT INTO raw_sis.sis_person_identity VALUES
                (101, 'U101', NULL, 'A', 'RuralDorm', DATE '2006-01-01', FALSE, FALSE, FALSE, FALSE, FALSE, TRUE, 'F', 'US', NULL, TRUE, NULL, FALSE, '362910', 3.7, 1200, 26, 'OH', '39105', '457', 'USA', NULL, NULL, NULL, 'SIS', 'sys', TIMESTAMP '2025-08-01', 'sys', TIMESTAMP '2025-08-01', 'sys'),
                (102, 'U102', NULL, 'B', 'Metro',     DATE '2005-05-01', FALSE, FALSE, FALSE, FALSE, FALSE, TRUE, 'M', 'US', NULL, FALSE, NULL, FALSE, '361405', 3.5, 1180, 25, 'OH', '39049', '432', 'USA', NULL, NULL, NULL, 'SIS', 'sys', TIMESTAMP '2025-08-01', 'sys', TIMESTAMP '2025-08-01', 'sys');

            CREATE OR REPLACE TABLE raw_sis.ref_residence_halls (
                hall_code VARCHAR, campus_code VARCHAR, hall_name VARCHAR, hall_tier VARCHAR,
                design_bed_capacity INTEGER, offline_maintenance_beds INTEGER
            );
            INSERT INTO raw_sis.ref_residence_halls VALUES ('HALL_A', 'CAMP_01', 'Morrill', 'STD', 400, 0);

            CREATE OR REPLACE TABLE raw_sis.sis_housing_assignments (
                person_id INTEGER, career_id INTEGER, term_code VARCHAR, hall_code VARCHAR,
                room_occupancy_type VARCHAR, housing_status_code VARCHAR, billed_housing_rate DOUBLE,
                prorated_credit_usd DOUBLE, move_in_date DATE, move_out_date DATE
            );
            INSERT INTO raw_sis.sis_housing_assignments VALUES
                (101, 1, '20253', 'HALL_A', 'DOUBLE', 'ASSIGNED', 4200.0, 0.0, DATE '2025-08-20', DATE '2025-12-15');

            CREATE OR REPLACE TABLE raw_sis.sis_meal_plan_assignments (
                person_id INTEGER, term_code VARCHAR, meal_plan_code VARCHAR, billed_meal_rate DOUBLE
            );

            CREATE OR REPLACE TABLE raw_sis.sis_admissions_applications (
                person_id INTEGER, admit_term_code VARCHAR, app_seq INTEGER, admit_type_code VARCHAR,
                intended_campus_code VARCHAR, intended_career_code VARCHAR, intended_program_code VARCHAR,
                intended_plan_code VARCHAR, decision_code VARCHAR, is_prospect BOOLEAN, prospected_at TIMESTAMP,
                is_applied BOOLEAN, applied_at TIMESTAMP, is_complete BOOLEAN, completed_at TIMESTAMP,
                is_admitted BOOLEAN, admitted_at TIMESTAMP, is_confirmed BOOLEAN, confirmed_at TIMESTAMP,
                is_registered BOOLEAN, registered_at TIMESTAMP, is_matriculated BOOLEAN, matriculated_at TIMESTAMP,
                test_score_quintile INTEGER, hs_gpa DOUBLE, source_system_code VARCHAR
            );
            INSERT INTO raw_sis.sis_admissions_applications VALUES
                (101, '20253', 1, 'FTFT', 'CAMP_01', 'UG', 'BS-ENG', 'CSCI', 'ADMT', TRUE, TIMESTAMP '2024-10-01', TRUE, TIMESTAMP '2024-11-01', TRUE, TIMESTAMP '2024-11-05', TRUE, TIMESTAMP '2024-12-01', TRUE, TIMESTAMP '2025-04-01', TRUE, TIMESTAMP '2025-06-01', TRUE, TIMESTAMP '2025-08-25', 4, 3.7, 'SLATE'),
                (102, '20253', 1, 'FTFT', 'CAMP_01', 'UG', 'BS-ENG', 'CSCI', 'ADMT', TRUE, TIMESTAMP '2024-10-01', TRUE, TIMESTAMP '2024-11-01', TRUE, TIMESTAMP '2024-11-05', TRUE, TIMESTAMP '2024-12-01', TRUE, TIMESTAMP '2025-04-01', FALSE, NULL, FALSE, NULL, 3, 3.5, 'SLATE');

            CREATE OR REPLACE TABLE raw_sis.ref_enrollment_status_codes (
                enrollment_status_code VARCHAR, counts_as_enrolled BOOLEAN,
                counts_in_census BOOLEAN, is_term_withdrawal BOOLEAN
            );
            INSERT INTO raw_sis.ref_enrollment_status_codes VALUES
                ('ENRL', TRUE, TRUE, FALSE);

            CREATE OR REPLACE TABLE raw_sis.sis_student_program_plan_stack (
                stack_id INTEGER, person_id INTEGER, career_id INTEGER, term_code VARCHAR,
                program_seq INTEGER, plan_seq INTEGER, effdt DATE, effseq INTEGER,
                program_code VARCHAR, plan_code VARCHAR, subplan_code VARCHAR,
                program_campus_code VARCHAR, program_status_code VARCHAR, action_code VARCHAR,
                action_reason_code VARCHAR, is_primary_for_career BOOLEAN, is_frozen BOOLEAN,
                frozen_at TIMESTAMP, frozen_by VARCHAR
            );
            INSERT INTO raw_sis.sis_student_program_plan_stack VALUES
                (1, 101, 1, '20243', 1, 1, DATE '2024-08-26', 1, 'BS-ENG', 'CSCI', '', 'CAMP_01', 'ACTV', 'MATR', 'ADM', TRUE, TRUE, TIMESTAMP '2024-09-09', 'sys'),
                (2, 101, 1, '20253', 1, 1, DATE '2025-08-25', 1, 'BS-ENG', 'CSCI', '', 'CAMP_01', 'COMP', 'COMP', 'GRAD', TRUE, TRUE, TIMESTAMP '2025-09-08', 'sys'),
                (3, 102, 2, '20253', 1, 1, DATE '2025-08-25', 1, 'BS-ENG', 'CSCI', '', 'CAMP_01', 'ACTV', 'MATR', 'ADM', TRUE, TRUE, TIMESTAMP '2025-09-08', 'sys');

            CREATE OR REPLACE TABLE raw_sis.sis_student_term_record (
                person_id INTEGER, career_id INTEGER, term_code VARCHAR,
                student_campus_code VARCHAR, student_type_code VARCHAR,
                enrollment_status_code VARCHAR, term_withdrawn_at TIMESTAMP,
                term_withdrawn_by VARCHAR, term_withdrawal_reason_code VARCHAR,
                last_attendance_date DATE, residency_code VARCHAR, academic_standing_code VARCHAR,
                enrollment_load_code VARCHAR, attempted_credits DOUBLE, earned_credits DOUBLE,
                term_gpa DOUBLE, cum_gpa DOUBLE, is_pell_eligible BOOLEAN, advisor_id INTEGER,
                is_frozen BOOLEAN, frozen_at TIMESTAMP, frozen_by VARCHAR, updated_at TIMESTAMP
            );
            INSERT INTO raw_sis.sis_student_term_record VALUES
                (101, 1, '20243', 'CAMP_01', 'FTFT', 'ENRL', NULL, NULL, NULL, NULL, 'IN', 'GOOD', 'FT', 15.0, 15.0, 3.4, 3.4, TRUE, NULL, TRUE, TIMESTAMP '2024-09-09', 'sys', TIMESTAMP '2024-09-09'),
                (101, 1, '20253', 'CAMP_01', 'CONT', 'ENRL', NULL, NULL, NULL, NULL, 'IN', 'GOOD', 'FT', 15.0, 15.0, 3.5, 3.45, TRUE, NULL, TRUE, TIMESTAMP '2025-09-08', 'sys', TIMESTAMP '2025-09-08'),
                (102, 2, '20253', 'CAMP_01', 'FTFT', 'ENRL', NULL, NULL, NULL, NULL, 'IN', 'GOOD', 'FT', 12.0, 12.0, 3.2, 3.2, FALSE, NULL, TRUE, TIMESTAMP '2025-09-08', 'sys', TIMESTAMP '2025-09-08');

            CREATE OR REPLACE TABLE raw_sis.sis_degree_completions (
                person_id INTEGER, career_id INTEGER, stack_id INTEGER, award_term_code VARCHAR,
                degree_seq INTEGER, award_campus_code VARCHAR, program_code VARCHAR, plan_code VARCHAR,
                subplan_code VARCHAR, ipeds_major_num INTEGER, conferral_date DATE,
                honors_code VARCHAR, is_primary_award BOOLEAN
            );
            INSERT INTO raw_sis.sis_degree_completions VALUES
                (101, 1, 2, '20253', 1, 'CAMP_01', 'BS-ENG', 'CSCI', '', 1, DATE '2025-12-15', 'CUM', TRUE);

            CREATE OR REPLACE TABLE raw_sis.gl_finance_transactions (
                gl_tx_id INTEGER, fiscal_year INTEGER, term_code VARCHAR, campus_code VARCHAR, fund_type_code VARCHAR,
                ipeds_functional_class VARCHAR, natural_account_code VARCHAR, amount_usd DOUBLE,
                posted_date DATE, source_system_code VARCHAR, source_user_id VARCHAR,
                created_at TIMESTAMP, created_by VARCHAR, updated_at TIMESTAMP, updated_by VARCHAR
            );
            INSERT INTO raw_sis.gl_finance_transactions VALUES
                (1, 2025, NULL, 'CAMP_01', 'UNRESTRICTED_OP', 'REV_TUITION_NET', '40100', 22000000.0, DATE '2025-06-30', 'GL', 'sys', TIMESTAMP '2025-06-30', 'sys', TIMESTAMP '2025-06-30', 'sys'),
                (2, 2025, NULL, 'CAMP_01', 'STATE_APPROPRIATED', 'REV_STATE_APPROP', '41100', 18000000.0, DATE '2025-06-30', 'GL', 'sys', TIMESTAMP '2025-06-30', 'sys', TIMESTAMP '2025-06-30', 'sys'),
                (3, 2025, NULL, 'CAMP_01', 'UNRESTRICTED_OP', 'EXP_INSTRUCTION', '50100', 36000000.0, DATE '2025-06-30', 'GL', 'sys', TIMESTAMP '2025-06-30', 'sys', TIMESTAMP '2025-06-30', 'sys'),
                (4, 2027, NULL, 'CAMP_01', 'UNRESTRICTED_OP', 'REV_TUITION_NET', '40100', 24000000.0, DATE '2027-06-30', 'GL', 'sys', TIMESTAMP '2027-06-30', 'sys', TIMESTAMP '2027-06-30', 'sys'),
                (5, 2027, NULL, 'CAMP_01', 'UNRESTRICTED_OP', 'EXP_INSTRUCTION', '50100', 23000000.0, DATE '2027-06-30', 'GL', 'sys', TIMESTAMP '2027-06-30', 'sys', TIMESTAMP '2027-06-30', 'sys');
            """
        )
    finally:
        con.close()


def test_m060_02_all_six_gold_marts_math_and_networkx_parity(tmp_path: Path) -> None:
    """Build all 6 #286 Gold marts via dbt and independently verify federal FVT/GE, NACUBO CFI, ED score, and networkx DAG parity."""
    import networkx as nx

    db_path = tmp_path / "m060_02.duckdb"
    bench_dir = tmp_path / "public_benchmarks"
    _seed_minimal_lakehouse(db_path, bench_dir)

    env = {**os.environ, "DUCKDB_PATH": str(db_path), "EDUOSS_ENV": "demo"}
    proc = subprocess.run(
        [
            _dbt_bin(),
            "build",
            "--threads",
            "1",
            "--target",
            "demo",
            "--target-path",
            str(tmp_path / "dbt_target"),
            "--log-path",
            str(tmp_path / "dbt_logs"),
            "--select",
            "+mart_fvt_ge_readiness",
            "+mart_financial_health_ratios",
            "+mart_modality_parity",
            "+mart_curricular_bottleneck_network",
            "+mart_enrollment_cliff_catchment",
            "+mart_program_portfolio_viability",
            "--exclude",
            "assert_census_control_reconciliation",
        ],
        cwd=str(DBT_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, f"dbt build failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        # 1. Verify Federal FVT/GE (34 CFR Part 668) exact amortization & pass/fail parity
        cs_row = con.execute(
            "SELECT median_earnings_4yr, median_debt, amortization_years, annual_loan_payment_usd, "
            "annual_de_ratio_pct, state_hs_grad_median_earnings, earnings_premium_usd, passes_de_test, passes_ep_test, fvt_ge_status "
            "FROM main_gold.mart_fvt_ge_readiness WHERE program_code = 'BS-ENG' AND plan_code = 'CSCI' AND cip_code_6 = '11.0701';"
        ).fetchone()
        assert cs_row is not None
        earn, debt, yrs, pmt, ann_de, hs_earn, ep, pass_de, pass_ep, status = cs_row
        expected_pmt = round(debt * (0.065 / (1.0 - math.pow(1.065, -yrs))), 2)
        assert math.isclose(pmt, expected_pmt, abs_tol=0.02)
        assert math.isclose(ann_de, round(100.0 * expected_pmt / earn, 2), abs_tol=0.02)
        assert ep == earn - hs_earn and pass_de is True and pass_ep is True and status == "PASS"

        # 2. Verify NACUBO CFI & ED 34 CFR 668.172 Composite Score math + graceful missing-balance-sheet row
        fy25 = con.execute(
            "SELECT balance_sheet_status, primary_reserve_ratio, viability_ratio, rona_ratio, net_operating_revenues_ratio, "
            "nacubo_cfi_score, ed_composite_score, ed_financial_responsibility_band "
            "FROM main_gold.mart_financial_health_ratios WHERE fiscal_year = 2025 AND campus_code = 'CAMP_01';"
        ).fetchone()
        assert fy25 is not None and fy25[0] == "AUDITED_INPUTS_PRESENT"
        pr, viab, rona, nor = 24400000.0 / 36000000.0, 24400000.0 / 12100000.0, (59800000.0 - 57200000.0) / 57200000.0, (40000000.0 - 36000000.0) / 40000000.0
        exp_cfi = round(
            0.35 * min(10.0, max(-4.0, round(pr, 4) / 0.133))
            + 0.20 * min(10.0, max(-4.0, round(viab, 4) / 0.417))
            + 0.20 * min(10.0, max(-4.0, round(rona, 4) / 0.020))
            + 0.25 * min(10.0, max(-4.0, round(nor, 4) / 0.013)),
            2,
        )
        assert math.isclose(fy25[5], exp_cfi, abs_tol=0.03)
        assert fy25[6] >= 1.5 and fy25[7] == "FINANCIALLY_RESPONSIBLE"

        fy27 = con.execute(
            "SELECT balance_sheet_status, operating_surplus_usd, ed_financial_responsibility_band "
            "FROM main_gold.mart_financial_health_ratios WHERE fiscal_year = 2027;"
        ).fetchone()
        assert fy27 == ("MISSING_BALANCE_SHEET_INPUTS", 1000000.0, "MISSING_BALANCE_SHEET_INPUTS")

        # 3. Verify Modality & Location Parity exact DFW gap vs In-Person baseline
        mod_onl = con.execute(
            "SELECT dfw_rate_pct, in_person_dfw_rate_pct, dfw_gap_vs_in_person_pp "
            "FROM main_gold.mart_modality_parity WHERE delivery_mode = 'ONLINE' AND course_level_code = 'UG';"
        ).fetchone()
        assert mod_onl == (50.0, 0.0, 50.0)

        # 4. Independently verify Heileman et al. (2018) Curricular Complexity against networkx DAG
        g = nx.DiGraph()
        prereq_csv = DBT_DIR / "seeds" / "seed_course_prerequisites.csv"
        with prereq_csv.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if row["is_corequisite"].strip().lower() != "true":
                    g.add_edge(row["prereq_course_code"].strip(), row["dependent_course_code"].strip())
        sql_graph = {
            r[0]: (r[1], r[2], r[3])
            for r in con.execute(
                "SELECT course_code, blocking_factor, delay_factor, structural_complexity "
                "FROM main_gold.mart_curricular_bottleneck_network;"
            ).fetchall()
        }
        for node in g.nodes:
            nx_blocking = len(nx.descendants(g, node))
            # Longest directed path length (in nodes) passing through node (Heileman et al., 2018 Delay Factor)
            up_edges = max(
                (len(p) - 1 for a in nx.ancestors(g, node) for p in nx.all_simple_paths(g, a, node)),
                default=0,
            )
            down_edges = max(
                (len(p) - 1 for d in nx.descendants(g, node) for p in nx.all_simple_paths(g, node, d)),
                default=0,
            )
            nx_delay = 1 + up_edges + down_edges
            assert sql_graph[node] == (nx_blocking, nx_delay, nx_blocking + nx_delay), f"Mismatch for {node}: sql={sql_graph[node]}"

        # 5. Verify Enrollment Cliff Catchment resolved strictly under HOME_ORIGIN (student 101 stays in rural Meigs 39105, NOT dorm 39049)
        rural_catch = con.execute(
            "SELECT applicants_n, admits_n, enrolled_n, yield_rate_pct, is_rural, feeder_hs_count "
            "FROM main_gold.mart_enrollment_cliff_catchment WHERE county_fips = '39105';"
        ).fetchone()
        assert rural_catch == (1, 1, 1, 100.0, True, 1)

        # 6. Verify Program Portfolio Viability YoY growth, completions, faculty SCH/FTE, BLS wage & FVT/GE join
        port_26 = con.execute(
            "SELECT headcount_n, prior_yr_headcount_n, yoy_headcount_growth_pct, completions_n, "
            "dept_sch_per_faculty_fte, bls_real_2025_median_wage, fvt_ge_status "
            "FROM main_gold.mart_program_portfolio_viability WHERE academic_year = 2026 AND plan_code = 'CSCI';"
        ).fetchone()
        assert port_26 is not None
        assert port_26[0] == 2 and port_26[1] == 1 and port_26[2] == 100.0 and port_26[3] == 1
        assert port_26[4] == 12.0 and port_26[5] > 100000 and port_26[6] == "PASS"
    finally:
        con.close()

    # 7. Verify dynamic GovernanceManifest discovery across OpenMetadata, Superset Dean RLS, and EduAI Finance guards
    from eduoss.contracts.governance import load_governance_manifest

    gov = load_governance_manifest(repo_root=REPO_ROOT, prefer_manifest=False)
    bi_models = gov.get_bi_eligible_models()
    for tbl in (
        "main_gold.mart_fvt_ge_readiness",
        "main_gold.mart_financial_health_ratios",
        "main_gold.mart_modality_parity",
        "main_gold.mart_curricular_bottleneck_network",
        "main_gold.mart_enrollment_cliff_catchment",
        "main_gold.mart_program_portfolio_viability",
    ):
        assert tbl in bi_models
    assert "main_silver.int_person_pseudonym_crosswalk" not in bi_models
    assert "main_silver.int_person_address_resolved" not in bi_models

    fin_restricted = gov.get_finance_restricted_models()
    assert "mart_financial_health_ratios" in fin_restricted and "mart_net_tuition_aid" in fin_restricted

    dean_scoped = gov.get_college_scoped_models()
    for college_mart in (
        "main_gold.mart_modality_parity",
        "main_gold.mart_curricular_bottleneck_network",
        "main_gold.mart_program_portfolio_viability",
        "main_gold.mart_fvt_ge_readiness",
    ):
        assert dean_scoped[college_mart] == "college_code"
    assert "main_gold.mart_financial_health_ratios" not in dean_scoped
    om_meta = gov.get_openmetadata_model_meta("mart_fvt_ge_readiness")
    assert om_meta is not None and om_meta[1] == "IR_Director" and om_meta[3] == "L1_Public"
