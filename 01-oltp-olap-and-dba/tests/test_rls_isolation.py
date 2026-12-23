"""Pytest verification of PostgreSQL RBAC & Row-Level Security (RLS) isolation."""

from __future__ import annotations

import os

import psycopg2
import pytest
from dotenv import load_dotenv

load_dotenv()


def connect_as(user: str, password: str) -> psycopg2.extensions.connection:
    host = os.getenv("SIS_POSTGRES_HOST", "localhost")
    port = int(os.getenv("SIS_POSTGRES_PORT", "5432"))
    try:
        return psycopg2.connect(
            host=host,
            port=port,
            dbname=os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
            user=user,
            password=password,
            connect_timeout=2,
        )
    except psycopg2.OperationalError as exc:
        require_live = (
            os.getenv("CI", "").strip().lower() in {"1", "true", "yes"}
            or os.getenv("EDUOSS_REQUIRE_LIVE_DB", "").strip().lower() in {"1", "true", "yes"}
        )
        msg = str(exc).lower()
        if not require_live and (
            "could not connect" in msg
            or "connection refused" in msg
            or "does not exist" in msg
        ):
            pytest.skip(f"PostgreSQL / edu-oss RLS roles unavailable on {host}:{port}: {exc}")
        raise


def test_dean_engineering_sees_only_eng_students() -> None:
    conn = connect_as("dean_eng_user", "test_eng_pw")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT college_code FROM sis_student_term_record_vw;")
            colleges = {row[0] for row in cur.fetchall() if row[0] is not None}
            assert colleges == {"ENG"}, f"Expected only ENG, saw {colleges}"
    finally:
        conn.close()


def test_dean_engineering_sees_only_eng_sections() -> None:
    conn = connect_as("dean_eng_user", "test_eng_pw")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT college_code FROM sis_student_registrations_vw;")
            colleges = {row[0] for row in cur.fetchall()}
            assert colleges == {"ENG"}, f"Expected only ENG, saw {colleges}"
    finally:
        conn.close()


def test_dean_blocked_from_financial_aid() -> None:
    conn = connect_as("dean_eng_user", "test_eng_pw")
    try:
        for tbl in (
            "sis_financial_aid_awards",
            "sis_student_charges",
            "gl_finance_transactions",
            "adv_constituents",
            "adv_gifts_pledges",
        ):
            with conn.cursor() as cur, pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(f"SELECT COUNT(*) FROM {tbl};")
            conn.rollback()
        with conn.cursor() as cur, pytest.raises(psycopg2.errors.InsufficientPrivilege):
            cur.execute("SELECT salary_base_annual FROM sis_faculty_appointments;")
        conn.rollback()
    finally:
        conn.close()


def test_dean_sees_only_own_college_faculty_and_holds() -> None:
    eng_conn = connect_as("dean_eng_user", "test_eng_pw")
    try:
        with eng_conn.cursor() as cur:
            cur.execute("SELECT DISTINCT primary_college_code FROM sis_faculty_appointments;")
            assert {row[0] for row in cur.fetchall()} == {"ENG"}
            # Dean cannot read non-ENG person_identity, student_career, cohorts, advisors, or section_instructors
            cur.execute(
                """
                SELECT COUNT(*)
                FROM sis_person_identity AS pi
                WHERE NOT EXISTS (
                    SELECT 1 FROM sis_student_program_plan_stack AS pps
                    WHERE pps.person_id = pi.person_id
                )
                AND NOT EXISTS (
                    SELECT 1 FROM sis_faculty_appointments AS fa
                    WHERE fa.person_id = pi.person_id AND fa.primary_college_code = 'ENG'
                );
                """
            )
            assert cur.fetchone()[0] == 0
            cur.execute(
                """
                SELECT COUNT(*)
                FROM sis_section_instructors AS si
                JOIN sis_class_sections AS cs ON cs.term_code = si.term_code AND cs.crn = si.crn
                JOIN sis_course_catalog AS cc ON cc.course_id = cs.course_id
                WHERE cc.college_code <> 'ENG';
                """
            )
            assert cur.fetchone()[0] == 0
    finally:
        eng_conn.close()


def test_finaid_analyst_and_ir_admin_access() -> None:
    fa_conn = connect_as("finaid_user", "test_finaid_pw")
    ir_conn = connect_as("ir_admin_user", "test_ir_pw")
    try:
        with fa_conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM sis_financial_aid_awards_vw;")
            assert cur.fetchone()[0] > 0

        with ir_conn.cursor() as cur:
            cur.execute("SELECT DISTINCT college_code FROM sis_student_term_record_vw;")
            colleges = {row[0] for row in cur.fetchall() if row[0] is not None}
            assert {"ENG", "ARTS", "BUS"}.issubset(colleges)
    finally:
        fa_conn.close()
        ir_conn.close()


def test_ir_analyst_non_superuser_rbac_and_aid_isolation() -> None:
    conn = connect_as("ir_analyst_user", "test_analyst_pw")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = CURRENT_USER;")
            is_super, is_bypass = cur.fetchone()
            assert is_super is False
            assert is_bypass is False

            cur.execute("SELECT DISTINCT college_code FROM sis_student_term_record_vw;")
            colleges = {row[0] for row in cur.fetchall() if row[0] is not None}
            assert {"ENG", "ARTS", "BUS"}.issubset(colleges)

            cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'ir_analyst' ORDER BY 1;")
            ir_views = {row[0] for row in cur.fetchall()}
            assert "sis_student_term_record_vw" in ir_views
            assert "sis_faculty_appointments" in ir_views
            assert not any(
                t.startswith(("adv_", "gl_finance_", "sis_financial_aid_", "sis_student_charges", "sis_student_payments"))
                for t in ir_views
            )
            cur.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'ir_analyst' AND table_name = 'sis_faculty_appointments';"
            )
            fac_cols = {row[0] for row in cur.fetchall()}
            assert "salary_base_annual" not in fac_cols

        for restricted in ("sis_financial_aid_awards", "sis_student_charges", "adv_gifts_pledges"):
            with conn.cursor() as cur, pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(f"SELECT COUNT(*) FROM {restricted};")
            conn.rollback()

        with conn.cursor() as cur, pytest.raises(psycopg2.errors.InsufficientPrivilege):
            cur.execute("SELECT salary_base_annual FROM sis_faculty_appointments;")
        conn.rollback()
    finally:
        conn.close()


def test_pgbouncer_multi_user_rbac_when_available() -> None:
    pgbouncer_port = int(os.getenv("SIS_PGBOUNCER_PORT", "6432"))
    host = os.getenv("SIS_PGBOUNCER_HOST", os.getenv("SIS_POSTGRES_HOST", "localhost"))
    dbname = os.getenv("SIS_POSTGRES_DB", "sis_oltp")
    try:
        conn = psycopg2.connect(
            host=host,
            port=pgbouncer_port,
            dbname=dbname,
            user="ir_analyst_user",
            password="test_analyst_pw",
            connect_timeout=2,
        )
    except psycopg2.OperationalError as exc:
        require_live = os.getenv("EDUOSS_REQUIRE_LIVE_DB", "").strip().lower() in {"1", "true", "yes"}
        if not require_live and ("could not connect" in str(exc).lower() or "connection refused" in str(exc).lower()):
            pytest.skip(f"PgBouncer not listening on {host}:{pgbouncer_port}")
        raise

    try:
        with conn.cursor() as cur:
            cur.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = CURRENT_USER;")
            assert cur.fetchone() == (False, False)
            cur.execute("SELECT DISTINCT college_code FROM sis_student_term_record_vw;")
            colleges = {row[0] for row in cur.fetchall() if row[0] is not None}
            assert {"ENG", "ARTS", "BUS"}.issubset(colleges)
    finally:
        conn.close()

    dean_conn = psycopg2.connect(
        host=host,
        port=pgbouncer_port,
        dbname=dbname,
        user="dean_eng_user",
        password="test_eng_pw",
        connect_timeout=2,
    )
    try:
        with dean_conn.cursor() as cur:
            cur.execute("SELECT DISTINCT college_code FROM sis_student_term_record_vw;")
            assert {row[0] for row in cur.fetchall() if row[0] is not None} == {"ENG"}
    finally:
        dean_conn.close()


def test_full_scale_program_crosswalk_and_regional_room_capacity() -> None:
    import csv
    import runpy
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    loader = runpy.run_path(str(repo_root / "01-oltp-olap-and-dba/scripts/load_synthetic_sis.py"))
    first_term = loader["TERMS_FULL"][0][0]
    all_progs = {(p[0], p[1]) for p in (*loader["UG_PROGRAMS"], *loader["GR_PROGRAMS"], *loader["PB_PROGRAMS"])}

    seed_path = repo_root / "02-elt-and-orchestration/university_analytics/seeds/seed_program_plan_crosswalk.csv"
    with seed_path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    covered = {
        (r["program_code"], r["plan_code"])
        for r in rows
        if r["campus_code"] == "*" and r["effective_from_term"] <= first_term and not r["effective_to_term"]
    }
    covered_from_start = {
        (r["program_code"], r["plan_code"])
        for r in rows
        if r["campus_code"] == "*" and r["effective_from_term"] <= first_term
    }
    assert all_progs.issubset(covered | covered_from_start), (
        f"Missing full-scale initial term ({first_term}) crosswalk coverage: {all_progs - (covered | covered_from_start)}"
    )

    bldg_campus = {b[0]: b[1] for b in loader["BUILDINGS"]}
    rooms_per_campus: dict[str, int] = {}
    for room in loader["ROOMS"]:
        camp = bldg_campus[room[1]]
        rooms_per_campus[camp] = rooms_per_campus.get(camp, 0) + 1
        assert room[4] > 0, f"Room {room[0]} must have positive seat_capacity"
    for camp in ("CAMP_01", "CAMP_02", "CAMP_03"):
        assert rooms_per_campus.get(camp, 0) >= 4, f"{camp} needs >=4 rooms to stay under 168h/wk at --scale full"
