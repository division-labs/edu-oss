#!/usr/bin/env python3
"""Deterministic, historically realistic synthetic SIS OLTP loader for edu-oss.

Models bounded institutional variation across three historical regimes (2018-2026):
  1. Pre-COVID (201880-202010): ~75% in-person, ~90% SAT/ACT submission, ~5% PF grading,
     direct SLATE_CRM applications with higher admit-to-enroll yield (~50%).
  2. COVID Shock (202080-202180): ~74% online/hybrid surge, test-optional drop (~30% test
     submission), expanded PF grading (~22%), higher WDRL/LOA attrition, HEERF grants,
     and Common App adoption starting 202180.
  3. Post-COVID, Common App & FAFSA Simplification (202280-202610): structural ~30% online
     share, Common App volume surge (+45% low-intent UG apps with ~22% yield vs ~46% direct),
     PB/CERT adult-learner growth, EDUC teach-out (TOUT), and negative-SAI Pell expansion (2425+).

Supports:
  --scale ci    (~1,000 base students + Common App surge across 10 terms)
  --scale full  (100,000 base students + Common App surge across 16 terms)
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import os
import random
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

import psycopg2
from dotenv import load_dotenv
from faker import Faker

load_dotenv()

TERMS_FULL = [
    ("20183", "Fall 2018", "FALL", 2018, "2018-2019", 2018, "2018-2019", 1, 1, date(2018, 8, 27), False),
    ("20191", "Spring 2019", "SPRG", 2018, "2018-2019", 2018, "2018-2019", 2, 2, date(2019, 1, 14), False),
    ("20193", "Fall 2019", "FALL", 2019, "2019-2020", 2019, "2019-2020", 3, 3, date(2019, 8, 26), False),
    ("20201", "Spring 2020", "SPRG", 2019, "2019-2020", 2019, "2019-2020", 4, 4, date(2020, 1, 13), False),
    ("20203", "Fall 2020", "FALL", 2020, "2020-2021", 2020, "2020-2021", 5, 5, date(2020, 8, 24), False),
    ("20211", "Spring 2021", "SPRG", 2020, "2020-2021", 2020, "2020-2021", 6, 6, date(2021, 1, 11), False),
    ("20213", "Fall 2021", "FALL", 2021, "2021-2022", 2021, "2021-2022", 7, 7, date(2021, 8, 23), False),
    ("20221", "Spring 2022", "SPRG", 2021, "2021-2022", 2021, "2021-2022", 8, 8, date(2022, 1, 10), False),
    ("20223", "Fall 2022", "FALL", 2022, "2022-2023", 2022, "2022-2023", 9, 9, date(2022, 8, 22), False),
    ("20231", "Spring 2023", "SPRG", 2022, "2022-2023", 2022, "2022-2023", 10, 10, date(2023, 1, 9), False),
    ("20233", "Fall 2023", "FALL", 2023, "2023-2024", 2023, "2023-2024", 11, 11, date(2023, 8, 21), False),
    ("20241", "Spring 2024", "SPRG", 2023, "2023-2024", 2023, "2023-2024", 12, 12, date(2024, 1, 8), False),
    ("20243", "Fall 2024", "FALL", 2024, "2024-2025", 2024, "2024-2025", 13, 13, date(2024, 8, 26), False),
    ("20251", "Spring 2025", "SPRG", 2024, "2024-2025", 2024, "2024-2025", 14, 14, date(2025, 1, 13), False),
    ("20253", "Fall 2025", "FALL", 2025, "2025-2026", 2025, "2025-2026", 15, 15, date(2025, 8, 25), False),
    ("20261", "Spring 2026", "SPRG", 2025, "2025-2026", 2025, "2025-2026", 16, 16, date(2026, 1, 12), False),
]

CAMPUSES = [
    ("CAMP_01", "Primary Campus", "INST_01", "100001", "00100100", "ST01", True, False, True),
    ("CAMP_02", "Regional Campus A", "INST_01", "100001", "00100101", "ST02", False, False, True),
    ("CAMP_03", "Regional Campus B", "INST_01", "100001", "00100102", "ST03", False, False, True),
    ("CAMP_ONL", "Online Campus", "INST_01", "100001", "00100103", "ST04", False, True, True),
]

UG_PROGRAMS = [
    ("BS-ENG", "CSCI", "ENG", "CS"),
    ("BS-ENG", "MECH", "ENG", "ME"),
    ("BS-ENG", "ELEC", "ENG", "EE"),
    ("BSN-HLTH", "NURS", "HLTH", "NUR"),
    ("BS-ARTS", "BIOL", "ARTS", "BIO"),
    ("BA-ARTS", "PSYC", "ARTS", "PSY"),
    ("BA-ARTS", "ENGL", "ARTS", "ENG_LIT"),
    ("BS-BUS", "ACCT", "BUS", "ACC"),
    ("BS-BUS", "FINA", "BUS", "FIN"),
    ("BS-EDU", "EDUC", "EDU", "TED"),
]

GR_PROGRAMS = [("MS-ENG", "DATA", "ENG", "CS"), ("MBA-BUS", "MBA", "BUS", "MBA")]
PB_PROGRAMS = [("PB-CERT", "DATA-PB", "ENG", "CS")]

COURSES = [
    ("MATH", "0095", "Developmental Algebra", "ARTS", "MATH", "DEV", "27.0101", 3.0, False, False, None, True, 0.30),
    ("ENGL", "1010", "English Composition I", "ARTS", "ENG_LIT", "UG", "23.1301", 3.0, True, True, "WRIT", False, 0.16),
    ("MATH", "1410", "Calculus I", "ARTS", "MATH", "UG", "27.0101", 4.0, True, True, "QUANT", False, 0.29),
    ("CSCI", "1100", "Intro to Computer Science", "ENG", "CS", "UG", "11.0701", 3.0, True, False, None, False, 0.22),
    ("CSCI", "1101L", "Intro to CS Lab", "ENG", "CS", "UG", "11.0701", 0.0, False, False, None, False, 0.10),
    ("BIOL", "1050", "General Biology I", "ARTS", "BIO", "UG", "26.0101", 4.0, True, True, "STEM", False, 0.27),
    ("PSYC", "1010", "General Psychology", "ARTS", "PSY", "UG", "42.0101", 3.0, False, True, "SOCS", False, 0.11),
    ("ACCT", "2010", "Principles of Accounting", "BUS", "ACC", "UG", "52.0301", 3.0, True, False, None, False, 0.24),
    ("NURS", "2100", "Foundations of Nursing", "HLTH", "NUR", "UG", "51.3801", 4.0, True, False, None, False, 0.14),
    ("EDUC", "2000", "Foundations of Education", "EDU", "TED", "UG", "13.1202", 3.0, False, False, None, False, 0.09),
    ("DATA", "5100", "Statistical Computing", "ENG", "CS", "GR", "30.7001", 3.0, False, False, None, False, 0.06),
    ("MBA", "5200", "Managerial Economics", "BUS", "MBA", "GR", "52.0201", 3.0, False, False, None, False, 0.05),
]


def regime_params(term_code: str) -> dict[str, float]:
    yr = int(term_code[:4])
    if term_code in ("20203", "20211", "20213"):
        return {
            "inpr_w": 0.26, "hybr_w": 0.26, "onln_w": 0.48,
            "test_submit_p": 0.30, "pf_p": 0.22, "wdrl_p": 0.055,
            "attrit_boost": 0.05, "heerf_p": 0.45, "pb_w": 0.05,
            "common_app_p": 0.35 if term_code == "20213" else 0.0,
            "extra_app_mult": 0.25 if term_code == "20213" else 0.0,
        }
    if yr >= 2022:
        return {
            "inpr_w": 0.56, "hybr_w": 0.14, "onln_w": 0.30,
            "test_submit_p": 0.42, "pf_p": 0.07, "wdrl_p": 0.032,
            "attrit_boost": 0.015, "heerf_p": 0.0, "pb_w": 0.07,
            "common_app_p": 0.62, "extra_app_mult": 0.48,
        }
    return {
        "inpr_w": 0.75, "hybr_w": 0.15, "onln_w": 0.10,
        "test_submit_p": 0.90, "pf_p": 0.05, "wdrl_p": 0.025,
        "attrit_boost": 0.0, "heerf_p": 0.0, "pb_w": 0.03,
        "common_app_p": 0.0, "extra_app_mult": 0.0,
    }


def copy_rows(
    cur: psycopg2.extensions.cursor,
    table: str,
    columns: list[str],
    rows: Iterable[tuple[object, ...]],
) -> int:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    count = 0
    for row in rows:
        writer.writerow(["\\N" if v is None else v for v in row])
        count += 1
    if count == 0:
        return 0
    buf.seek(0)
    col_list = ", ".join(columns)
    cur.copy_expert(f"COPY {table} ({col_list}) FROM STDIN WITH (FORMAT csv, NULL '\\N')", buf)
    return count


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def main() -> None:
    parser = argparse.ArgumentParser(description="Load deterministic synthetic SIS data.")
    parser.add_argument("--scale", choices=["ci", "full"], default="ci")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    fake = Faker()
    Faker.seed(args.seed)

    is_full = args.scale == "full"
    terms = TERMS_FULL if is_full else TERMS_FULL[-10:]
    n_students = 100_000 if is_full else 1_000
    n_faculty = 1_200 if is_full else 60
    sections_per_term = 750 if is_full else 36

    conn = psycopg2.connect(
        host=os.getenv("SIS_POSTGRES_HOST", "localhost"),
        port=int(os.getenv("SIS_POSTGRES_PORT", "5432")),
        dbname=os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
        user=os.getenv("SIS_POSTGRES_USER", "sis_admin"),
        password=os.getenv("SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
    )
    conn.autocommit = False
    cur = conn.cursor()

    cur.execute(
        """
        TRUNCATE TABLE
            sis_registration_events, sis_application_events, sis_financial_aid_events,
            sis_transfer_credits, sis_degree_completions, sis_admissions_applications,
            sis_financial_aid_awards, sis_student_registrations, sis_class_sections,
            sis_course_catalog, sis_faculty_appointments, sis_student_program_plan_stack,
            sis_student_term_record, sis_student_career, sis_person_identity,
            ref_tuition_rates, ref_term_calendar, xw_term_year, ref_terms, ref_campuses
        RESTART IDENTITY CASCADE;
        """
    )

    copy_rows(
        cur,
        "ref_campuses",
        [
            "campus_code", "campus_name", "institution_code", "ipeds_unitid",
            "opeid", "state_campus_code", "is_main_campus", "is_online_campus", "is_active",
        ],
        CAMPUSES,
    )
    copy_rows(
        cur,
        "ref_terms",
        [
            "term_code", "term_desc", "term_season_code", "academic_year", "academic_year_label",
            "aid_year", "aid_year_label", "term_seq", "major_term_seq", "is_summer_term",
        ],
        [(t[0], t[1], t[2], t[3], t[4], t[5], t[6], t[7], t[8], t[10]) for t in terms],
    )

    xw_year_rows = []
    for t in terms:
        for ytype in ("ACAD", "FINAID", "IPEDS", "STATE"):
            yr_val = t[5] if ytype == "FINAID" else t[3]
            yr_lbl = t[6] if ytype == "FINAID" else t[4]
            xw_year_rows.append((t[0], ytype, yr_val, yr_lbl))
    copy_rows(cur, "xw_term_year", ["term_code", "year_type_code", "year", "year_label"], xw_year_rows)

    cal_rows = []
    for i, (tcode, *_, start_dt, _) in enumerate(terms):
        next_start = terms[i + 1][9] if i + 1 < len(terms) else start_dt + timedelta(days=135)
        for career in ("UG", "GR", "PB", "LAW", "MED", "ND"):
            offset = -7 if career in ("LAW", "MED") else 0
            s_dt = start_dt + timedelta(days=offset)
            cov_start = s_dt - timedelta(days=14)
            cov_end = next_start + timedelta(days=offset - 15) if i + 1 < len(terms) else s_dt + timedelta(days=119)
            cal_rows.append((
                tcode, career, cov_start, cov_end, s_dt,
                s_dt + timedelta(days=7), s_dt + timedelta(days=14),
                s_dt + timedelta(days=52), s_dt + timedelta(days=75), s_dt + timedelta(days=105),
            ))
    copy_rows(
        cur,
        "ref_term_calendar",
        [
            "term_code", "career_code", "coverage_start_date", "coverage_end_date",
            "start_date", "add_drop_deadline", "census_date", "midterm_date",
            "withdrawal_deadline", "end_date",
        ],
        cal_rows,
    )

    tuition_rows = [
        ("UG", "IN", "*", terms[0][0], "20221" if any(t[0] == "20223" for t in terms) else None, 425.00, 5100.00, 12.00, 650.00),
        ("UG", "OUT", "*", terms[0][0], "20221" if any(t[0] == "20223" for t in terms) else None, 1150.00, 13800.00, 12.00, 650.00),
        ("UG", "REC", "*", terms[0][0], "20221" if any(t[0] == "20223" for t in terms) else None, 595.00, 7140.00, 12.00, 650.00),
        ("GR", "IN", "*", terms[0][0], "20221" if any(t[0] == "20223" for t in terms) else None, 560.00, None, 9.00, 475.00),
        ("GR", "OUT", "*", terms[0][0], "20221" if any(t[0] == "20223" for t in terms) else None, 1290.00, None, 9.00, 475.00),
        ("PB", "IN", "*", terms[0][0], "20221" if any(t[0] == "20223" for t in terms) else None, 450.00, None, 12.00, 325.00),
        ("LAW", "IN", "*", terms[0][0], "20221" if any(t[0] == "20223" for t in terms) else None, 980.00, 14700.00, 12.00, 750.00),
    ]
    if any(t[0] == "20223" for t in terms):
        tuition_rows.extend([
            ("UG", "IN", "*", "20223", None, 475.00, 5700.00, 12.00, 725.00),
            ("UG", "OUT", "*", "20223", None, 1285.00, 15420.00, 12.00, 725.00),
            ("UG", "REC", "*", "20223", None, 665.00, 7980.00, 12.00, 725.00),
            ("GR", "IN", "*", "20223", None, 625.00, None, 9.00, 525.00),
            ("GR", "OUT", "*", "20223", None, 1440.00, None, 9.00, 525.00),
            ("PB", "IN", "*", "20223", None, 505.00, None, 12.00, 360.00),
            ("LAW", "IN", "*", "20223", None, 1095.00, 16425.00, 12.00, 825.00),
        ])
    copy_rows(
        cur,
        "ref_tuition_rates",
        [
            "career_code", "residency_code", "student_campus_code", "effective_from_term",
            "effective_to_term", "per_credit_rate", "fulltime_flat_rate",
            "fulltime_credit_floor", "mandatory_fee_per_term",
        ],
        tuition_rows,
    )

    now_ts = datetime.now(UTC)
    total_persons = n_students + n_faculty
    person_rows = []
    # (base_ability, is_first_gen, is_pell_base, entry_idx, career_code, admit_type, is_adult, is_covid_hs)
    person_traits: dict[int, tuple[float, bool, bool, int, str, str, bool, bool]] = {}
    fall_weighted = [3 if t[2] == "FALL" else 1 for t in terms[:-1]]

    for pid in range(1, total_persons + 1):
        is_fac = pid > n_students
        is_dup = (not is_fac) and (pid > 20) and (rng.random() < 0.02)
        merged_id = rng.randint(1, pid - 1) if is_dup else None
        is_intl = rng.random() < 0.05
        is_hisp = rng.random() < 0.15
        race_idx = rng.choices(range(5), weights=[2, 8, 16, 1, 73])[0]
        races = [i == race_idx for i in range(5)]
        if rng.random() < 0.06:
            races[(race_idx + 1) % 5] = True

        entry_idx = rng.choices(range(len(terms) - 1), weights=fall_weighted)[0]
        entry_term = terms[entry_idx][0]
        entry_dt = terms[entry_idx][9]
        reg_p = regime_params(entry_term)
        is_spring = terms[entry_idx][2] == "SPRG"
        is_2024_plus = int(entry_term[:4]) >= 2024
        is_covid_hs = entry_term in ("20213", "20223", "20233")

        career_code = "UG" if is_fac else rng.choices(
            ["UG", "GR", "PB", "ND"],
            weights=[0.74 - reg_p["pb_w"] + 0.03, 0.16, reg_p["pb_w"] + (0.02 if is_2024_plus else 0.0), 0.04],
        )[0]
        if career_code == "GR":
            admit_type = "GRAD"
        elif career_code == "ND":
            admit_type = "DUAL"
        elif is_spring:
            admit_type = rng.choices(["FTFT", "TRNS", "READM"], weights=[22, 60, 18])[0]
        else:
            admit_type = rng.choices(["FTFT", "TRNS", "READM"], weights=[64 if not is_2024_plus else 58, 28 if not is_2024_plus else 34, 8])[0]

        is_adult = (career_code in ("GR", "PB")) or (admit_type in ("TRNS", "READM") and rng.random() < 0.45) or (rng.random() < 0.10)
        if is_fac:
            age_yrs = rng.randint(28, 68)
        elif admit_type == "DUAL":
            age_yrs = rng.randint(15, 18)
        elif is_adult:
            age_yrs = rng.randint(24, 46)
        else:
            age_yrs = rng.randint(18, 21)
        bdate = date(entry_dt.year - age_yrs, rng.randint(1, 12), rng.randint(1, 28))

        is_first_gen = rng.random() < (0.38 if is_2024_plus else 0.33)
        is_pell_base = rng.random() < (0.50 if is_first_gen else 0.28)
        base_ability = clamp(rng.gauss(3.32 - (0.14 if is_first_gen else 0.0), 0.42), 2.00, 4.00)
        # COVID high-school cohorts show HS GPA inflation (+0.18) despite slightly lower readiness
        reported_hs_gpa = round(clamp(base_ability + (0.18 if is_covid_hs else 0.0), 2.00, 4.00), 3)
        person_traits[pid] = (base_ability, is_first_gen, is_pell_base, entry_idx, career_code, admit_type, is_adult, is_covid_hs)

        submitted_test = (not is_fac) and (rng.random() < reg_p["test_submit_p"])
        sat_val = int(clamp(680 + (base_ability - 2.0) * 340 + rng.gauss(0, 85), 760, 1580)) if submitted_test else None
        act_val = int(clamp(16 + (base_ability - 2.0) * 8 + rng.gauss(0, 2.2), 14, 35)) if submitted_test else None

        ssn_h = hashlib.sha256(f"eduoss-ssn-{pid}".encode()).hexdigest()
        person_rows.append((
            pid, f"U{pid:08d}", ssn_h, fake.first_name(), fake.last_name(), None, bdate,
            is_hisp, races[0], races[1], races[2], races[3], races[4],
            rng.choice(["F", "M", "X", "U"] if rng.random() < 0.03 else ["F", "M"]),
            "INTL" if is_intl else "US", "F1" if is_intl else None,
            is_first_gen, rng.choice(["NONE", "NONE", "NONE", "VET"]),
            rng.random() < 0.04, f"{rng.randint(100000, 999999)}",
            reported_hs_gpa, sat_val, act_val,
            merged_id, now_ts if merged_id else None, "ETL_MDM" if merged_id else None,
            "SIS_OLTP", "etl_loader", now_ts, "etl_loader", now_ts, "etl_loader",
        ))

    fac_ids = list(range(n_students + 1, total_persons + 1))
    fac_rows = []
    for tcode, *_ in terms:
        for fid in fac_ids:
            prog = rng.choice(UG_PROGRAMS)
            fac_rows.append((
                fid, tcode, rng.choice(["CAMP_01", "CAMP_02", "CAMP_03", "CAMP_ONL"]),
                prog[3], prog[2], rng.choice(["PROF", "ASSOC", "ASST", "INST"]),
                rng.choice(["TEN", "TT", "NTT"]), rng.choice(["PHD", "MS", "MFA"]),
                1.00 if rng.random() < 0.72 else 0.50, rng.choice(["BAND_A", "BAND_B", "BAND_C"]),
                "HR_SIS", "hr_sync", now_ts, "hr_sync", now_ts, "hr_sync",
            ))

    cat_rows = []
    for idx, c in enumerate(COURSES, start=1):
        status = "TOUT" if c[0] == "EDUC" else "ACTV"
        cat_rows.append((
            idx, c[0], c[1], terms[0][0], None, c[2], c[3], c[4], c[5], c[6],
            c[7], c[7], "GR", status, c[8], c[9], c[10], c[11], False,
            "SIS_OLTP", "catalog_admin", now_ts, "catalog_admin", now_ts, "catalog_admin",
        ))

    sec_rows = []
    sec_keys: dict[str, list[tuple[str, int, float]]] = {t[0]: [] for t in terms}
    for tcode, *_, start_dt, _ in terms:
        reg_p = regime_params(tcode)
        cur.execute(
            f"CREATE TABLE IF NOT EXISTS sis_student_registrations_p_{tcode} "
            f"PARTITION OF sis_student_registrations FOR VALUES IN ('{tcode}');"
        )
        for s_idx in range(1, sections_per_term + 1):
            crn = f"{10000 + s_idx}"
            c_id = ((s_idx - 1) % len(COURSES)) + 1
            course = COURSES[c_id - 1]
            is_lab = course[1].endswith("L")
            is_canc = s_idx == sections_per_term
            method = rng.choices(["INPR", "HYBR", "ONLN"], weights=[reg_p["inpr_w"], reg_p["hybr_w"], reg_p["onln_w"]])[0]
            campus = "CAMP_ONL" if method == "ONLN" else rng.choices(["CAMP_01", "CAMP_02", "CAMP_03"], weights=[68, 18, 14])[0]
            sec_rows.append((
                tcode, crn, c_id, f"{s_idx:03d}", campus, method,
                "LAB" if is_lab else "LEC", not is_lab,
                "8W1" if method == "ONLN" and s_idx % 6 == 0 else "FULL",
                start_dt, start_dt + timedelta(days=14), start_dt + timedelta(days=105),
                f"COMB_{tcode}_{s_idx // 2}" if s_idx % 12 == 0 else None, True,
                "CANC" if is_canc else "OPEN", now_ts if is_canc else None,
                "sched_admin" if is_canc else None, "LOW_ENRL" if is_canc else None,
                40, 10, rng.choice(fac_ids),
                "SIS_OLTP", "sched_admin", now_ts, "sched_admin", now_ts, "sched_admin",
            ))
            if not is_canc:
                sec_keys[tcode].append((crn, int(course[7]), course[12]))

    career_rows, str_rows, stack_rows, reg_rows, aid_rows = [], [], [], [], []
    app_rows, comp_rows, trns_rows, reg_evt_rows, aid_evt_rows = [], [], [], [], []
    career_id_seq = 1
    stack_id_seq = 1
    extra_pid_seq = total_persons + 1

    for pid in range(1, n_students + 1):
        base_ability, is_first_gen, is_pell_base, entry_idx, career_code, admit_type, is_adult, is_covid_hs = person_traits[pid]
        entry_term = terms[entry_idx][0]
        entry_dt = terms[entry_idx][9]
        reg_p = regime_params(entry_term)

        campus_w = [30, 15, 10, 45] if (is_adult or career_code == "PB") else [66, 14, 10, 10]
        campus = rng.choices(["CAMP_01", "CAMP_02", "CAMP_03", "CAMP_ONL"], weights=campus_w)[0]
        prog = rng.choice(GR_PROGRAMS if career_code == "GR" else (PB_PROGRAMS if career_code == "PB" else UG_PROGRAMS))

        is_common_app = (career_code == "UG") and (rng.random() < reg_p["common_app_p"])
        app_src = "COMMON_APP" if is_common_app else "SLATE_CRM"
        app_ts = datetime.combine(entry_dt - timedelta(days=120), datetime.min.time(), tzinfo=UTC)
        is_admitted = rng.random() < (0.81 if is_common_app else 0.76)
        confirm_p = 0.28 if is_common_app else 0.62
        is_confirmed = is_admitted and (rng.random() < confirm_p)
        is_melted = is_confirmed and (rng.random() < (0.18 if is_common_app else 0.10))
        is_matriculated = is_confirmed and (not is_melted)
        quintile = int(clamp(1 + (base_ability - 2.0) * 2.1, 1, 5)) if reg_p["test_submit_p"] > 0.5 or rng.random() < 0.4 else None

        app_rows.append((
            pid, entry_term, 1, admit_type, campus, career_code, prog[0], prog[1],
            "ADMT" if is_admitted else "DENY",
            True, app_ts - timedelta(days=30), True, app_ts, True, app_ts + timedelta(days=7),
            is_admitted, app_ts + timedelta(days=21) if is_admitted else None,
            is_confirmed, app_ts + timedelta(days=45) if is_confirmed else None,
            is_confirmed, app_ts + timedelta(days=70) if is_confirmed else None,
            is_matriculated, datetime.combine(entry_dt, datetime.min.time(), tzinfo=UTC) if is_matriculated else None,
            quintile, round(base_ability, 3),
            app_src, "common_app_sync" if is_common_app else "slate_sync", now_ts,
            "common_app_sync" if is_common_app else "slate_sync", now_ts, "etl_loader",
        ))

        if (career_code == "UG") and (reg_p["extra_app_mult"] > 0) and (rng.random() < reg_p["extra_app_mult"]):
            e_pid = extra_pid_seq
            extra_pid_seq += 1
            e_ability = clamp(rng.gauss(3.22, 0.44), 2.0, 4.0)
            ssn_h = hashlib.sha256(f"eduoss-ssn-{e_pid}".encode()).hexdigest()
            person_rows.append((
                e_pid, f"U{e_pid:08d}", ssn_h, fake.first_name(), fake.last_name(), None,
                fake.date_of_birth(minimum_age=17, maximum_age=22),
                rng.random() < 0.15, False, rng.random() < 0.10, rng.random() < 0.16, False, True,
                rng.choice(["F", "M"]), "US", None, rng.random() < 0.30, "NONE", False,
                f"{rng.randint(100000, 999999)}", round(e_ability, 3), None, None,
                None, None, None, "COMMON_APP", "common_app_sync", now_ts, "common_app_sync", now_ts, "common_app_sync",
            ))
            e_adm = rng.random() < 0.78
            e_conf = e_adm and (rng.random() < 0.08)
            e_prog = rng.choice(UG_PROGRAMS)
            app_rows.append((
                e_pid, entry_term, 1, "FTFT", "CAMP_01", "UG", e_prog[0], e_prog[1],
                "ADMT" if e_adm else "DENY",
                False, None, True, app_ts, True, app_ts + timedelta(days=6),
                e_adm, app_ts + timedelta(days=20) if e_adm else None,
                e_conf, app_ts + timedelta(days=44) if e_conf else None,
                False, None, False, None, None, round(e_ability, 3),
                "COMMON_APP", "common_app_sync", now_ts, "common_app_sync", now_ts, "common_app_sync",
            ))

        if not is_matriculated:
            continue

        cid = career_id_seq
        career_id_seq += 1
        graduated = (entry_idx <= len(terms) - 4) and (rng.random() < (0.34 if base_ability > 3.1 else 0.18))
        comp_term = terms[entry_idx + 3][0] if graduated else None
        career_rows.append((
            cid, pid, career_code, 1, campus, entry_term, admit_type,
            "COMP" if graduated else "ACTV", comp_term, round(clamp(base_ability - 0.1, 1.5, 4.0), 3),
            120.0 if graduated else 45.0,
            "SIS_OLTP", "reg_admin", now_ts, "reg_admin", now_ts, "reg_admin",
        ))

        if admit_type == "TRNS" or rng.random() < 0.18:
            trns_rows.append((
                pid, cid, entry_term, "TRNS" if admit_type == "TRNS" else "AP",
                "001999", "TRNS 101", 2, 15.0 if admit_type == "TRNS" else 6.0,
                15.0 if admit_type == "TRNS" else 6.0, "TR", True,
                "SIS_OLTP", "transfer_eval", now_ts, "transfer_eval", now_ts, "transfer_eval",
            ))

        stopout_p = clamp(0.18 - (base_ability - 3.0) * 0.08 + (0.06 if is_pell_base else 0.0) + reg_p["attrit_boost"], 0.04, 0.35)
        max_len = 4 if graduated else (2 if rng.random() < stopout_p else rng.randint(2, len(terms) - entry_idx))
        active_end = min(len(terms), entry_idx + max_len)
        cur_prog = prog

        for t_i in range(entry_idx, active_end):
            tcode, _, t_season, _, _, aid_yr, _, _, _, start_dt, _ = terms[t_i]
            t_reg_p = regime_params(tcode)
            census_dt = start_dt + timedelta(days=14)
            is_wdrl = (t_i > entry_idx) and (rng.random() < t_reg_p["wdrl_p"])
            enr_status = "WDRL" if is_wdrl else "ENRL"
            res_w = [35, 35, 20, 10] if campus == "CAMP_ONL" else [68, 18, 8, 6]
            residency = None if rng.random() < 0.015 else rng.choices(["IN", "OUT", "REC", "INT"], weights=res_w)[0]
            is_pell = is_pell_base or (aid_yr >= 2024 and rng.random() < 0.12)
            term_gpa = round(clamp(base_ability - (0.35 if is_wdrl else 0.08) + rng.gauss(0, 0.28), 0.5, 4.0), 3)

            pt_p = 0.85 if admit_type == "DUAL" else (0.58 if is_adult else 0.16)
            enr_load = "PT" if rng.random() < pt_p else "FT"
            att_cr = 6.0 if admit_type == "DUAL" else (9.0 if enr_load == "PT" else 15.0)
            term_st_type = "CONT" if t_i > entry_idx else ("FTFT" if admit_type == "GRAD" else admit_type)
            str_rows.append((
                pid, cid, tcode, campus, term_st_type,
                enr_status,
                datetime.combine(census_dt + timedelta(days=18), datetime.min.time(), tzinfo=UTC) if is_wdrl else None,
                "reg_counselor" if is_wdrl else None,
                rng.choice(["VOL", "FIN", "MED"]) if is_wdrl else None,
                census_dt + timedelta(days=15) if is_wdrl else None,
                residency, "PROB" if term_gpa < 2.0 else "GOOD", enr_load,
                att_cr, max(0.0, att_cr - (6.0 if is_wdrl else (3.0 if term_gpa < 2.0 else 0.0))),
                term_gpa, round(clamp((base_ability + term_gpa) / 2.0, 1.0, 4.0), 3),
                is_pell, rng.choice(fac_ids),
                True, datetime.combine(census_dt, datetime.min.time(), tzinfo=UTC), "census_job",
                "SIS_OLTP", "reg_admin", now_ts, "reg_admin", now_ts, "reg_admin",
            ))

            sid = stack_id_seq
            stack_id_seq += 1
            is_comp_term = graduated and (t_i == active_end - 1)
            stack_rows.append((
                sid, pid, cid, tcode, 1, 1, start_dt, 0, cur_prog[0], cur_prog[1], "",
                campus, "COMP" if is_comp_term else "ACTV",
                "COMP" if is_comp_term else "MATR", None, True,
                True, datetime.combine(census_dt, datetime.min.time(), tzinfo=UTC), "census_job",
                "SIS_OLTP", "reg_admin", now_ts, "reg_admin", now_ts, "reg_admin",
            ))

            if (not is_comp_term) and (career_code == "UG") and (rng.random() < 0.06):
                cur_prog = rng.choice(UG_PROGRAMS)
                sid_chg = stack_id_seq
                stack_id_seq += 1
                stack_rows.append((
                    sid_chg, pid, cid, tcode, 1, 1, census_dt + timedelta(days=20), 1,
                    cur_prog[0], cur_prog[1], "", campus, "ACTV", "PLNC", "STU_REQ", True,
                    False, None, None,
                    "SIS_OLTP", "advisor_01", now_ts, "advisor_01", now_ts, "advisor_01",
                ))

            if is_comp_term:
                comp_rows.append((
                    pid, cid, sid, tcode, 1, campus, cur_prog[0], cur_prog[1], "", 1,
                    start_dt + timedelta(days=110), "CUMLAUDE" if base_ability >= 3.5 else None, True,
                    "SIS_OLTP", "registrar", now_ts, "registrar", now_ts, "registrar",
                ))

            n_courses = 2 if admit_type == "DUAL" else (3 if enr_load == "PT" else 4)
            chosen_secs = rng.sample(sec_keys[tcode], k=min(n_courses, len(sec_keys[tcode])))
            is_covid_period = tcode in ("20203", "20211", "20213")
            for r_i, (crn, cr_hrs, base_dfw) in enumerate(chosen_secs):
                reg_st = "WD" if (r_i == 0 and rng.random() < 0.05) else ("DD" if (r_i == 3 and rng.random() < 0.04) else "RE")
                cohort_dfw_shift = 0.05 if (is_covid_hs and t_i == entry_idx) else 0.0
                period_dfw_shift = -0.04 if is_covid_period else 0.0
                dfw_p = clamp(base_dfw + cohort_dfw_shift + period_dfw_shift + (0.07 if is_pell else 0.0) - (base_ability - 3.0) * 0.12, 0.03, 0.45)
                if reg_st != "RE":
                    f_grade = None
                elif rng.random() < dfw_p:
                    f_grade = rng.choice(["D", "F"])
                else:
                    g_weights = [34, 20, 18, 16, 6, 6] if is_covid_period else [24, 16, 18, 22, 10, 10]
                    f_grade = rng.choices(["A", "A-", "B+", "B", "C+", "C"], weights=g_weights)[0]

                is_amend = (f_grade in ("D", "F", "C")) and (rng.random() < 0.04)
                enr_ts = datetime.combine(start_dt - timedelta(days=20), datetime.min.time(), tzinfo=UTC)
                reg_rows.append((
                    pid, cid, tcode, crn, reg_st, census_dt if reg_st == "RE" else start_dt + timedelta(days=3),
                    cr_hrs, "PF" if (r_i == 2 and rng.random() < t_reg_p["pf_p"]) else "GR",
                    rng.choice(["A", "B", "C", "D"]), f_grade, start_dt + timedelta(days=108),
                    "B" if is_amend else None,
                    datetime.combine(start_dt + timedelta(days=120), datetime.min.time(), tzinfo=UTC) if is_amend else None,
                    "instructor_01" if is_amend else None,
                    "GRADE_APPEAL" if is_amend else None,
                    "R" if (f_grade in ("D", "F") and rng.random() < 0.15) else "N", enr_ts,
                    enr_ts + timedelta(days=23) if reg_st == "DD" else None,
                    datetime.combine(census_dt + timedelta(days=15), datetime.min.time(), tzinfo=UTC) if reg_st == "WD" else None,
                    census_dt + timedelta(days=12) if reg_st == "WD" else None,
                    True, datetime.combine(census_dt, datetime.min.time(), tzinfo=UTC), "census_job",
                    "SIS_OLTP", "reg_admin", now_ts, "reg_admin", now_ts, "reg_admin",
                ))
                reg_evt_rows.append((
                    pid, tcode, crn, "ADD" if reg_st == "RE" else "DROP_WD",
                    None, reg_st, cr_hrs, "SIS_OLTP", "student_self_svc", "sis_admin", enr_ts,
                ))

            if t_season == "FALL":
                funds: list[tuple[str, float]] = []
                if is_pell:
                    funds.append(("FEDG-PELL-0001", 3697.50))
                elif rng.random() < 0.35:
                    funds.append(("INST-MRIT-0001", 2500.00))
                if t_reg_p["heerf_p"] > 0 and rng.random() < t_reg_p["heerf_p"]:
                    funds.append(("FEDG-HEER-0001", 1000.00))
                for fund, amt in funds:
                    aid_rows.append((
                        pid, aid_yr, fund, rng.randint(-1500, 12000), 26500.00,
                        amt, amt, amt, 0.00,
                        start_dt - timedelta(days=60), now_ts - timedelta(days=60), "fa_counselor_01",
                        now_ts - timedelta(days=45), f"U{pid:08d}",
                        start_dt - timedelta(days=5), now_ts - timedelta(days=5), "bursar_batch",
                        None, None, "DISB", None,
                        True, datetime.combine(census_dt, datetime.min.time(), tzinfo=UTC), "census_job",
                        "POWERFAIDS", "fa_counselor_01", now_ts, "fa_counselor_01", now_ts, "fa_counselor_01",
                    ))
                    aid_evt_rows.append((
                        pid, aid_yr, fund, "DISBURSE", amt, amt, 0.00, amt, "ACCP", "DISB",
                        "CENSUS_DISB", "POWERFAIDS", "bursar_batch", "sis_admin",
                        datetime.combine(start_dt - timedelta(days=5), datetime.min.time(), tzinfo=UTC),
                    ))

    copy_rows(
        cur,
        "sis_person_identity",
        [
            "person_id", "university_id", "ssn_hash", "legal_first_name", "legal_last_name",
            "preferred_name", "birth_date", "is_hispanic_latino", "is_race_aian", "is_race_asian",
            "is_race_black", "is_race_nhpi", "is_race_white", "sex_code", "citizenship_code",
            "visa_type", "is_first_gen", "veteran_status_code", "has_ferpa_directory_opt_out",
            "high_school_ceeb", "hs_gpa", "sat_composite", "act_composite",
            "merged_into_person_id", "merged_at", "merged_by",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        person_rows,
    )
    copy_rows(
        cur,
        "sis_faculty_appointments",
        [
            "person_id", "term_code", "appointment_campus_code", "primary_dept_code",
            "primary_college_code", "rank_code", "tenure_status_code", "highest_degree_code",
            "fte_allocation", "salary_band", "source_system_code", "source_user_id",
            "created_at", "created_by", "updated_at", "updated_by",
        ],
        fac_rows,
    )
    copy_rows(
        cur,
        "sis_course_catalog",
        [
            "course_id", "subject_code", "course_number", "effective_from_term", "effective_to_term",
            "course_title", "college_code", "dept_code", "course_level_code", "cip_code_6",
            "credit_hours_min", "credit_hours_max", "default_grade_mode_code", "course_status_code",
            "is_gateway_course", "is_gen_ed", "gen_ed_domain_code", "is_developmental",
            "is_repeatable_for_credit", "source_system_code", "source_user_id",
            "created_at", "created_by", "updated_at", "updated_by",
        ],
        cat_rows,
    )
    copy_rows(
        cur,
        "sis_class_sections",
        [
            "term_code", "crn", "course_id", "section_number", "class_campus_code",
            "instructional_method_code", "component_code", "is_primary_component",
            "session_code", "session_start_date", "session_census_date", "session_end_date",
            "combined_section_id", "is_combined_primary", "class_status_code",
            "cancelled_at", "cancelled_by", "cancel_reason_code",
            "max_enrollment", "waitlist_capacity", "instructor_id",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        sec_rows,
    )
    copy_rows(
        cur,
        "sis_student_career",
        [
            "career_id", "person_id", "career_code", "career_seq", "student_campus_code",
            "admit_term_code", "admit_type_code", "career_status_code", "completed_term_code",
            "cum_gpa", "cum_earned_credits", "source_system_code", "source_user_id",
            "created_at", "created_by", "updated_at", "updated_by",
        ],
        career_rows,
    )
    copy_rows(
        cur,
        "sis_student_term_record",
        [
            "person_id", "career_id", "term_code", "student_campus_code", "student_type_code",
            "enrollment_status_code", "term_withdrawn_at", "term_withdrawn_by",
            "term_withdrawal_reason_code", "last_attendance_date", "residency_code",
            "academic_standing_code", "enrollment_load_code", "attempted_credits",
            "earned_credits", "term_gpa", "cum_gpa", "is_pell_eligible", "advisor_id",
            "is_frozen", "frozen_at", "frozen_by",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        str_rows,
    )
    copy_rows(
        cur,
        "sis_student_program_plan_stack",
        [
            "stack_id", "person_id", "career_id", "term_code", "program_seq", "plan_seq",
            "effdt", "effseq", "program_code", "plan_code", "subplan_code",
            "program_campus_code", "program_status_code", "action_code", "action_reason_code",
            "is_primary_for_career", "is_frozen", "frozen_at", "frozen_by",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        stack_rows,
    )
    copy_rows(
        cur,
        "sis_student_registrations",
        [
            "person_id", "career_id", "term_code", "crn", "reg_status_code", "reg_status_date",
            "credit_hours_billed", "grade_mode_code", "midterm_grade", "final_grade", "grade_date",
            "amended_grade", "amended_grade_at", "amended_grade_by", "amended_grade_reason_code",
            "repeat_status_code", "enrolled_at", "dropped_at", "withdrawn_at", "last_attendance_date",
            "is_frozen", "frozen_at", "frozen_by",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        reg_rows,
    )
    copy_rows(
        cur,
        "sis_financial_aid_awards",
        [
            "person_id", "aid_year", "fund_code", "sai_index", "cost_of_attendance",
            "offered_amount", "accepted_amount", "disbursed_amount", "cancelled_amount",
            "offer_date", "offered_at", "offered_by", "accepted_at", "accepted_by",
            "disbursement_date", "disbursed_at", "disbursed_by", "cancelled_at", "cancelled_by",
            "aid_status_code", "aid_adjustment_reason_code",
            "is_frozen", "frozen_at", "frozen_by",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        aid_rows,
    )
    copy_rows(
        cur,
        "sis_admissions_applications",
        [
            "person_id", "admit_term_code", "app_seq", "admit_type_code",
            "intended_campus_code", "intended_career_code", "intended_program_code",
            "intended_plan_code", "decision_code",
            "is_prospect", "prospected_at", "is_applied", "applied_at",
            "is_complete", "completed_at", "is_admitted", "admitted_at",
            "is_confirmed", "confirmed_at", "is_registered", "registered_at",
            "is_matriculated", "matriculated_at", "test_score_quintile", "hs_gpa",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        app_rows,
    )
    copy_rows(
        cur,
        "sis_degree_completions",
        [
            "person_id", "career_id", "stack_id", "award_term_code", "degree_seq",
            "award_campus_code", "program_code", "plan_code", "subplan_code",
            "ipeds_major_num", "conferral_date", "honors_code", "is_primary_award",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        comp_rows,
    )
    copy_rows(
        cur,
        "sis_transfer_credits",
        [
            "person_id", "career_id", "applied_term_code", "credit_source_type_code",
            "source_institution_ceeb", "source_course_code", "equivalent_course_id",
            "credits_attempted", "credits_accepted", "transfer_grade", "is_applied_to_degree",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        trns_rows,
    )
    copy_rows(
        cur,
        "sis_registration_events",
        [
            "person_id", "term_code", "crn", "event_type", "prev_reg_status_code",
            "new_reg_status_code", "credit_hours_billed",
            "source_system_code", "actor_user_id", "db_user", "event_ts",
        ],
        reg_evt_rows,
    )
    copy_rows(
        cur,
        "sis_financial_aid_events",
        [
            "person_id", "aid_year", "fund_code", "event_type",
            "prev_offered_amount", "new_offered_amount",
            "prev_disbursed_amount", "new_disbursed_amount",
            "prev_aid_status_code", "new_aid_status_code", "adjustment_reason_code",
            "source_system_code", "actor_user_id", "db_user", "event_ts",
        ],
        aid_evt_rows,
    )

    conn.commit()
    cur.close()
    conn.close()
    print(
        f"Seeded --scale {args.scale} (seed={args.seed}): "
        f"persons={len(person_rows)}, apps={len(app_rows)}, careers={len(career_rows)}, "
        f"term_records={len(str_rows)}, stack={len(stack_rows)}, "
        f"regs={len(reg_rows)}, aid={len(aid_rows)}, completions={len(comp_rows)}"
    )


if __name__ == "__main__":
    main()
