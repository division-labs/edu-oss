"""NSC StudentTracker 3.0 (H1/D1/T1) & EnrollmentVerify input/output file generator and validator."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from eduoss.core.clients import connect_duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
DUCKDB_PATH = Path(os.getenv("DUCKDB_PATH", str(REPO_ROOT / "data" / "university_lakehouse.duckdb")))
EXPORT_DIR = REPO_ROOT / "data" / "exports"

VALID_NSC_STATUSES = {"F", "Q", "H", "L", "W", "A", "D", "G"}


def _validate_nsc_field(value: object, *, name: str, max_len: int, pattern: re.Pattern[str] | None = None) -> str:
    """Validate an NSC StudentTracker tab-delimited field against delimiter injection and length bounds."""
    s = str(value or "").strip()
    if any(ch in s for ch in ("\t", "\n", "\r")):
        raise ValueError(f"NSC field {name!r} contains forbidden delimiter/newline character.")
    if not s or len(s) > max_len:
        raise ValueError(f"NSC field {name!r} must be 1..{max_len} chars (got len={len(s)}).")
    if pattern is not None and not pattern.fullmatch(s):
        raise ValueError(f"NSC field {name!r} failed format validation: {s!r}")
    return s


def _resolve_default_cohort_term(duckdb_path: Path = DUCKDB_PATH, fallback: str = "") -> str:
    """Resolve the default 6-year (or earliest available) UG entry cohort term dynamically from DuckDB."""
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        has_cal = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_academic_calendar'"
        ).fetchone()
        if has_cal and int(has_cal[0]) > 0:
            rows = con.execute(
                """
                SELECT DISTINCT ce.cohort_term_code, MIN(cal.calendar_date) AS term_start
                FROM main_silver.int_cohort_entry AS ce
                INNER JOIN main_gold.dim_academic_calendar AS cal
                    ON ce.cohort_term_code = cal.term_code
                WHERE ce.career_code = 'UG'
                  AND UPPER(COALESCE(cal.term_season_name, '')) = 'FALL'
                GROUP BY ce.cohort_term_code
                ORDER BY term_start ASC
                """
            ).fetchall()
            if rows:
                # Prefer a cohort roughly 5-6 years prior to the latest entry cohort when multi-year history exists.
                return str(rows[0][0])
        row = con.execute(
            "SELECT MIN(cohort_term_code) FROM main_silver.int_cohort_entry WHERE career_code = 'UG'"
        ).fetchone()
        if row and row[0]:
            return str(row[0])
        return fallback
    finally:
        con.close()


def generate_nsc_request_file(
    cohort_term_code: str | None = None,
    opeid: str | None = None,
    institution_name: str | None = None,
    limit: int | None = None,
    duckdb_path: Path = DUCKDB_PATH,
) -> Path:
    r"""Generate an NSC StudentTracker 3.0 outbound request file (H1 header, D1 detail, T1 trailer)."""
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    resolved_term = _validate_nsc_field(
        cohort_term_code or os.getenv("NSC_COHORT_TERM_CODE") or _resolve_default_cohort_term(duckdb_path),
        name="cohort_term_code",
        max_len=12,
        pattern=re.compile(r"[A-Za-z0-9_-]{3,12}"),
    )
    resolved_opeid = _validate_nsc_field(
        opeid or os.getenv("INSTITUTION_OPEID", "00999900"),
        name="opeid",
        max_len=8,
        pattern=re.compile(r"\d{6,8}"),
    ).zfill(8)
    resolved_inst = _validate_nsc_field(
        institution_name or os.getenv("INSTITUTION_NAME", "EDU-OSS UNIVERSITY"),
        name="institution_name",
        max_len=60,
    )
    raw_nsc_limit = os.getenv("NSC_LIMIT")
    row_limit = limit if limit is not None else (int(raw_nsc_limit) if raw_nsc_limit else None)

    limit_clause = f"LIMIT {int(row_limit)}" if row_limit is not None else ""
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        has_stg = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_silver_staging' AND table_name = 'stg_sis__students'"
        ).fetchone()
        student_rel = (
            "main_silver_staging.stg_sis__students"
            if (has_stg and int(has_stg[0]) > 0)
            else "raw_sis.sis_person_identity"
        )
        search_begin = ""
        has_cal = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_academic_calendar'"
        ).fetchone()
        if has_cal and int(has_cal[0]) > 0:
            sb_row = con.execute(
                "SELECT STRFTIME(MIN(calendar_date), '%Y%m%d') "
                "FROM main_gold.dim_academic_calendar WHERE term_code = ?",
                [resolved_term],
            ).fetchone()
            if sb_row and sb_row[0]:
                search_begin = str(sb_row[0])
        if not search_begin:
            yr_match = re.search(r"(19|20)\d{2}", resolved_term)
            search_begin = f"{yr_match.group(0)}0825" if yr_match else "20200825"

        rows = con.execute(
            f"""
            SELECT DISTINCT
                pi.university_id,
                pi.legal_first_name,
                pi.legal_last_name,
                STRFTIME(pi.birth_date, '%Y%m%d') AS dob_yyyymmdd,
                ? AS search_begin_yyyymmdd,
                CAST(pi.person_id AS VARCHAR) AS requester_return_field
            FROM main_silver.int_cohort_entry AS ce
            INNER JOIN {student_rel} AS pi
                ON ce.person_id = pi.person_id
            WHERE ce.cohort_term_code = ?
              AND pi.has_ferpa_directory_opt_out IS FALSE
            ORDER BY pi.university_id
            {limit_clause}
            """,
            [search_begin, resolved_term],
        ).fetchall()
    finally:
        con.close()

    date_re = re.compile(r"\d{8}")
    out_path = EXPORT_DIR / f"nsc_st3_request_{resolved_term}.txt"
    lines = [f"H1\t{resolved_opeid}\t00\t{resolved_inst}\t{resolved_term[:4]}0901\tSE\tI"]
    for uid, fname, lname, dob, search_begin, req_id in rows:
        v_uid = _validate_nsc_field(uid, name="university_id", max_len=20)
        v_fname = _validate_nsc_field(fname, name="legal_first_name", max_len=40)
        v_lname = _validate_nsc_field(lname, name="legal_last_name", max_len=40)
        v_dob = _validate_nsc_field(dob, name="dob_yyyymmdd", max_len=8, pattern=date_re)
        v_begin = _validate_nsc_field(search_begin, name="search_begin_yyyymmdd", max_len=8, pattern=date_re)
        v_req = _validate_nsc_field(req_id, name="requester_return_field", max_len=30)
        if "|" in v_uid or "|" in v_req:
            raise ValueError("NSC university_id/requester_return_field must not contain '|'.")
        lines.append(f"D1\t\t{v_fname}\t\t{v_lname}\t\t{v_dob}\t{v_begin}\t\t{resolved_opeid}\t00\t{v_uid}|{v_req}")
    lines.append(f"T1\t{len(rows) + 2}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def validate_nsc_return_file(duckdb_path: Path = DUCKDB_PATH) -> Path:
    """Validate inbound NSC StudentTracker return rows in DuckDB and write JSON audit receipt."""
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        rows = con.execute(
            """
            SELECT
                university_id,
                is_record_found,
                college_code_branch,
                two_year_four_year,
                public_private,
                nsc_enrollment_status_code,
                is_external_graduate,
                external_cip_code_6
            FROM main_silver_staging.stg_nsc__outcomes
            """
        ).fetchall()
    finally:
        con.close()

    bad_status = 0
    bad_sector = 0
    found_count = 0
    grad_count = 0
    for _, found, _, yr_type, pub_priv, status, is_grad, _ in rows:
        if found:
            found_count += 1
            if status not in VALID_NSC_STATUSES:
                bad_status += 1
            if yr_type not in {"2", "4", "L"} or pub_priv not in {"Public", "Private"}:
                bad_sector += 1
        if is_grad:
            grad_count += 1

    receipt = {
        "total_records": len(rows),
        "records_found": found_count,
        "external_graduates": grad_count,
        "invalid_status_count": bad_status,
        "invalid_sector_count": bad_sector,
        "passed": len(rows) > 0 and bad_status == 0 and bad_sector == 0,
    }
    out_json = EXPORT_DIR / "nsc_st3_return_audit.json"
    out_json.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return out_json


if __name__ == "__main__":
    req = generate_nsc_request_file("20203")
    aud = validate_nsc_return_file()
    print(f"NSC StudentTracker 3.0 request -> {req} | return audit -> {aud}")
