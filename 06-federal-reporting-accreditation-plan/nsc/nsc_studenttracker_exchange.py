"""NSC StudentTracker 3.0 (H1/D1/T1) & EnrollmentVerify input/output file generator and validator."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
DUCKDB_PATH = Path(os.getenv("DUCKDB_PATH", str(REPO_ROOT / "data" / "university_lakehouse.duckdb")))
EXPORT_DIR = REPO_ROOT / "data" / "exports"

VALID_NSC_STATUSES = {"F", "Q", "H", "L", "W", "A", "D", "G"}


def _validate_nsc_field(value: object, *, name: str, max_len: int, pattern: re.Pattern[str] | None = None) -> str:
    """Validate an NSC StudentTracker tab-delimited field against delimiter injection and length bounds.

    Args:
        value: Raw field value prior to serialization.
        name: Field label included in validation errors.
        max_len: Maximum allowed string length.
        pattern: Optional compiled regex the trimmed field must fully match.

    Returns:
        Validated, whitespace-trimmed field string.

    Raises:
        ValueError: On tab/newline injection, empty/overlong string, or regex mismatch.
    """
    # Strip outer whitespace and block tab/CR/LF delimiter injection.
    s = str(value or "").strip()
    if any(ch in s for ch in ("\t", "\n", "\r")):
        raise ValueError(f"NSC field {name!r} contains forbidden delimiter/newline character.")
    # Enforce 1..max_len length bounds and optional regex format constraint.
    if not s or len(s) > max_len:
        raise ValueError(f"NSC field {name!r} must be 1..{max_len} chars (got len={len(s)}).")
    # Verify value matches caller-supplied regex pattern when present.
    if pattern is not None and not pattern.fullmatch(s):
        raise ValueError(f"NSC field {name!r} failed format validation: {s!r}")
    return s


def _resolve_default_cohort_term(duckdb_path: Path = DUCKDB_PATH, fallback: str = "20203") -> str:
    """Select the default 6-year UG fall cohort term present in Silver cohort entries.

    Args:
        duckdb_path: Path to ``university_lakehouse.duckdb``.
        fallback: Term code returned when no UG fall cohort ``>= 2020`` exists.

    Returns:
        Five-digit fall cohort term code (preferring ``"20203"`` when present).
    """
    # Query Silver UG fall cohort terms in read-only DuckDB mode.
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Look up the newest fall UG cohort term code (`YYYY3`).
        row = con.execute(
            "SELECT MAX(cohort_term_code) FROM main_silver.int_cohort_entry "
            "WHERE career_code = 'UG' AND cohort_term_code LIKE '%3'"
        ).fetchone()
        # Require at least a 2020+ fall cohort before probing for the 6-yr `20203` anchor.
        if row and row[0] and int(str(row[0])[:4]) >= 2020:
            # Prefer a 6-year UG cohort (e.g., 20203) when available; otherwise fall back safely
            has_20203 = con.execute(
                "SELECT 1 FROM main_silver.int_cohort_entry "
                "WHERE cohort_term_code = '20203' AND career_code = 'UG' LIMIT 1"
            ).fetchone()
            # Return `20203` if populated, else the latest UG fall cohort term.
            return "20203" if has_20203 else str(row[0])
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
    r"""Generate an NSC StudentTracker 3.0 outbound request file (H1 header, D1 detail, T1 trailer).

    Args:
        cohort_term_code: Optional fall cohort term override (defaults to env or Silver max).
        opeid: Eight-digit OPEID override (defaults to ``INSTITUTION_OPEID`` env).
        institution_name: Header institution label override.
        limit: Optional maximum student row cap for smoke runs.
        duckdb_path: Source DuckDB lakehouse path.

    Returns:
        Path to the generated tab-delimited ``nsc_st3_request_<term>.txt`` file.
    """
    # Validate and sanitize NSC header parameters and optional row cap.
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    # Enforce 5-digit cohort term code format required by NSC StudentTracker H1 headers.
    resolved_term = _validate_nsc_field(
        cohort_term_code or os.getenv("NSC_COHORT_TERM_CODE") or _resolve_default_cohort_term(duckdb_path),
        name="cohort_term_code",
        # Reject non-5-digit term codes before formatting the fixed-width NSC header.
        max_len=6,
        pattern=re.compile(r"\d{5}"),
    )
    # Zero-pad 6-to-8-digit institutional OPEID to the 8-byte NSC header field width.
    resolved_opeid = _validate_nsc_field(
        opeid or os.getenv("INSTITUTION_OPEID", "00999900"),
        name="opeid",
        # Enforce numeric OPEID bounds prior to 8-character zero padding.
        max_len=8,
        pattern=re.compile(r"\d{6,8}"),
    ).zfill(8)
    # Validate institution display label and parse optional NSC_LIMIT cap.
    resolved_inst = _validate_nsc_field(
        institution_name or os.getenv("INSTITUTION_NAME", "EDU-OSS UNIVERSITY"),
        name="institution_name",
        max_len=60,
    )
    # Allow explicit caller limit or `NSC_LIMIT` env var to cap smoke-test cohort size.
    raw_nsc_limit = os.getenv("NSC_LIMIT")
    row_limit = limit if limit is not None else (int(raw_nsc_limit) if raw_nsc_limit else None)

    # Open read-only DuckDB connection and query Silver UG cohort with FERPA opt-out filter.
    limit_clause = f"LIMIT {int(row_limit)}" if row_limit is not None else ""
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Join Silver cohort entries with raw identity, strictly excluding FERPA opt-outs.
        rows = con.execute(
            f"""
            SELECT DISTINCT
                pi.university_id,
                pi.legal_first_name,
                pi.legal_last_name,
                STRFTIME(pi.birth_date, '%Y%m%d') AS dob_yyyymmdd,
                ? || '0825' AS search_begin_yyyymmdd,
                CAST(pi.person_id AS VARCHAR) AS requester_return_field
            FROM main_silver.int_cohort_entry AS ce
            INNER JOIN raw_sis.sis_person_identity AS pi
                ON ce.person_id = pi.person_id
            WHERE ce.cohort_term_code = ?
              AND pi.has_ferpa_directory_opt_out IS FALSE
            ORDER BY pi.university_id
            {limit_clause}
            """,
            # Bind 4-digit cohort year for search-begin date and full term code filter.
            [resolved_term[:4], resolved_term],
        ).fetchall()
    finally:
        con.close()

    date_re = re.compile(r"\d{8}")
    # Format NSC StudentTracker 3.0 H1 header, D1 detail lines, and T1 record-count trailer.
    out_path = EXPORT_DIR / f"nsc_st3_request_{resolved_term}.txt"
    lines = [f"H1\t{resolved_opeid}\t00\t{resolved_inst}\t{resolved_term[:4]}0901\tSE\tI"]
    # Validate each student detail field and format `D1` fixed-field tab lines.
    for uid, fname, lname, dob, search_begin, req_id in rows:
        v_uid = _validate_nsc_field(uid, name="university_id", max_len=20)
        v_fname = _validate_nsc_field(fname, name="legal_first_name", max_len=40)
        v_lname = _validate_nsc_field(lname, name="legal_last_name", max_len=40)
        # Validate YYYYMMDD dates, return field, and disallow `|` inside composite return key.
        v_dob = _validate_nsc_field(dob, name="dob_yyyymmdd", max_len=8, pattern=date_re)
        v_begin = _validate_nsc_field(search_begin, name="search_begin_yyyymmdd", max_len=8, pattern=date_re)
        v_req = _validate_nsc_field(req_id, name="requester_return_field", max_len=30)
        # Reject literal `|` because StudentTracker splits `university_id|requester_return_field`.
        if "|" in v_uid or "|" in v_req:
            raise ValueError("NSC university_id/requester_return_field must not contain '|'.")
        # Emit StudentTracker 3.0 `D1` detail record.
        lines.append(f"D1\t\t{v_fname}\t\t{v_lname}\t\t{v_dob}\t{v_begin}\t\t{resolved_opeid}\t00\t{v_uid}|{v_req}")
    # Include H1 and T1 lines in the T1 total record count (`len(rows) + 2`).
    lines.append(f"T1\t{len(rows) + 2}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def validate_nsc_return_file(duckdb_path: Path = DUCKDB_PATH) -> Path:
    """Validate inbound NSC StudentTracker return rows in DuckDB and write JSON audit receipt.

    Args:
        duckdb_path: Path to ``university_lakehouse.duckdb``.

    Returns:
        Path to the written ``nsc_st3_return_audit.json`` receipt.
    """
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    # Read staged NSC StudentTracker return outcomes from DuckDB.
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Query staged NSC outcomes table before closing read-only DuckDB connection.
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
        # Materialize all staged outcome rows before closing connection.
        ).fetchall()
    finally:
        con.close()

    # Validate enrollment status codes (`VALID_NSC_STATUSES`) and sector/control domains.
    bad_status = 0
    bad_sector = 0
    found_count = 0
    # Count external degree completions across matched return rows.
    grad_count = 0
    for _, found, _, yr_type, pub_priv, status, is_grad, _ in rows:
        if found:
            found_count += 1
            # Flag unrecognized NSC enrollment status codes or invalid 2/4-yr sector flags.
            if status not in VALID_NSC_STATUSES:
                bad_status += 1
            # Validate institution level (`2`/`4`/`L`) and control (`Public`/`Private`).
            if yr_type not in {"2", "4", "L"} or pub_priv not in {"Public", "Private"}:
                bad_sector += 1
        if is_grad:
            grad_count += 1

    # Emit machine-readable return validation receipt for Dagster/audit tracking.
    receipt = {
        "total_records": len(rows),
        "records_found": found_count,
        "external_graduates": grad_count,
        # Require at least one row and zero invalid status or sector values to pass.
        "invalid_status_count": bad_status,
        "invalid_sector_count": bad_sector,
        "passed": len(rows) > 0 and bad_status == 0 and bad_sector == 0,
    }
    # Write formatted JSON audit receipt and return its path.
    out_json = EXPORT_DIR / "nsc_st3_return_audit.json"
    out_json.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return out_json


if __name__ == "__main__":
    req = generate_nsc_request_file("20203")
    aud = validate_nsc_return_file()
    print(f"NSC StudentTracker 3.0 request -> {req} | return audit -> {aud}")
