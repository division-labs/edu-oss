r"""State SLDS pipe-delimited unit-record exporter and 10-rule pre-submission edit checks."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

from eduoss.core.clients import connect_duckdb

REPO_ROOT = Path(__file__).resolve().parents[2]
DUCKDB_PATH = Path(os.getenv("DUCKDB_PATH", str(REPO_ROOT / "data" / "university_lakehouse.duckdb")))
EXPORT_DIR = REPO_ROOT / "data" / "exports"

CIP_RE = re.compile(r"^\d{6}$")
TERM_RE = re.compile(r"^(?:19|20)\d{2}[A-Za-z0-9_-]{1,6}$")
CAMPUS_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{2,24}$")


def _load_valid_campus_codes() -> frozenset[str]:
    """Load institutional campus codes dynamically from `seed_campuses.csv` (with blueprint overlay)."""
    import csv

    from eduoss.core.env import resolve_blueprint_path

    seed_path = resolve_blueprint_path(
        "02-elt-and-orchestration/university_analytics/seeds/seed_campuses.csv",
        REPO_ROOT,
    )
    if not seed_path.is_file():
        return frozenset()
    codes: set[str] = set()
    with seed_path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            code = str(row.get("campus_code") or "").strip()
            if code:
                codes.add(code)
    return frozenset(codes)


class EditCheckResult(TypedDict):
    """Structured result of a single State SLDS pre-submission edit rule."""

    rule_id: str
    description: str
    passed: bool
    violation_count: int


def extract_slds_rows(term_code: str, duckdb_path: Path = DUCKDB_PATH) -> list[dict[str, object]]:
    """Query census-frozen student term records from DuckDB Gold/Silver for SLDS export."""
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        rel = con.execute(
            """
            SELECT
                t.canonical_person_id AS person_id,
                t.term_code,
                t.student_campus_code,
                t.career_code,
                t.cohort_admit_type_code AS admit_type_code,
                REPLACE(COALESCE(c.entry_cip_code_6, '000000'), '.', '') AS cip_code_6,
                CAST(ROUND(COALESCE(t.attempted_credits, 0.0), 2) AS DOUBLE) AS attempted_credits,
                COALESCE(c.ipeds_race_ethnicity_code, 9) AS ipeds_race_ethnicity_code,
                COALESCE(c.sex_code, 'U') AS sex_code,
                COALESCE(t.is_pell_eligible, FALSE) AS is_pell_eligible
            FROM main_silver.int_student_term_cohort AS t
            LEFT JOIN main_silver.int_cohort_entry AS c
                ON t.career_id = c.career_id
            WHERE t.term_code = ?
              AND t.counts_in_census IS TRUE
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY t.canonical_person_id, t.term_code, t.career_code, t.student_campus_code
                ORDER BY t.attempted_credits DESC
            ) = 1
            ORDER BY t.canonical_person_id, t.career_code
            """,
            [term_code],
        )
        cols = [d[0] for d in rel.description]
        return [dict(zip(cols, row, strict=True)) for row in rel.fetchall()]
    finally:
        con.close()


def run_10_rule_edit_checks(
    rows: list[dict[str, object]],
    expected_control_headcount: int | None = None,
    valid_campus_codes: frozenset[str] | None = None,
) -> list[EditCheckResult]:
    """Execute 10 pre-submission State SLDS edit checks on extracted unit-record rows."""
    allowed_campuses = _load_valid_campus_codes() if valid_campus_codes is None else valid_campus_codes
    seen_keys: set[tuple[str, str, str, str]] = set()
    dup_count = 0
    bad_term = 0
    bad_cip = 0
    bad_campus = 0
    bad_credits = 0
    bad_race = 0
    bad_sex = 0
    bad_career = 0

    for r in rows:
        pid = str(r.get("person_id", ""))
        term = str(r.get("term_code", ""))
        career = str(r.get("career_code", ""))
        campus = str(r.get("student_campus_code", ""))
        key = (pid, term, career, campus)
        if key in seen_keys:
            dup_count += 1
        seen_keys.add(key)

        if not TERM_RE.match(term):
            bad_term += 1
        if not CIP_RE.match(str(r.get("cip_code_6", ""))):
            bad_cip += 1
        if allowed_campuses:
            if campus not in allowed_campuses:
                bad_campus += 1
        elif not CAMPUS_CODE_RE.match(campus):
            bad_campus += 1
        credits = float(str(r.get("attempted_credits", -1.0)))
        if credits < 0.0 or credits > 30.0:
            bad_credits += 1
        race = int(str(r.get("ipeds_race_ethnicity_code", 0)))
        if race not in range(1, 10):
            bad_race += 1
        if str(r.get("sex_code", "")) not in {"M", "F", "X", "U"}:
            bad_sex += 1
        if career not in {"UG", "GR", "PB", "ND", "LAW", "MED"}:
            bad_career += 1

    unique_person_campus = len({(str(r.get("person_id", "")), str(r.get("student_campus_code", ""))) for r in rows})
    ctrl_delta = 0 if expected_control_headcount is None else abs(unique_person_campus - expected_control_headcount)

    return [
        {"rule_id": "SLDS-01", "description": "Non-empty census extract", "passed": len(rows) > 0, "violation_count": 0 if rows else 1},
        {"rule_id": "SLDS-02", "description": "Zero duplicate (person_id, term_code, career_code, student_campus_code)", "passed": dup_count == 0, "violation_count": dup_count},
        {"rule_id": "SLDS-03", "description": "Valid YYYY1/2/3 term_code format", "passed": bad_term == 0, "violation_count": bad_term},
        {"rule_id": "SLDS-04", "description": "Valid 6-digit CIP code", "passed": bad_cip == 0, "violation_count": bad_cip},
        {"rule_id": "SLDS-05", "description": "Valid student_campus_code prefix", "passed": bad_campus == 0, "violation_count": bad_campus},
        {"rule_id": "SLDS-06", "description": "Attempted credits within [0, 30]", "passed": bad_credits == 0, "violation_count": bad_credits},
        {"rule_id": "SLDS-07", "description": "Valid IPEDS race/ethnicity code (1..9)", "passed": bad_race == 0, "violation_count": bad_race},
        {"rule_id": "SLDS-08", "description": "Valid sex code (M/F/X/U)", "passed": bad_sex == 0, "violation_count": bad_sex},
        {"rule_id": "SLDS-09", "description": "Valid academic career_code", "passed": bad_career == 0, "violation_count": bad_career},
        {"rule_id": "SLDS-10", "description": "100% headcount reconciliation vs census control", "passed": ctrl_delta == 0, "violation_count": ctrl_delta},
    ]


def resolve_latest_census_term(duckdb_path: Path = DUCKDB_PATH, fallback: str = "20253") -> str:
    """Return the latest official census term_code available in Gold control totals."""
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        row = con.execute(
            "SELECT MAX(term_code) FROM main_gold.mart_census_control_totals WHERE snapshot_type = 'census'"
        ).fetchone()
        return str(row[0]) if row and row[0] else fallback
    finally:
        con.close()


def export_slds_pipe_delimited(
    term_code: str | None = None,
    duckdb_path: Path = DUCKDB_PATH,
    strict: bool | None = None,
) -> Path:
    r"""Write pipe-delimited State SLDS flat file and 10-rule edit-check receipt."""
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    resolved_term = term_code or os.getenv("SLDS_TERM_CODE") or resolve_latest_census_term(duckdb_path)
    enforce_strict = (
        strict if strict is not None else os.getenv("SLDS_STRICT", "false").lower() == "true"
    )
    rows = extract_slds_rows(resolved_term, duckdb_path=duckdb_path)

    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        ctrl = con.execute(
            "SELECT COALESCE(SUM(unduplicated_headcount), 0) FROM main_gold.mart_census_control_totals "
            "WHERE term_code = ? AND snapshot_type = 'census'",
            [resolved_term],
        ).fetchone()
        expected_hc = int(ctrl[0]) if ctrl else 0
    finally:
        con.close()

    checks = run_10_rule_edit_checks(rows, expected_control_headcount=expected_hc)
    all_passed = all(c["passed"] for c in checks)

    receipt_path = EXPORT_DIR / f"state_slds_{resolved_term}_edit_checks.json"
    receipt_path.write_text(
        json.dumps(
            {
                "term_code": resolved_term,
                "generated_at_utc": datetime.now(UTC).isoformat(),
                "row_count": len(rows),
                "all_passed": all_passed,
                "checks": checks,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if enforce_strict and not all_passed:
        failed = [c["rule_id"] for c in checks if not c["passed"]]
        raise RuntimeError(f"State SLDS edit checks failed for {resolved_term}: {failed}")

    out_psv = EXPORT_DIR / f"state_slds_{resolved_term}.psv"
    headers = [
        "person_id",
        "term_code",
        "student_campus_code",
        "career_code",
        "admit_type_code",
        "cip_code_6",
        "attempted_credits",
        "ipeds_race_ethnicity_code",
        "sex_code",
        "is_pell_eligible",
    ]
    lines = ["|".join(headers)]
    for r in rows:
        encoded_cells: list[str] = []
        for h in headers:
            cell = "" if r[h] is None else str(r[h])
            if any(bad in cell for bad in ("|", "\n", "\r")):
                raise ValueError(f"SLDS field {h!r} contains forbidden pipe or newline delimiter: {cell!r}")
            encoded_cells.append(cell)
        lines.append("|".join(encoded_cells))
    out_psv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_psv


if __name__ == "__main__":
    psv = export_slds_pipe_delimited()
    print(f"Exported State SLDS flat file: {psv}")
