"""Pytest verification of PostgreSQL RBAC & Row-Level Security (RLS) isolation."""

from __future__ import annotations

import os

import psycopg2
import pytest
from dotenv import load_dotenv

load_dotenv()


def connect_as(user: str, password: str) -> psycopg2.extensions.connection:
    return psycopg2.connect(
        host=os.getenv("SIS_POSTGRES_HOST", "localhost"),
        port=int(os.getenv("SIS_POSTGRES_PORT", "5432")),
        dbname=os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
        user=user,
        password=password,
    )


def test_dean_engineering_sees_only_eng_students() -> None:
    conn = connect_as("dean_eng_user", "test_eng_pw")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT college_code FROM sis_student_term_record_vw;")
            colleges = {row[0] for row in cur.fetchall() if row[0] is not None}
            assert colleges == {"ENG"}, f"Expected only ENG, saw {colleges}"
    finally:
        conn.close()


def test_dean_arts_sees_only_arts_sections() -> None:
    conn = connect_as("dean_arts_user", "test_arts_pw")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT college_code FROM sis_student_registrations_vw;")
            colleges = {row[0] for row in cur.fetchall()}
            assert colleges == {"ARTS"}, f"Expected only ARTS, saw {colleges}"
    finally:
        conn.close()


def test_deans_blocked_from_financial_aid() -> None:
    for user, pw in [("dean_eng_user", "test_eng_pw"), ("dean_arts_user", "test_arts_pw")]:
        conn = connect_as(user, pw)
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


def test_deans_see_only_own_college_faculty_and_holds() -> None:
    eng_conn = connect_as("dean_eng_user", "test_eng_pw")
    arts_conn = connect_as("dean_arts_user", "test_arts_pw")
    try:
        with eng_conn.cursor() as cur:
            cur.execute("SELECT DISTINCT primary_college_code FROM sis_faculty_appointments;")
            assert {row[0] for row in cur.fetchall()} == {"ENG"}
        with arts_conn.cursor() as cur:
            cur.execute("SELECT DISTINCT primary_college_code FROM sis_faculty_appointments;")
            assert {row[0] for row in cur.fetchall()} == {"ARTS"}
    finally:
        eng_conn.close()
        arts_conn.close()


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
