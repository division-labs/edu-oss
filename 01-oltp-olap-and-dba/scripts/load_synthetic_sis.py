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
import gc
import hashlib
import io
import random
import sys
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from faker import Faker

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(_REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from runtime_secrets import get_pg_connect_kwargs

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

GR_PROGRAMS = [
    ("MS-ENG", "DATA", "ENG", "CS"),
    ("MS-ENG", "CSCI_MS", "ENG", "CS"),
    ("MBA-BUS", "MBA", "BUS", "MBA"),
    ("MSN-HLTH", "MSN", "HLTH", "NUR"),
    ("MPH-HLTH", "MPH", "HLTH", "PH"),
    ("PHD-ENG", "CSCI_PHD", "ENG", "CS"),
    ("PHD-ARTS", "BIOL_PHD", "ARTS", "BIO"),
    ("DNP-HLTH", "DNP", "HLTH", "NUR"),
]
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

BUILDINGS = [
    ("HALL_ENG", "CAMP_01", "Turing Engineering Center", 2014, None, 118000, 74000, 1450000.00, 0.072),
    ("HALL_SCI", "CAMP_01", "Curie Science Hall", 1974, 2009, 142000, 92000, 8950000.00, 0.245),
    ("HALL_ART", "CAMP_01", "Founders Liberal Arts", 1958, 1996, 98000, 64000, 12400000.00, 0.382),
    ("HALL_BUS", "CAMP_01", "Pacioli Business Pavilion", 2019, None, 86000, 56000, 620000.00, 0.045),
    ("HALL_HLT", "CAMP_01", "Nightingale Health Sciences", 2011, None, 94000, 61000, 2100000.00, 0.108),
    ("HALL_REG2", "CAMP_02", "Regional Academic Center A", 2001, None, 54000, 38000, 3200000.00, 0.185),
    ("HALL_REG3", "CAMP_03", "Regional Academic Center B", 1994, 2015, 48000, 32000, 4100000.00, 0.220),
]

ROOMS = [
    ("HALL_ENG-101", "HALL_ENG", "101", "AUDITORIUM", 160, 2400, True, True),
    ("HALL_ENG-210", "HALL_ENG", "210", "LAB", 36, 1250, True, False),
    ("HALL_ENG-214", "HALL_ENG", "214", "LECTURE", 55, 1100, True, True),
    ("HALL_SCI-102", "HALL_SCI", "102", "AUDITORIUM", 140, 2200, True, True),
    ("HALL_SCI-205", "HALL_SCI", "205", "LAB", 32, 1300, False, False),
    ("HALL_SCI-310", "HALL_SCI", "310", "LECTURE", 48, 960, True, True),
    ("HALL_ART-110", "HALL_ART", "110", "LECTURE", 45, 900, False, True),
    ("HALL_ART-202", "HALL_ART", "202", "SEMINAR", 24, 580, False, True),
    ("HALL_ART-305", "HALL_ART", "305", "LECTURE", 40, 840, True, True),
    ("HALL_BUS-120", "HALL_BUS", "120", "LECTURE", 65, 1280, True, True),
    ("HALL_BUS-220", "HALL_BUS", "220", "SEMINAR", 28, 680, True, True),
    ("HALL_HLT-115", "HALL_HLT", "115", "LAB", 32, 1350, True, False),
    ("HALL_REG2-101", "HALL_REG2", "101", "LECTURE", 45, 920, True, True),
    ("HALL_REG2-102", "HALL_REG2", "102", "LECTURE", 38, 780, True, True),
    ("HALL_REG2-104", "HALL_REG2", "104", "SEMINAR", 26, 620, True, True),
    ("HALL_REG2-201", "HALL_REG2", "201", "LAB", 32, 1150, True, False),
    ("HALL_REG3-101", "HALL_REG3", "101", "LECTURE", 42, 880, True, True),
    ("HALL_REG3-102", "HALL_REG3", "102", "LECTURE", 36, 760, True, True),
    ("HALL_REG3-104", "HALL_REG3", "104", "SEMINAR", 24, 580, False, True),
    ("HALL_REG3-201", "HALL_REG3", "201", "LAB", 30, 1100, True, False),
]

RESIDENCE_HALLS = [
    ("RH_QUAD", "CAMP_01", "Founders Quadrangle", "TRADITIONAL", 680, 40, 3450.00, 1968),
    ("RH_STEM", "CAMP_01", "Innovation Suites", "SUITE", 520, 0, 4450.00, 2012),
    ("RH_NORTH", "CAMP_01", "North Commons Apartments", "APARTMENT", 420, 0, 5200.00, 2020),
    ("RH_REG2", "CAMP_02", "Regional Commons Hall", "SUITE", 210, 10, 3900.00, 2009),
]

ORIGIN_STATES = [
    ("OH", "39049", "432"),
    ("OH", "39035", "441"),
    ("OH", "39061", "452"),
    ("PA", "42003", "152"),
    ("MI", "26161", "481"),
    ("KY", "21067", "405"),
    ("IL", "17031", "606"),
    ("NY", "36061", "100"),
    ("CA", "06037", "900"),
    ("TX", "48201", "770"),
]

HIGH_SCHOOLS = [
    ("361405", "Columbus North High School", "OH"),
    ("361102", "Cleveland Metro STEM Academy", "OH"),
    ("360880", "Cincinnati Oak Hills High", "OH"),
    ("393410", "Pittsburgh Central Catholic", "PA"),
    ("230210", "Ann Arbor Huron High", "MI"),
    ("140900", "Chicago Lane Tech High", "IL"),
]

FEEDER_COLLEGES = [
    ("003037", "Columbus State Community College", "OH"),
    ("003042", "Cuyahoga Community College", "OH"),
    ("003121", "Sinclair Community College", "OH"),
    ("003235", "Community College of Allegheny", "PA"),
]

OUTCOME_SALARY_BY_PLAN = {
    "CSCI": (84000, 11000, 0.88),
    "MECH": (76000, 8500, 0.86),
    "ELEC": (79000, 9000, 0.87),
    "DATA": (92000, 12000, 0.91),
    "NURS": (73000, 6500, 0.94),
    "ACCT": (66000, 7500, 0.85),
    "FINA": (69000, 8500, 0.82),
    "MBA": (88000, 14000, 0.86),
    "BIOL": (49000, 7000, 0.68),
    "PSYC": (44000, 6500, 0.62),
    "ENGL": (43000, 6000, 0.58),
    "EDUC": (45500, 4500, 0.84),
    "DATA-PB": (83000, 10000, 0.87),
}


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


_BULK_TRIGGER_TABLES: tuple[str, ...] = (
    "sis_person_identity",
    "sis_student_career",
    "sis_student_term_record",
    "sis_student_program_plan_stack",
    "sis_course_catalog",
    "sis_class_sections",
    "sis_student_registrations",
    "sis_financial_aid_awards",
    "sis_admissions_applications",
    "sis_degree_completions",
    "sis_faculty_appointments",
    "sis_transfer_credits",
    "sis_section_instructors",
    "sis_student_cohorts",
    "sis_student_holds",
    "sis_advisor_assignments",
    "sis_student_test_scores",
    "sis_student_prior_education",
    "sis_student_charges",
    "sis_student_payments",
    "gl_finance_transactions",
    "sis_section_meetings",
    "sis_housing_assignments",
    "sis_meal_plan_assignments",
    "adv_constituents",
    "adv_gifts_pledges",
    "adv_alumni_outcomes",
)


def _set_bulk_user_triggers(cur: psycopg2.extensions.cursor, *, enabled: bool) -> None:
    r"""Toggle user audit triggers during initial bulk COPY where timestamps are set explicitly."""
    verb = "ENABLE" if enabled else "DISABLE"
    for tbl in _BULK_TRIGGER_TABLES:
        cur.execute(f"ALTER TABLE {tbl} {verb} TRIGGER USER;")


def copy_rows(
    cur: psycopg2.extensions.cursor,
    table: str,
    columns: list[str],
    rows: Iterable[tuple[object, ...]],
) -> int:
    materialized = rows if isinstance(rows, list) else list(rows)
    count = len(materialized)
    if count == 0:
        return 0
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerows(["\\N" if v is None else v for v in row] for row in materialized)
    buf.seek(0)
    col_list = ", ".join(columns)
    cur.copy_expert(f"COPY {table} ({col_list}) FROM STDIN WITH (FORMAT csv, NULL '\\N')", buf)
    return count


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def assert_not_campus_initialized(data_dir: Path) -> None:
    r"""Abort synthetic seeding if `.campus_initialized` exists to protect real campus records."""
    marker = data_dir / ".campus_initialized"
    if marker.exists():
        raise RuntimeError(
            f"Refusing to run synthetic SIS loader: campus data marker exists at {marker}. "
            "Remove only if intentionally resetting a non-campus sandbox."
        )


def write_synthetic_marker(data_dir: Path, scale: str, seed: int) -> Path:
    r"""Record a local `.synthetic_initialized` marker so production campus cutover cannot mix data."""
    import json

    data_dir.mkdir(parents=True, exist_ok=True)
    marker = data_dir / ".synthetic_initialized"
    marker.write_text(
        json.dumps(
            {
                "initialized_at_utc": datetime.now(UTC).isoformat(),
                "source_mode": "synthetic",
                "scale": scale,
                "seed": seed,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return marker


def main() -> None:
    parser = argparse.ArgumentParser(description="Load deterministic synthetic SIS data.")
    parser.add_argument("--scale", choices=["ci", "full"], default="ci")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    data_dir = Path(__file__).resolve().parents[2] / "data"
    assert_not_campus_initialized(data_dir)

    rng = random.Random(args.seed)
    name_rng = random.Random(args.seed)
    fake = Faker()
    Faker.seed(args.seed)
    first_name_pool = [fake.first_name() for _ in range(2_000)]
    last_name_pool = [fake.last_name() for _ in range(2_000)]

    is_full = args.scale == "full"
    terms = TERMS_FULL if is_full else TERMS_FULL[-10:]
    n_students = 100_000 if is_full else 1_000
    n_faculty = 1_200 if is_full else 60
    sections_per_term = 750 if is_full else 36

    conn = psycopg2.connect(**get_pg_connect_kwargs())
    conn.autocommit = False
    cur = conn.cursor()
    cur.execute("SET LOCAL synchronous_commit = off;")

    cur.execute(
        """
        TRUNCATE TABLE
            adv_alumni_outcomes, adv_gifts_pledges, adv_constituents,
            sis_meal_plan_assignments, sis_housing_assignments, ref_residence_halls,
            sis_section_meetings, ref_rooms, ref_buildings,
            gl_finance_transactions, sis_student_payments, sis_student_charges,
            sis_student_prior_education, sis_student_test_scores,
            sis_advisor_assignments, sis_student_holds, sis_student_cohorts,
            sis_section_instructors,
            sis_registration_events, sis_application_events, sis_financial_aid_events,
            sis_transfer_credits, sis_degree_completions, sis_admissions_applications,
            sis_financial_aid_awards, sis_student_registrations, sis_class_sections,
            sis_course_catalog, sis_faculty_appointments, sis_student_program_plan_stack,
            sis_student_term_record, sis_student_career, sis_person_identity,
            ref_tuition_rates, ref_term_calendar, xw_term_year, ref_terms, ref_campuses
        RESTART IDENTITY CASCADE;
        """
    )
    _set_bulk_user_triggers(cur, enabled=False)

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
        "ref_buildings",
        [
            "building_code", "campus_code", "building_name", "year_built", "year_renovated",
            "asf_gross_sqft", "asf_instructional_sqft", "deferred_maintenance_usd",
            "facility_condition_index",
        ],
        BUILDINGS,
    )
    copy_rows(
        cur,
        "ref_rooms",
        [
            "room_id", "building_code", "room_number", "room_type_code",
            "seat_capacity", "asf_sqft", "has_hybrid_av", "is_general_purpose_classroom",
        ],
        ROOMS,
    )
    copy_rows(
        cur,
        "ref_residence_halls",
        [
            "hall_code", "campus_code", "hall_name", "hall_tier",
            "design_bed_capacity", "offline_maintenance_beds", "term_rate_usd", "year_built",
        ],
        RESIDENCE_HALLS,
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
    # (base_ability, is_first_gen, is_pell_base, entry_idx, career_code, admit_type, is_adult, is_covid_hs, is_vet, home_state)
    person_traits: dict[int, tuple[float, bool, bool, int, str, str, bool, bool, bool, str]] = {}
    # Weight opening term (20183) higher to represent continuing upperclassmen already enrolled at warehouse start.
    fall_weighted = [6 if idx == 0 else (3 if t[2] == "FALL" else 1) for idx, t in enumerate(terms[:-1])]
    state_weights = [28, 22, 18, 8, 6, 5, 4, 3, 3, 3]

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
        is_vet = (not is_fac) and (rng.random() < (0.08 if is_adult else 0.02))
        base_ability = clamp(rng.gauss(3.32 - (0.14 if is_first_gen else 0.0), 0.42), 2.00, 4.00)
        # COVID high-school cohorts show HS GPA inflation (+0.18) despite slightly lower readiness
        reported_hs_gpa = round(clamp(base_ability + (0.18 if is_covid_hs else 0.0), 2.00, 4.00), 3)

        origin_st, origin_fips, origin_zip3 = (
            ("XX", None, None) if is_intl else rng.choices(ORIGIN_STATES, weights=state_weights)[0]
        )
        origin_country = rng.choice(["IND", "CHN", "NGA", "KOR", "BRA"]) if is_intl else "USA"
        person_traits[pid] = (
            base_ability, is_first_gen, is_pell_base, entry_idx,
            career_code, admit_type, is_adult, is_covid_hs, is_vet, origin_st,
        )

        # Test-optional self-selection bias: post-2020 higher-scoring students submit disproportionately
        test_prob = reg_p["test_submit_p"]
        if int(entry_term[:4]) >= 2020:
            test_prob = 0.66 if base_ability >= 3.25 else 0.20
        submitted_test = (not is_fac) and (rng.random() < test_prob)
        sat_val = int(clamp(680 + (base_ability - 2.0) * 340 + rng.gauss(0, 85), 760, 1580)) if submitted_test else None
        act_val = int(clamp(16 + (base_ability - 2.0) * 8 + rng.gauss(0, 2.2), 14, 35)) if submitted_test else None

        ssn_h = hashlib.sha256(f"eduoss-ssn-{pid}".encode()).hexdigest()
        person_rows.append((
            pid, f"U{pid:08d}", ssn_h, name_rng.choice(first_name_pool), name_rng.choice(last_name_pool), None, bdate,
            is_hisp, races[0], races[1], races[2], races[3], races[4],
            rng.choice(["F", "M", "X", "U"] if rng.random() < 0.03 else ["F", "M"]),
            "INTL" if is_intl else "US", "F1" if is_intl else None,
            is_first_gen, "VET" if is_vet else "NONE",
            rng.random() < 0.04, f"{rng.randint(100000, 999999)}",
            reported_hs_gpa, sat_val, act_val,
            origin_st, origin_fips, origin_zip3, origin_country,
            merged_id, now_ts if merged_id else None, "ETL_MDM" if merged_id else None,
            "SIS_OLTP", "etl_loader", now_ts, "etl_loader", now_ts, "etl_loader",
        ))

    fac_ids = list(range(n_students + 1, total_persons + 1))
    fac_profile: dict[int, tuple[str, str, str, str]] = {}
    for fid in fac_ids:
        prog = rng.choice(UG_PROGRAMS)
        fac_profile[fid] = (prog[2], prog[3], rng.choice(["CAMP_01", "CAMP_01", "CAMP_02", "CAMP_03"]), rng.choice(["PROF", "ASSOC", "ASST", "INST"]))

    fac_rows = []
    fac_adjunct_by_term: dict[tuple[str, int], bool] = {}
    for tcode, *_ in terms:
        yr = int(tcode[:4])
        # Higher-ed faculty contingentization: TT/TEN declines from ~58% (2018) to ~46% (2026)
        adj_share = clamp(0.24 + max(0, yr - 2018) * 0.018, 0.24, 0.40)
        inflation_mult = 1.0 + max(0, yr - 2018) * 0.023
        for fid in fac_ids:
            col_c, dept_c, camp_c, base_rank = fac_profile[fid]
            is_adj = (base_rank == "INST" and rng.random() < adj_share * 1.8) or (rng.random() < adj_share * 0.65)
            fac_adjunct_by_term[(tcode, fid)] = is_adj
            tenure_c = "NTT" if is_adj else rng.choices(["TEN", "TT", "NTT"], weights=[48, 28, 24])[0]
            rank_c = "INST" if is_adj else base_rank
            base_sal = {"ENG": 106000, "BUS": 112000, "HLTH": 92000, "ARTS": 74000, "EDU": 68000}.get(col_c, 76000)
            rank_mult = {"PROF": 1.28, "ASSOC": 1.05, "ASST": 0.90, "INST": 0.62}.get(rank_c, 0.85)
            fte_val = 0.50 if is_adj else (1.00 if rng.random() < 0.88 else 0.75)
            contract_mo = 9 if is_adj or rng.random() < 0.82 else 12
            hr_cat = "RESEARCH" if (contract_mo == 12 and rng.random() < 0.35) else "INSTRUCTION"
            has_joint = (not is_adj) and (rng.random() < 0.08)
            sec_dept = "DATA" if has_joint and dept_c == "CS" else ("PSY" if has_joint else None)
            sec_col = "ENG" if sec_dept == "DATA" else ("ARTS" if has_joint else None)
            prim_pct = 75.00 if has_joint else 100.00
            sal_annual = round(base_sal * rank_mult * inflation_mult * fte_val * (1.18 if contract_mo == 12 else 1.0), 2)
            sal_9mo = round(sal_annual * (9.0 / contract_mo), 2)
            sal_band = "BAND_A" if sal_9mo >= 95000 else ("BAND_B" if sal_9mo >= 65000 else "BAND_C")
            fac_rows.append((
                fid, tcode, "CAMP_ONL" if (is_adj and rng.random() < 0.35) else camp_c,
                dept_c, col_c, rank_c, tenure_c, "MS" if is_adj else rng.choice(["PHD", "PHD", "MFA"]),
                fte_val, contract_mo, hr_cat, is_adj, sec_dept, sec_col, prim_pct,
                sal_annual, sal_9mo, sal_band,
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

    rooms_by_campus: dict[str, list[tuple[str, str]]] = {}
    for r in ROOMS:
        b_camp = next(b[1] for b in BUILDINGS if b[0] == r[1])
        rooms_by_campus.setdefault(b_camp, []).append((r[1], r[0]))

    sec_rows, sec_inst_rows, sec_meeting_rows = [], [], []
    sec_keys: dict[str, list[tuple[str, int, float, str, bool]]] = {t[0]: [] for t in terms}
    meeting_slots = [
        ("TR", "10:00:00", "11:15:00", 2.5, True),
        ("TR", "13:00:00", "14:15:00", 2.5, True),
        ("MWF", "10:00:00", "10:50:00", 2.5, True),
        ("MWF", "08:00:00", "08:50:00", 2.5, False),
        ("MW", "16:00:00", "17:15:00", 2.5, False),
    ]
    slot_weights = [32, 26, 18, 12, 12]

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
            lead_fid = rng.choice(fac_ids)
            lead_is_adj = fac_adjunct_by_term[(tcode, lead_fid)]
            sec_rows.append((
                tcode, crn, c_id, f"{s_idx:03d}", campus, method,
                "LAB" if is_lab else "LEC", not is_lab,
                "8W1" if method == "ONLN" and s_idx % 6 == 0 else "FULL",
                start_dt, start_dt + timedelta(days=14), start_dt + timedelta(days=105),
                f"COMB_{tcode}_{s_idx // 2}" if s_idx % 12 == 0 else None, True,
                "CANC" if is_canc else "OPEN", now_ts if is_canc else None,
                "sched_admin" if is_canc else None, "LOW_ENRL" if is_canc else None,
                40, 10, lead_fid,
                "SIS_OLTP", "sched_admin", now_ts, "sched_admin", now_ts, "sched_admin",
            ))
            if not is_canc:
                sec_keys[tcode].append((crn, int(course[7]), course[12], method, lead_is_adj))
                has_co = (s_idx % 7 == 0) and (len(fac_ids) > 1)
                sec_inst_rows.append((
                    tcode, crn, lead_fid, "PRIMARY", True,
                    75.00 if has_co else 100.00, 0.25 if has_co else 0.33,
                    "SIS_OLTP", "sched_admin", now_ts, "sched_admin", now_ts, "sched_admin",
                ))
                if has_co:
                    co_fid = fac_ids[(fac_ids.index(lead_fid) + 1) % len(fac_ids)]
                    sec_inst_rows.append((
                        tcode, crn, co_fid, "LAB_TA" if is_lab else "CO_TAUGHT", False,
                        25.00, 0.10,
                        "SIS_OLTP", "sched_admin", now_ts, "sched_admin", now_ts, "sched_admin",
                    ))
                if method != "ONLN":
                    b_code, r_id = rng.choice(rooms_by_campus.get(campus, rooms_by_campus["CAMP_01"]))
                    days_p, st_t, en_t, wch, prime = rng.choices(meeting_slots, weights=slot_weights)[0]
                    sec_meeting_rows.append((
                        tcode, crn, 1, b_code, r_id, days_p, st_t, en_t, wch, prime,
                        "SIS_OLTP", "sched_admin", now_ts, "sched_admin", now_ts, "sched_admin",
                    ))

    career_rows, str_rows, stack_rows, reg_rows, aid_rows = [], [], [], [], []
    app_rows, comp_rows, trns_rows, reg_evt_rows, aid_evt_rows = [], [], [], [], []
    cohort_rows, hold_rows, advisor_rows, test_score_rows, prior_ed_rows = [], [], [], [], []
    charge_rows, payment_rows, gl_rows = [], [], []
    housing_rows, meal_rows = [], []
    adv_constit_rows, adv_gift_rows, adv_outcome_rows = [], [], []

    counts: dict[str, int] = {
        "persons": 0, "apps": 0, "careers": 0, "term_records": 0, "stack": 0,
        "regs": 0, "aid": 0, "completions": 0, "charges": 0, "holds": 0,
        "tests": 0, "housing": 0, "gl": 0, "outcomes": 0,
    }

    # Flush reference, faculty, catalog, and section tables early so student batch loops stay low-memory
    counts["persons"] += copy_rows(
        cur,
        "sis_person_identity",
        [
            "person_id", "university_id", "ssn_hash", "legal_first_name", "legal_last_name",
            "preferred_name", "birth_date", "is_hispanic_latino", "is_race_aian", "is_race_asian",
            "is_race_black", "is_race_nhpi", "is_race_white", "sex_code", "citizenship_code",
            "visa_type", "is_first_gen", "veteran_status_code", "has_ferpa_directory_opt_out",
            "high_school_ceeb", "hs_gpa", "sat_composite", "act_composite",
            "home_state_code", "home_county_fips", "home_postal_prefix", "origin_country_code",
            "merged_into_person_id", "merged_at", "merged_by",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        person_rows,
    )
    person_rows.clear()
    copy_rows(
        cur,
        "sis_faculty_appointments",
        [
            "person_id", "term_code", "appointment_campus_code", "primary_dept_code",
            "primary_college_code", "rank_code", "tenure_status_code", "highest_degree_code",
            "fte_allocation", "contract_months", "ipeds_hr_category", "is_adjunct",
            "secondary_dept_code", "secondary_college_code", "primary_dept_fte_pct",
            "salary_base_annual", "salary_9mo_equated", "salary_band",
            "source_system_code", "source_user_id",
            "created_at", "created_by", "updated_at", "updated_by",
        ],
        fac_rows,
    )
    fac_rows.clear()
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
    cat_rows.clear()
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
    sec_rows.clear()
    copy_rows(
        cur,
        "sis_section_instructors",
        [
            "term_code", "crn", "person_id", "instructional_role_code",
            "is_primary_instructor", "responsibility_pct", "workload_fte",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        sec_inst_rows,
    )
    sec_inst_rows.clear()
    copy_rows(
        cur,
        "sis_section_meetings",
        [
            "term_code", "crn", "meeting_seq", "building_code", "room_id",
            "days_pattern", "start_time", "end_time", "weekly_contact_hours", "is_prime_time",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        sec_meeting_rows,
    )
    sec_meeting_rows.clear()
    gc.collect()

    def _flush_student_batch() -> None:
        counts["persons"] += copy_rows(
            cur,
            "sis_person_identity",
            [
                "person_id", "university_id", "ssn_hash", "legal_first_name", "legal_last_name",
                "preferred_name", "birth_date", "is_hispanic_latino", "is_race_aian", "is_race_asian",
                "is_race_black", "is_race_nhpi", "is_race_white", "sex_code", "citizenship_code",
                "visa_type", "is_first_gen", "veteran_status_code", "has_ferpa_directory_opt_out",
                "high_school_ceeb", "hs_gpa", "sat_composite", "act_composite",
                "home_state_code", "home_county_fips", "home_postal_prefix", "origin_country_code",
                "merged_into_person_id", "merged_at", "merged_by",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            person_rows,
        )
        counts["careers"] += copy_rows(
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
        counts["term_records"] += copy_rows(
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
        counts["stack"] += copy_rows(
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
        counts["regs"] += copy_rows(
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
        counts["aid"] += copy_rows(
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
        counts["apps"] += copy_rows(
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
        counts["completions"] += copy_rows(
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
        copy_rows(
            cur,
            "sis_student_cohorts",
            [
                "person_id", "career_id", "cohort_code", "cohort_term_code", "end_term_code", "is_active",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            cohort_rows,
        )
        counts["holds"] += copy_rows(
            cur,
            "sis_student_holds",
            [
                "person_id", "term_code", "hold_type_code", "hold_category",
                "blocks_registration", "blocks_transcript", "amount_owed_usd",
                "placed_at", "released_at", "release_reason_code",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            hold_rows,
        )
        copy_rows(
            cur,
            "sis_advisor_assignments",
            [
                "person_id", "career_id", "term_code", "advisor_id", "advisor_role_code",
                "effective_from_date", "effective_to_date", "is_primary",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            advisor_rows,
        )
        counts["tests"] += copy_rows(
            cur,
            "sis_student_test_scores",
            [
                "person_id", "test_type_code", "test_scale_version", "test_date", "composite_score",
                "subscore_erw", "subscore_english", "subscore_math", "subscore_reading", "subscore_science",
                "is_official", "is_considered_in_decision", "is_superscore_eligible",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            test_score_rows,
        )
        copy_rows(
            cur,
            "sis_student_prior_education",
            [
                "person_id", "institution_ceeb", "institution_name", "institution_type_code",
                "institution_state_code", "graduation_date", "prior_gpa", "gpa_scale",
                "is_weighted_gpa", "normalized_gpa_4pt", "class_rank", "class_size", "degree_earned_code",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            prior_ed_rows,
        )
        counts["housing"] += copy_rows(
            cur,
            "sis_housing_assignments",
            [
                "person_id", "career_id", "term_code", "hall_code", "room_occupancy_type",
                "housing_status_code", "billed_housing_rate", "prorated_credit_usd",
                "move_in_date", "move_out_date",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            housing_rows,
        )
        copy_rows(
            cur,
            "sis_meal_plan_assignments",
            [
                "person_id", "term_code", "meal_plan_code", "billed_meal_rate", "plan_status_code",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            meal_rows,
        )
        counts["charges"] += copy_rows(
            cur,
            "sis_student_charges",
            [
                "person_id", "career_id", "term_code", "fiscal_year", "charge_code",
                "charge_status_code", "charge_date", "gross_amount", "waiver_amount",
                "refund_amount", "net_billed_amount", "is_frozen",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            charge_rows,
        )
        copy_rows(
            cur,
            "sis_student_payments",
            [
                "person_id", "term_code", "payment_date", "payment_source_code",
                "amount_usd", "is_third_party_sponsor", "is_bad_debt_writeoff",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            payment_rows,
        )
        copy_rows(
            cur,
            "adv_constituents",
            [
                "constituent_id", "person_id", "constituent_type_code", "first_degree_year",
                "primary_college_code", "is_living", "is_degree_holder", "is_solicitable",
                "lifetime_giving_usd", "wealth_rating_tier",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            adv_constit_rows,
        )
        copy_rows(
            cur,
            "adv_gifts_pledges",
            [
                "constituent_id", "fiscal_year", "gift_date", "gift_type_code",
                "designation_purpose", "fund_restriction_type", "is_hard_credit",
                "pledge_commitment_usd", "amount_usd",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            adv_gift_rows,
        )
        counts["outcomes"] += copy_rows(
            cur,
            "adv_alumni_outcomes",
            [
                "person_id", "career_id", "award_term_code", "survey_window_months",
                "outcome_status_code", "is_in_field_employment", "employer_industry_naics",
                "annual_starting_salary_usd", "continuing_ed_institution", "knowledge_rate_source",
                "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
            ],
            adv_outcome_rows,
        )
        for lst in (
            person_rows, career_rows, str_rows, stack_rows, reg_rows, aid_rows,
            app_rows, comp_rows, trns_rows, reg_evt_rows, aid_evt_rows,
            cohort_rows, hold_rows, advisor_rows, test_score_rows, prior_ed_rows,
            housing_rows, meal_rows, charge_rows, payment_rows,
            adv_constit_rows, adv_gift_rows, adv_outcome_rows,
        ):
            lst.clear()
        gc.collect()

    career_id_seq = 1
    stack_id_seq = 1
    constit_id_seq = 1
    extra_pid_seq = total_persons + 1
    # Track cumulative bursar/aid/housing volume per (fiscal_year, campus) to reconcile GL totals
    gl_acc: dict[tuple[int, str], dict[str, float]] = {}

    def _gl_add(fy: int, camp: str, key: str, amt: float) -> None:
        bucket = gl_acc.setdefault(
            (fy, camp),
            {"tuition_gross": 0.0, "schol_allow": 0.0, "aux_rev": 0.0, "fed_grants": 0.0},
        )
        bucket[key] += amt

    for pid in range(1, n_students + 1):
        (
            base_ability, is_first_gen, is_pell_base, entry_idx,
            career_code, admit_type, is_adult, is_covid_hs, is_vet, _home_state,
        ) = person_traits[pid]
        entry_term = terms[entry_idx][0]
        entry_dt = terms[entry_idx][9]
        reg_p = regime_params(entry_term)

        campus_w = [30, 15, 10, 45] if (is_adult or career_code == "PB") else [66, 14, 10, 10]
        campus = rng.choices(["CAMP_01", "CAMP_02", "CAMP_03", "CAMP_ONL"], weights=campus_w)[0]
        if career_code == "GR":
            prog = rng.choices(GR_PROGRAMS, weights=[20, 14, 22, 10, 8, 12, 9, 5])[0]
        elif career_code == "PB":
            prog = rng.choice(PB_PROGRAMS)
        else:
            prog = rng.choice(UG_PROGRAMS)

        is_common_app = (career_code == "UG") and (rng.random() < reg_p["common_app_p"])
        app_src = "COMMON_APP" if is_common_app else "SLATE_CRM"
        app_ts = datetime.combine(entry_dt - timedelta(days=120), datetime.min.time(), tzinfo=UTC)
        is_admitted = rng.random() < (0.81 if is_common_app else 0.76)
        confirm_p = 0.28 if is_common_app else 0.62
        is_confirmed = is_admitted and (rng.random() < confirm_p)
        # 2024-25 FAFSA delay increased summer melt by ~5 pts
        melt_boost = 0.05 if int(entry_term[:4]) >= 2024 else 0.0
        is_melted = is_confirmed and (rng.random() < ((0.18 if is_common_app else 0.10) + melt_boost))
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
            e_st, e_fips, e_zip = rng.choices(ORIGIN_STATES, weights=state_weights)[0]
            ssn_h = hashlib.sha256(f"eduoss-ssn-{e_pid}".encode()).hexdigest()
            person_rows.append((
                e_pid, f"U{e_pid:08d}", ssn_h, fake.first_name(), fake.last_name(), None,
                fake.date_of_birth(minimum_age=17, maximum_age=22),
                rng.random() < 0.15, False, rng.random() < 0.10, rng.random() < 0.16, False, True,
                rng.choice(["F", "M"]), "US", None, rng.random() < 0.30, "NONE", False,
                f"{rng.randint(100000, 999999)}", round(e_ability, 3), None, None,
                e_st, e_fips, e_zip, "USA",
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

        # Pre-college prior education (HS weighted/unweighted + optional 2yr CC for transfers/dual)
        hs_ceeb, hs_name, hs_st = rng.choice(HIGH_SCHOOLS)
        is_wt = rng.random() < 0.35
        gpa_sc = 5.00 if is_wt else 4.00
        raw_hs = round(clamp(base_ability + (0.18 if is_covid_hs else 0.0), 2.0, 4.0), 3)
        scaled_hs = round(min(5.0, raw_hs * 1.15), 3) if is_wt else raw_hs
        c_size = rng.randint(160, 620)
        c_rank = int(clamp(c_size * (1.0 - (raw_hs - 1.8) / 2.4), 1, c_size))
        prior_ed_rows.append((
            pid, hs_ceeb, hs_name, "HIGH_SCHOOL", hs_st,
            entry_dt - timedelta(days=95), scaled_hs, gpa_sc, is_wt, raw_hs,
            c_rank, c_size, "HS_DIP",
            app_src, "slate_sync", now_ts, "slate_sync", now_ts, "slate_sync",
        ))
        if admit_type in ("TRNS", "DUAL"):
            cc_ceeb, cc_name, cc_st = rng.choice(FEEDER_COLLEGES)
            prior_ed_rows.append((
                pid, cc_ceeb, cc_name, "CC_2YR", cc_st,
                entry_dt - timedelta(days=30), round(clamp(base_ability - 0.15, 2.0, 4.0), 3),
                4.00, False, round(clamp(base_ability - 0.15, 2.0, 4.0), 3),
                None, None, "AA" if admit_type == "TRNS" and rng.random() < 0.45 else None,
                "SIS_OLTP", "transfer_eval", now_ts, "transfer_eval", now_ts, "transfer_eval",
            ))

        # Multi-sitting SAT / ACT test scores with realistic test-optional consideration & superscoring
        yr_entry = int(entry_term[:4])
        test_prob = reg_p["test_submit_p"] if yr_entry < 2020 else (0.66 if base_ability >= 3.25 else 0.22)
        if career_code == "UG" and rng.random() < test_prob:
            considered = True if yr_entry < 2020 else (rng.random() < 0.78)
            use_act = rng.random() < 0.42
            n_sittings = 2 if rng.random() < 0.48 else 1
            for sit_idx in range(n_sittings):
                sit_dt = entry_dt - timedelta(days=300 - sit_idx * 90)
                if use_act:
                    eng = int(clamp(16 + (base_ability - 2.0) * 8.2 + rng.gauss(0, 2.5), 11, 36))
                    mth = int(clamp(16 + (base_ability - 2.0) * 8.0 + rng.gauss(0, 2.5), 11, 36))
                    rdg = int(clamp(16 + (base_ability - 2.0) * 8.3 + rng.gauss(0, 2.5), 11, 36))
                    is_enh = yr_entry >= 2025 and rng.random() < 0.30
                    sci = None if is_enh else int(clamp(16 + (base_ability - 2.0) * 7.8 + rng.gauss(0, 2.5), 11, 36))
                    parts = [eng, mth, rdg] if sci is None else [eng, mth, rdg, sci]
                    comp = int(sum(parts) / len(parts) + 0.5)
                    test_score_rows.append((
                        pid, "ACT", "ACT_ENH" if is_enh else "ACT_STD", sit_dt, comp,
                        None, eng, mth, rdg, sci,
                        rng.random() < 0.90, considered, True,
                        app_src, "slate_sync", now_ts, "slate_sync", now_ts, "slate_sync",
                    ))
                else:
                    erw = int(clamp(340 + (base_ability - 2.0) * 165 + rng.gauss(0, 45), 340, 790) // 10 * 10)
                    mth = int(clamp(340 + (base_ability - 2.0) * 175 + rng.gauss(0, 45), 340, 800) // 10 * 10)
                    test_score_rows.append((
                        pid, "SAT", "SAT_2016", sit_dt, erw + mth,
                        erw, None, mth, None, None,
                        rng.random() < 0.92, considered, True,
                        app_src, "slate_sync", now_ts, "slate_sync", now_ts, "slate_sync",
                    ))
            if base_ability >= 3.2 and prog[2] == "ENG" and rng.random() < 0.55:
                test_score_rows.append((
                    pid, "AP_CALC", "AP_5PT", entry_dt - timedelta(days=110),
                    rng.choices([3, 4, 5], weights=[25, 40, 35])[0],
                    None, None, None, None, None, True, False, False,
                    "SLATE_CRM", "slate_sync", now_ts, "slate_sync", now_ts, "slate_sync",
                ))
        if career_code == "UG":
            aleks = int(clamp(35 + (base_ability - 2.0) * 26 + rng.gauss(0, 10), 14, 98))
            test_score_rows.append((
                pid, "ALEKS_MATH", "ALEKS_100", entry_dt - timedelta(days=45), aleks,
                None, None, aleks, None, None, True, False, False,
                "SIS_OLTP", "placement_svc", now_ts, "placement_svc", now_ts, "placement_svc",
            ))

        cid = career_id_seq
        career_id_seq += 1

        # Sub-cohorts (IPEDS OM / student success)
        if is_first_gen:
            cohort_rows.append((pid, cid, "FIRST_GEN", entry_term, None, True, "SIS_OLTP", "cohort_job", now_ts, "cohort_job", now_ts, "cohort_job"))
        if is_pell_base:
            cohort_rows.append((pid, cid, "PELL_COHORT", entry_term, None, True, "SIS_OLTP", "cohort_job", now_ts, "cohort_job", now_ts, "cohort_job"))
        if is_first_gen and is_pell_base and rng.random() < 0.40:
            cohort_rows.append((pid, cid, "TRIO", entry_term, None, True, "SIS_OLTP", "cohort_job", now_ts, "cohort_job", now_ts, "cohort_job"))
        if career_code == "UG" and base_ability >= 3.65 and rng.random() < 0.55:
            cohort_rows.append((pid, cid, "HONORS", entry_term, None, True, "SIS_OLTP", "cohort_job", now_ts, "cohort_job", now_ts, "cohort_job"))
        if is_adult and rng.random() < 0.50:
            cohort_rows.append((pid, cid, "ADULT_RETURN", entry_term, None, True, "SIS_OLTP", "cohort_job", now_ts, "cohort_job", now_ts, "cohort_job"))
        if is_vet:
            cohort_rows.append((pid, cid, "MIL_VET", entry_term, None, True, "SIS_OLTP", "cohort_job", now_ts, "cohort_job", now_ts, "cohort_job"))

        # Housing & live-on determination (drives realistic live-on retention lift)
        is_covid_entry = entry_term in ("20203", "20211", "20213")
        live_on_p = (0.42 if is_covid_entry else 0.66) if (career_code == "UG" and admit_type == "FTFT" and campus != "CAMP_ONL") else 0.08
        lives_on_campus = (campus in ("CAMP_01", "CAMP_02")) and (rng.random() < live_on_p)

        graduated = (entry_idx <= len(terms) - 4) and (rng.random() < (0.36 if (base_ability > 3.1 or lives_on_campus) else 0.18))
        comp_term = terms[entry_idx + 3][0] if graduated else None
        career_rows.append((
            cid, pid, career_code, 1, campus, entry_term, admit_type,
            "COMP" if graduated else "ACTV", comp_term, round(clamp(base_ability - 0.1, 1.5, 4.0), 3),
            120.0 if graduated else 45.0,
            "SIS_OLTP", "reg_admin", now_ts, "reg_admin", now_ts, "reg_admin",
        ))

        if admit_type == "TRNS" or rng.random() < 0.18:
            tr_att = 30.0 if admit_type == "TRNS" else 6.0
            tr_acc = round(tr_att * rng.uniform(0.76, 0.94), 2) if admit_type == "TRNS" else tr_att
            trns_rows.append((
                pid, cid, entry_term, "TRNS" if admit_type == "TRNS" else "AP",
                rng.choice(FEEDER_COLLEGES)[0], "TRNS 101", 2, tr_att, tr_acc, "TR", rng.random() < 0.85,
                "SIS_OLTP", "transfer_eval", now_ts, "transfer_eval", now_ts, "transfer_eval",
            ))

        # Bursar hold risk raises stopout likelihood even for academically eligible students
        has_bursar_hold_risk = is_pell_base and (rng.random() < 0.14)
        housing_lift = -0.055 if lives_on_campus else 0.0
        hold_penalty = 0.14 if has_bursar_hold_risk else 0.0
        stopout_p = clamp(
            0.18 - (base_ability - 3.0) * 0.10 + (0.06 if is_pell_base else 0.0) + reg_p["attrit_boost"] + housing_lift + hold_penalty,
            0.03,
            0.45,
        )
        will_stopout_y1 = (not graduated) and (rng.random() < stopout_p)
        max_len = 4 if graduated else (2 if will_stopout_y1 else rng.randint(3, max(3, len(terms) - entry_idx)))
        active_end = min(len(terms), entry_idx + max_len)
        cur_prog = prog
        lead_advisor = rng.choice(fac_ids)

        for t_i in range(entry_idx, active_end):
            tcode, _, t_season, acad_yr, _, aid_yr, _, _, _, start_dt, _ = terms[t_i]
            t_reg_p = regime_params(tcode)
            census_dt = start_dt + timedelta(days=14)
            fy = acad_yr + 1  # Fall YYYY3 & Spring (YYYY+1)1 sit in FY(YYYY+1)
            is_wdrl = (t_i > entry_idx) and (rng.random() < (t_reg_p["wdrl_p"] * (2.2 if will_stopout_y1 else 0.8)))
            enr_status = "WDRL" if is_wdrl else "ENRL"
            res_w = [35, 35, 20, 10] if campus == "CAMP_ONL" else [68, 18, 8, 6]
            residency = None if rng.random() < 0.015 else rng.choices(["IN", "OUT", "REC", "INT"], weights=res_w)[0]
            is_pell = (career_code == "UG") and (is_pell_base or (aid_yr >= 2024 and rng.random() < 0.12))
            # Reflect realistic contemporaneous academic struggle ahead of Y1 stopout (except pure bursar-hold stopouts)
            term_rng = random.Random(args.seed * 1000003 + pid * 97 + t_i * 31)
            stopout_gpa_drag = -0.62 if (will_stopout_y1 and not has_bursar_hold_risk) else (-0.12 if will_stopout_y1 else 0.0)
            term_gpa = round(clamp(base_ability + stopout_gpa_drag - (0.35 if is_wdrl else 0.08) + rng.gauss(0, 0.36), 0.5, 4.0), 3)

            pt_p = 0.85 if admit_type == "DUAL" else (0.58 if is_adult else (0.28 if will_stopout_y1 else 0.14))
            enr_load = "PT" if rng.random() < pt_p else "FT"
            if admit_type == "DUAL":
                att_cr = float(term_rng.choices([3.0, 6.0], weights=[35, 65])[0])
            elif enr_load == "PT":
                att_cr = float(term_rng.choices([6.0, 9.0, 10.0, 11.0], weights=[25, 45, 15, 15])[0])
            else:
                ft_weights = [32, 16, 16, 20, 10, 4, 2] if will_stopout_y1 else [16, 12, 14, 32, 16, 6, 4]
                att_cr = float(term_rng.choices([12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0], weights=ft_weights)[0])
            term_st_type = "CONT" if t_i > entry_idx else ("FTFT" if admit_type == "GRAD" else admit_type)
            if is_wdrl:
                earned_drop = float(term_rng.choice([3.0, 6.0, 9.0]))
            elif term_gpa < 2.0 or (will_stopout_y1 and term_gpa < 2.6):
                earned_drop = float(term_rng.choices([0.0, 3.0, 4.0, 6.0, 9.0], weights=[12, 34, 18, 26, 10])[0])
            elif term_gpa < 2.4:
                earned_drop = float(term_rng.choices([0.0, 3.0, 4.0], weights=[48, 38, 14])[0])
            else:
                earned_drop = float(term_rng.choices([0.0, 3.0], weights=[90, 10])[0])
            str_rows.append((
                pid, cid, tcode, campus, term_st_type,
                enr_status,
                datetime.combine(census_dt + timedelta(days=18), datetime.min.time(), tzinfo=UTC) if is_wdrl else None,
                "reg_counselor" if is_wdrl else None,
                rng.choice(["VOL", "FIN", "MED"]) if is_wdrl else None,
                census_dt + timedelta(days=15) if is_wdrl else None,
                residency, "PROB" if term_gpa < 2.0 else "GOOD", enr_load,
                att_cr, max(0.0, att_cr - earned_drop),
                term_gpa, round(clamp((base_ability + term_gpa) / 2.0, 1.0, 4.0), 3),
                is_pell, lead_advisor,
                True, datetime.combine(census_dt, datetime.min.time(), tzinfo=UTC), "census_job",
                "SIS_OLTP", "reg_admin", now_ts, "reg_admin", now_ts, "reg_admin",
            ))

            # Advisors (faculty advisor + success coach for first-gen/Pell/probation)
            advisor_rows.append((
                pid, cid, tcode, lead_advisor, "FAC_ADVISOR", start_dt, None, True,
                "SIS_OLTP", "adv_assign", now_ts, "adv_assign", now_ts, "adv_assign",
            ))
            if is_first_gen or is_pell or term_gpa < 2.3:
                coach_id = fac_ids[(fac_ids.index(lead_advisor) + 1) % len(fac_ids)]
                advisor_rows.append((
                    pid, cid, tcode, coach_id, "SUCCESS_COACH", start_dt, None, False,
                    "SIS_OLTP", "adv_assign", now_ts, "adv_assign", now_ts, "adv_assign",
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
                # NACE 6-month post-graduation outcomes + Alumni Constituent record
                out_stat = rng.choices(
                    ["EMPLOYED_FT", "GRAD_SCHOOL", "EMPLOYED_PT", "SEEKING", "NOT_SEEKING"],
                    weights=[64, 21, 6, 6, 3],
                )[0]
                sal_mean, sal_sd, in_fld_p = OUTCOME_SALARY_BY_PLAN.get(cur_prog[1], (52000, 8000, 0.72))
                sal_usd = round(clamp(rng.gauss(sal_mean, sal_sd), 28000, 145000), 2) if out_stat == "EMPLOYED_FT" else None
                adv_outcome_rows.append((
                    pid, cid, tcode, 6, out_stat,
                    (rng.random() < in_fld_p) if out_stat in ("EMPLOYED_FT", "EMPLOYED_PT") else None,
                    "541511" if cur_prog[2] == "ENG" else ("622110" if cur_prog[2] == "HLTH" else "611310"),
                    sal_usd,
                    "State Flagship University" if out_stat == "GRAD_SCHOOL" else None,
                    rng.choices(["SURVEY", "LINKEDIN_NSC", "CAREER_SVC"], weights=[55, 30, 15])[0],
                    "CAREER_OUT", "career_ctr", now_ts, "career_ctr", now_ts, "career_ctr",
                ))
                c_id = constit_id_seq
                constit_id_seq += 1
                # Recent alumni participation rate ~6.5% (lower than pre-2018 baseline)
                gave_recent = rng.random() < 0.068
                gift_amt = round(rng.choice([25.0, 50.0, 100.0, 250.0, 1000.0]), 2) if gave_recent else 0.0
                adv_constit_rows.append((
                    c_id, pid, "ALUMNI", acad_yr, cur_prog[2], True, True, True,
                    gift_amt, "MID" if gift_amt >= 250 else "BASE",
                    "ADVANCE_CRM", "adv_sync", now_ts, "adv_sync", now_ts, "adv_sync",
                ))
                if gave_recent:
                    adv_gift_rows.append((
                        c_id, fy, start_dt + timedelta(days=150), "OUTRIGHT",
                        "ANNUAL_FUND" if gift_amt < 1000 else "SCHOLARSHIP_ENDOW",
                        "UNRESTRICTED" if gift_amt < 1000 else "RESTRICTED_ENDOW",
                        True, 0.00, gift_amt,
                        "ADVANCE_CRM", "adv_sync", now_ts, "adv_sync", now_ts, "adv_sync",
                    ))

            n_courses = 2 if admit_type == "DUAL" else (3 if enr_load == "PT" else (5 if att_cr >= 15.0 else 4))
            avail_secs = sec_keys[tcode]
            k_pick = min(n_courses, len(avail_secs))
            is_covid_period = tcode in ("20203", "20211", "20213")
            inpr_pool = [s for s in avail_secs if s[3] == "INPR"]
            hybr_pool = [s for s in avail_secs if s[3] == "HYBR"]
            onln_pool = [s for s in avail_secs if s[3] == "ONLN"]
            # Probabilistic modality assignment: CAMP_ONL takes ONLN/HYBR; residential campuses draw INPR probabilistically
            # with a realistic moderate engagement shift (no deterministic target leakage into weekly contact hours).
            if campus == "CAMP_ONL" and (onln_pool or hybr_pool):
                n_onln = sum(1 for _ in range(k_pick) if term_rng.random() < 0.90)
                n_onln = min(len(onln_pool), n_onln)
                n_hybr = min(len(hybr_pool), k_pick - n_onln)
                chosen_secs = term_rng.sample(onln_pool, k=n_onln) + term_rng.sample(hybr_pool, k=n_hybr)
                if len(chosen_secs) < k_pick:
                    rem_pool = [s for s in (onln_pool + hybr_pool) if s not in chosen_secs]
                    chosen_secs.extend(term_rng.sample(rem_pool, k=min(len(rem_pool), k_pick - len(chosen_secs))))
            elif inpr_pool and (onln_pool or hybr_pool):
                base_inpr_p = 0.48 if is_covid_period else (0.78 if acad_yr < 2020 else 0.70)
                if will_stopout_y1:
                    base_inpr_p = max(0.25, base_inpr_p - 0.14)
                n_inpr = sum(1 for _ in range(k_pick) if term_rng.random() < base_inpr_p)
                n_inpr = min(len(inpr_pool), n_inpr)
                other_pool = hybr_pool + onln_pool
                n_other = min(len(other_pool), k_pick - n_inpr)
                chosen_secs = term_rng.sample(inpr_pool, k=n_inpr) + term_rng.sample(other_pool, k=n_other)
                if len(chosen_secs) < k_pick:
                    rem_pool = [s for s in avail_secs if s not in chosen_secs]
                    chosen_secs.extend(term_rng.sample(rem_pool, k=min(len(rem_pool), k_pick - len(chosen_secs))))
            else:
                chosen_secs = term_rng.sample(avail_secs, k=k_pick)
            has_online_course = any(m == "ONLN" for _, _, _, m, _ in chosen_secs)
            for r_i, (crn, cr_hrs, base_dfw, _sec_method, sec_is_adj) in enumerate(chosen_secs):
                reg_st = "WD" if (r_i == 0 and term_rng.random() < 0.05) else ("DD" if (r_i == 3 and term_rng.random() < 0.04) else "RE")
                cohort_dfw_shift = 0.05 if (is_covid_hs and t_i == entry_idx) else 0.0
                period_dfw_shift = -0.04 if is_covid_period else 0.0
                adj_dfw_shift = 0.035 if (sec_is_adj and cr_hrs >= 3) else 0.0
                stopout_dfw_shift = 0.16 if (will_stopout_y1 and not has_bursar_hold_risk) else 0.0
                dfw_p = clamp(base_dfw + cohort_dfw_shift + period_dfw_shift + adj_dfw_shift + stopout_dfw_shift + (0.07 if is_pell else 0.0) - (base_ability - 3.0) * 0.12, 0.03, 0.60)
                if reg_st != "RE":
                    f_grade = None
                elif term_rng.random() < dfw_p:
                    f_grade = term_rng.choice(["D", "F"])
                else:
                    g_weights = [34, 20, 18, 16, 6, 6] if is_covid_period else [24, 16, 18, 22, 10, 10]
                    f_grade = term_rng.choices(["A", "A-", "B+", "B", "C+", "C"], weights=g_weights)[0]

                # Correlate midterm progress grade with final outcome / impending stopout (realistic early-alert signal)
                if f_grade in ("D", "F") or reg_st == "WD":
                    mid_grade = term_rng.choices(["D", "F", "C", "B"], weights=[44, 26, 22, 8])[0]
                elif will_stopout_y1 and not has_bursar_hold_risk:
                    mid_grade = term_rng.choices(["D", "C", "B", "A"], weights=[34, 36, 22, 8])[0]
                elif f_grade in ("A", "A-"):
                    mid_grade = term_rng.choices(["A", "B", "C", "D"], weights=[62, 28, 8, 2])[0]
                else:
                    mid_grade = term_rng.choices(["A", "B", "C", "D"], weights=[18, 44, 28, 10])[0]

                is_amend = (f_grade in ("D", "F", "C")) and (term_rng.random() < 0.04)
                enr_ts = datetime.combine(start_dt - timedelta(days=20), datetime.min.time(), tzinfo=UTC)
                reg_rows.append((
                    pid, cid, tcode, crn, reg_st, census_dt if reg_st == "RE" else start_dt + timedelta(days=3),
                    cr_hrs, "PF" if (r_i == 2 and term_rng.random() < t_reg_p["pf_p"]) else "GR",
                    mid_grade, f_grade, start_dt + timedelta(days=108),
                    "B" if is_amend else None,
                    datetime.combine(start_dt + timedelta(days=120), datetime.min.time(), tzinfo=UTC) if is_amend else None,
                    "instructor_01" if is_amend else None,
                    "GRADE_APPEAL" if is_amend else None,
                    "R" if (f_grade in ("D", "F") and term_rng.random() < 0.15) else "N", enr_ts,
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

            # Housing & Meal Plan assignments (COVID move-out prorated credit in 20203/20211)
            term_housing_charge = 0.0
            term_meal_charge = 0.0
            if lives_on_campus:
                hall_c, _, _, _, _, _, h_rate, _ = (
                    RESIDENCE_HALLS[3] if campus == "CAMP_02" else rng.choice(RESIDENCE_HALLS[:3])
                )
                moved_out_covid = is_covid_period and rng.random() < 0.14
                prorated_cred = round(h_rate * 0.45, 2) if (moved_out_covid or is_wdrl) else 0.0
                h_stat = "MOVED_OUT" if (moved_out_covid or is_wdrl) else "CHECKED_IN"
                housing_rows.append((
                    pid, cid, tcode, hall_c, rng.choice(["DOUBLE", "SUITE"]), h_stat,
                    h_rate, prorated_cred, start_dt - timedelta(days=3),
                    census_dt + timedelta(days=25) if h_stat == "MOVED_OUT" else None,
                    "HOUSING_SYS", "housing_sync", now_ts, "housing_sync", now_ts, "housing_sync",
                ))
                term_housing_charge = round(h_rate - prorated_cred, 2)
                meal_plan = "UNLIM_PLUS" if t_i == entry_idx else "BLOCK_150"
                m_rate = 2450.00 if meal_plan == "UNLIM_PLUS" else 1850.00
                meal_rows.append((
                    pid, tcode, meal_plan, m_rate, "ACTIVE",
                    "HOUSING_SYS", "housing_sync", now_ts, "housing_sync", now_ts, "housing_sync",
                ))
                term_meal_charge = m_rate

            # Actual Bursar Charges, Institutional Discounting (NACUBO climb), Payments & Holds
            is_post_22 = int(tcode[:4]) >= 2022
            if career_code == "GR":
                tuit_gross = round(att_cr * (1440.0 if residency == "OUT" else (625.0 if is_post_22 else 560.0)), 2)
                t_chg_code = "TUITION_GR"
            else:
                if residency == "OUT":
                    flat = 15420.0 if is_post_22 else 13800.0
                    per_cr = 1285.0 if is_post_22 else 1150.0
                elif residency == "REC":
                    flat = 7980.0 if is_post_22 else 7140.0
                    per_cr = 665.0 if is_post_22 else 595.0
                else:
                    flat = 5700.0 if is_post_22 else 5100.0
                    per_cr = 475.0 if is_post_22 else 425.0
                tuit_gross = round(flat if att_cr >= 12.0 else att_cr * per_cr, 2)
                t_chg_code = "TUITION_UG"

            # NACUBO discounting climb: ~41% (2018) -> ~51% (2025+) for UG merit/need waivers
            yr_num = int(tcode[:4])
            disc_target = clamp(0.41 + max(0, yr_num - 2018) * 0.015, 0.41, 0.52) if career_code == "UG" else 0.18
            waiver_amt = round(tuit_gross * disc_target * (0.65 if is_pell else 0.45), 2) if rng.random() < 0.68 else 0.0
            refund_amt = round((tuit_gross - waiver_amt) * 0.40, 2) if is_wdrl else 0.0
            net_tuit = round(max(0.0, tuit_gross - waiver_amt - refund_amt), 2)
            charge_rows.append((
                pid, cid, tcode, fy, t_chg_code, "ADJUSTED" if is_wdrl else "BILLED",
                start_dt - timedelta(days=10), tuit_gross, waiver_amt, refund_amt, net_tuit, True,
                "BURSAR_SIS", "bursar_bill", now_ts, "bursar_bill", now_ts, "bursar_bill",
            ))
            _gl_add(fy, campus, "tuition_gross", tuit_gross - refund_amt)
            _gl_add(fy, campus, "schol_allow", waiver_amt)

            mand_fee = 725.0 if is_post_22 else 650.0
            charge_rows.append((
                pid, cid, tcode, fy, "FEE_MAND", "BILLED",
                start_dt - timedelta(days=10), mand_fee, 0.00, 0.00, mand_fee, True,
                "BURSAR_SIS", "bursar_bill", now_ts, "bursar_bill", now_ts, "bursar_bill",
            ))
            _gl_add(fy, campus, "tuition_gross", mand_fee)

            extra_fees = mand_fee
            if cur_prog[2] in ("ENG", "HLTH"):
                diff_fee = 450.00
                charge_rows.append((
                    pid, cid, tcode, fy, "FEE_DIFF_PROG", "BILLED",
                    start_dt - timedelta(days=10), diff_fee, 0.00, 0.00, diff_fee, True,
                    "BURSAR_SIS", "bursar_bill", now_ts, "bursar_bill", now_ts, "bursar_bill",
                ))
                extra_fees += diff_fee
                _gl_add(fy, campus, "tuition_gross", diff_fee)
            if has_online_course:
                onln_fee = 180.00
                charge_rows.append((
                    pid, cid, tcode, fy, "FEE_ONLN", "BILLED",
                    start_dt - timedelta(days=10), onln_fee, 0.00, 0.00, onln_fee, True,
                    "BURSAR_SIS", "bursar_bill", now_ts, "bursar_bill", now_ts, "bursar_bill",
                ))
                extra_fees += onln_fee
                _gl_add(fy, campus, "tuition_gross", onln_fee)
            if term_housing_charge > 0:
                charge_rows.append((
                    pid, cid, tcode, fy, "HOUSING_CHG", "BILLED",
                    start_dt - timedelta(days=10), term_housing_charge, 0.00, 0.00, term_housing_charge, True,
                    "BURSAR_SIS", "bursar_bill", now_ts, "bursar_bill", now_ts, "bursar_bill",
                ))
                _gl_add(fy, campus, "aux_rev", term_housing_charge)
            if term_meal_charge > 0:
                charge_rows.append((
                    pid, cid, tcode, fy, "MEAL_CHG", "BILLED",
                    start_dt - timedelta(days=10), term_meal_charge, 0.00, 0.00, term_meal_charge, True,
                    "BURSAR_SIS", "bursar_bill", now_ts, "bursar_bill", now_ts, "bursar_bill",
                ))
                _gl_add(fy, campus, "aux_rev", term_meal_charge)

            total_billed = round(net_tuit + extra_fees + term_housing_charge + term_meal_charge, 2)
            unpaid_gap = round(rng.uniform(550.0, 2200.0), 2) if (has_bursar_hold_risk and t_i == active_end - 1) else 0.0
            paid_amt = round(max(0.0, total_billed - unpaid_gap), 2)
            if paid_amt > 0:
                pmt_src = "VA_GIBILL" if is_vet else ("PLAN_529" if (not is_pell and rng.random() < 0.25) else "OUT_OF_POCKET")
                payment_rows.append((
                    pid, tcode, start_dt + timedelta(days=3), pmt_src, paid_amt,
                    pmt_src == "VA_GIBILL", False,
                    "BURSAR_SIS", "bursar_pmt", now_ts, "bursar_pmt", now_ts, "bursar_pmt",
                ))
            if unpaid_gap >= 450.0:
                hold_rows.append((
                    pid, tcode, "FIN_BURSAR", "FINANCIAL", True, True, unpaid_gap,
                    datetime.combine(census_dt + timedelta(days=30), datetime.min.time(), tzinfo=UTC),
                    None if t_i == active_end - 1 else datetime.combine(census_dt + timedelta(days=55), datetime.min.time(), tzinfo=UTC),
                    None if t_i == active_end - 1 else "PAID_FULL",
                    "BURSAR_SIS", "bursar_hold", now_ts, "bursar_hold", now_ts, "bursar_hold",
                ))
            if term_gpa < 2.0:
                hold_rows.append((
                    pid, tcode, "ACAD_PROB", "ACADEMIC", True, False, None,
                    datetime.combine(start_dt + timedelta(days=112), datetime.min.time(), tzinfo=UTC),
                    None, None,
                    "SIS_OLTP", "acad_standing", now_ts, "acad_standing", now_ts, "acad_standing",
                ))

            if t_season == "FALL":
                # 2024-25 FAFSA Simplification Delay shifted packaging +42 days later
                offer_offset = 18 if aid_yr >= 2024 else 60
                funds: list[tuple[str, float]] = []
                if career_code == "GR":
                    if "PHD" in cur_prog[1] or rng.random() < 0.35:
                        funds.append(("WAIV-GRAD-0001", 8500.00))
                        _gl_add(fy, campus, "schol_allow", 8500.00)
                    if "PHD" in cur_prog[1] and rng.random() < 0.45:
                        funds.append(("INST-ENDW-0001", 4000.00))
                elif is_pell:
                    funds.append(("FEDG-PELL-0001", 3697.50))
                    _gl_add(fy, campus, "fed_grants", 3697.50)
                    _gl_add(fy, campus, "schol_allow", 3697.50 * 0.65)
                elif rng.random() < 0.35:
                    funds.append(("INST-MRIT-0001", 2500.00))
                    _gl_add(fy, campus, "schol_allow", 2500.00)
                if t_reg_p["heerf_p"] > 0 and rng.random() < t_reg_p["heerf_p"]:
                    funds.append(("FEDG-HEER-0001", 1000.00))
                    _gl_add(fy, campus, "fed_grants", 1000.00)
                for fund, amt in funds:
                    sai_val = rng.randint(-1500, 1500) if (aid_yr >= 2024 and is_pell) else rng.randint(0, 12000)
                    aid_rows.append((
                        pid, aid_yr, fund, sai_val, 26500.00,
                        amt, amt, amt, 0.00,
                        start_dt - timedelta(days=offer_offset), now_ts - timedelta(days=offer_offset), "fa_counselor_01",
                        now_ts - timedelta(days=max(7, offer_offset - 12)), f"U{pid:08d}",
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

        if pid % 5_000 == 0:
            _flush_student_batch()

    _flush_student_batch()

    # Historical pre-2018 alumni baseline (shows higher historical donor participation vs recent cohorts)
    n_hist_alumni = 2_000 if is_full else 120
    for _h_i in range(n_hist_alumni):
        c_id = constit_id_seq
        constit_id_seq += 1
        grad_yr = rng.randint(1985, 2017)
        col_c = rng.choice(["ENG", "ARTS", "BUS", "HLTH", "EDU"])
        gave = rng.random() < 0.115
        is_major = gave and (rng.random() < 0.06)
        amt = round(rng.choice([25000.0, 75000.0, 250000.0]) if is_major else rng.choice([50.0, 100.0, 250.0, 500.0]), 2) if gave else 0.0
        adv_constit_rows.append((
            c_id, None, "ALUMNI", grad_yr, col_c, True, True, True,
            amt, "MAJOR" if is_major else "BASE",
            "ADVANCE_CRM", "adv_sync", now_ts, "adv_sync", now_ts, "adv_sync",
        ))
        if gave:
            latest_fy = terms[-1][3] + 1
            adv_gift_rows.append((
                c_id, latest_fy, date(latest_fy - 1, 11, 15),
                "OUTRIGHT" if not is_major else "PLEDGE_PAYMENT",
                "SCHOLARSHIP_ENDOW" if is_major else "ANNUAL_FUND",
                "RESTRICTED_ENDOW" if is_major else "UNRESTRICTED",
                True, round(amt * 2.0, 2) if is_major else 0.00, amt,
                "ADVANCE_CRM", "adv_sync", now_ts, "adv_sync", now_ts, "adv_sync",
            ))

    # IPEDS Finance GL summary entries per fiscal year & campus (with Scholarship Allowance netting + HEERF spike)
    for (fy, camp), vals in sorted(gl_acc.items()):
        post_dt = date(fy, 6, 30)
        inf_mult = 1.0 + max(0, fy - 2019) * 0.048
        tuition_net = round(max(0.0, vals["tuition_gross"] - vals["schol_allow"]), 2)
        state_approp = round((650000.0 if camp == "CAMP_01" else 140000.0) * (1.0 + max(0, fy - 2019) * 0.015), 2)
        gl_entries = [
            ("UNRESTRICTED_OP", "REV_TUITION_NET", "40100", tuition_net),
            ("STATE_APPROPRIATED", "REV_STATE_APPROP", "41100", state_approp),
            ("FEDERAL_SPONSORED", "REV_FED_GRANTS", "42100", round(vals["fed_grants"], 2)),
            ("AUXILIARY", "REV_AUXILIARY", "45100", round(vals["aux_rev"], 2)),
            ("UNRESTRICTED_OP", "EXP_INSTRUCTION", "50100", round((tuition_net + state_approp) * 0.44 * inf_mult, 2)),
            ("FEDERAL_SPONSORED", "EXP_RESEARCH", "50200", round(vals["fed_grants"] * 0.45 + 120000.0, 2)),
            ("UNRESTRICTED_OP", "EXP_ACAD_SUPPORT", "50300", round((tuition_net + state_approp) * 0.12 * inf_mult, 2)),
            ("UNRESTRICTED_OP", "EXP_STUDENT_SVC", "50400", round((tuition_net + state_approp) * 0.13 * inf_mult, 2)),
            ("UNRESTRICTED_OP", "EXP_INST_SUPPORT", "50500", round((tuition_net + state_approp) * 0.15 * inf_mult, 2)),
            ("AUXILIARY", "EXP_AUXILIARY", "55100", round(vals["aux_rev"] * 0.82, 2)),
            ("UNRESTRICTED_OP", "EXP_SCHOLARSHIP_ALLOWANCE", "59100", round(vals["schol_allow"], 2)),
        ]
        for f_type, ipeds_cls, nat_acc, amt in gl_entries:
            gl_rows.append((
                fy, None, camp, f_type, ipeds_cls, nat_acc, amt, post_dt,
                "FINANCE_GL", "gl_close", now_ts, "gl_close", now_ts, "gl_close",
            ))

    counts["gl"] += copy_rows(
        cur,
        "gl_finance_transactions",
        [
            "fiscal_year", "term_code", "campus_code", "fund_type_code",
            "ipeds_functional_class", "natural_account_code", "amount_usd", "posted_date",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        gl_rows,
    )
    copy_rows(
        cur,
        "adv_constituents",
        [
            "constituent_id", "person_id", "constituent_type_code", "first_degree_year",
            "primary_college_code", "is_living", "is_degree_holder", "is_solicitable",
            "lifetime_giving_usd", "wealth_rating_tier",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        adv_constit_rows,
    )
    copy_rows(
        cur,
        "adv_gifts_pledges",
        [
            "constituent_id", "fiscal_year", "gift_date", "gift_type_code",
            "designation_purpose", "fund_restriction_type", "is_hard_credit",
            "pledge_commitment_usd", "amount_usd",
            "source_system_code", "source_user_id", "created_at", "created_by", "updated_at", "updated_by",
        ],
        adv_gift_rows,
    )

    cur.execute(
        "SELECT setval(pg_get_serial_sequence('adv_constituents', 'constituent_id'), "
        "COALESCE((SELECT MAX(constituent_id) FROM adv_constituents), 1));"
    )
    _set_bulk_user_triggers(cur, enabled=True)
    conn.commit()
    cur.close()
    conn.close()
    write_synthetic_marker(data_dir, args.scale, args.seed)
    print(
        f"Seeded --scale {args.scale} (seed={args.seed}): "
        f"persons={counts['persons']}, apps={counts['apps']}, careers={counts['careers']}, "
        f"term_records={counts['term_records']}, stack={counts['stack']}, "
        f"regs={counts['regs']}, aid={counts['aid']}, completions={counts['completions']}, "
        f"charges={counts['charges']}, holds={counts['holds']}, tests={counts['tests']}, "
        f"housing={counts['housing']}, gl={counts['gl']}, outcomes={counts['outcomes']}"
    )


if __name__ == "__main__":
    main()
