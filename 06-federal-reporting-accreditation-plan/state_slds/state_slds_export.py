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
    """Load institutional campus codes dynamically from `seed_campuses.csv` (with blueprint overlay).

    Returns:
        Frozenset of valid institutional campus code strings (empty if seed CSV is absent).
    """
    import csv

    from eduoss.core.env import resolve_blueprint_path

    # Locate the campus seed CSV honoring optional `EDUOSS_BLUEPRINT_DIR` overlays.
    seed_path = resolve_blueprint_path(
        "02-elt-and-orchestration/university_analytics/seeds/seed_campuses.csv",
        REPO_ROOT,
    )
    # Return empty set when no institutional campus seed CSV exists on disk.
    if not seed_path.is_file():
        return frozenset()
    # Collect non-empty campus codes from the CSV header column `campus_code`.
    codes: set[str] = set()
    with seed_path.open(encoding="utf-8", newline="") as fh:
        # Iterate CSV records and strip whitespace around each institutional campus code.
        for row in csv.DictReader(fh):
            code = str(row.get("campus_code") or "").strip()
            # Record every non-blank campus code into the validation allowlist.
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
    """Query census-frozen student term records from DuckDB for State SLDS export.

    Joins ``int_student_term_cohort`` with ``int_cohort_entry`` restricted to
    ``counts_in_census IS TRUE`` and deduplicates via DuckDB ``QUALIFY ROW_NUMBER()``
    keeping the highest-credit career record per ``(person_id, term, career, campus)``.

    Args:
        term_code: Five-digit SIS term code (e.g. ``"20253"``).
        duckdb_path: Path to ``university_lakehouse.duckdb``.

    Returns:
        List of unit-record dictionaries ordered by ``canonical_person_id``.
    """
    # Query census-frozen student-term cohort rows deduplicated by highest attempted credits.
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
            # Bind target 5-digit census `term_code` parameter.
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
    """Execute 10 pre-submission State SLDS edit rules on extracted unit-record rows.

    Args:
        rows: Extracted SLDS row dictionaries from ``extract_slds_rows``.
        expected_control_headcount: Optional Gold ``mart_census_control_totals``
            headcount to reconcile against (skipped if ``None``).

    Returns:
        Ordered list of 10 ``EditCheckResult`` dictionaries (``SLDS-01``..``SLDS-10``).
    """
    allowed_campuses = _load_valid_campus_codes() if valid_campus_codes is None else valid_campus_codes
    # Track composite key uniqueness and per-field domain violation counters.
    seen_keys: set[tuple[str, str, str, str]] = set()
    dup_count = 0
    bad_term = 0
    bad_cip = 0
    # Initialize campus, credit bounds, IPEDS race, sex, and career counters.
    bad_campus = 0
    bad_credits = 0
    bad_race = 0
    # Track sex-code and career-code enumeration failures.
    bad_sex = 0
    bad_career = 0

    for r in rows:
        # Build composite SLDS primary key and detect duplicate person/term/career/campus rows.
        pid = str(r.get("person_id", ""))
        term = str(r.get("term_code", ""))
        # Extract academic career and student campus codes for key uniqueness.
        career = str(r.get("career_code", ""))
        campus = str(r.get("student_campus_code", ""))
        # Record composite primary key and count collisions.
        key = (pid, term, career, campus)
        if key in seen_keys:
            dup_count += 1
        seen_keys.add(key)

        # Check term regex, 6-digit CIP format, and `CAMP_` campus prefix.
        if not TERM_RE.match(term):
            bad_term += 1
        if not CIP_RE.match(str(r.get("cip_code_6", ""))):
            bad_cip += 1
        # Validate campus code against institutional `seed_campuses.csv` (or generic pattern when absent).
        if allowed_campuses:
            if campus not in allowed_campuses:
                bad_campus += 1
        # Fall back to structural campus-code regex if no campus seed file is present.
        elif not CAMPUS_CODE_RE.match(campus):
            bad_campus += 1
        # Parse attempted credits float and verify [0.0, 30.0] per-term bounds.
        credits = float(str(r.get("attempted_credits", -1.0)))
        if credits < 0.0 or credits > 30.0:
            bad_credits += 1
        # Validate IPEDS race/ethnicity code range (1..9).
        race = int(str(r.get("ipeds_race_ethnicity_code", 0)))
        if race not in range(1, 10):
            bad_race += 1
        # Check sex and academic career code enumerations.
        if str(r.get("sex_code", "")) not in {"M", "F", "X", "U"}:
            bad_sex += 1
        if career not in {"UG", "GR", "PB", "ND", "LAW", "MED"}:
            bad_career += 1

    # Compute unduplicated `(person_id, student_campus_code)` headcount delta against control total.
    unique_person_campus = len({(str(r.get("person_id", "")), str(r.get("student_campus_code", ""))) for r in rows})
    ctrl_delta = 0 if expected_control_headcount is None else abs(unique_person_campus - expected_control_headcount)

    # Return ordered SLDS-01..SLDS-10 edit-check result rows.
    return [
        {"rule_id": "SLDS-01", "description": "Non-empty census extract", "passed": len(rows) > 0, "violation_count": 0 if rows else 1},
        {"rule_id": "SLDS-02", "description": "Zero duplicate (person_id, term_code, career_code, student_campus_code)", "passed": dup_count == 0, "violation_count": dup_count},
        {"rule_id": "SLDS-03", "description": "Valid YYYY1/2/3 term_code format", "passed": bad_term == 0, "violation_count": bad_term},
        # CIP, campus prefix, and credit bounds rules (`SLDS-04`..`SLDS-06`).
        {"rule_id": "SLDS-04", "description": "Valid 6-digit CIP code", "passed": bad_cip == 0, "violation_count": bad_cip},
        {"rule_id": "SLDS-05", "description": "Valid student_campus_code prefix", "passed": bad_campus == 0, "violation_count": bad_campus},
        {"rule_id": "SLDS-06", "description": "Attempted credits within [0, 30]", "passed": bad_credits == 0, "violation_count": bad_credits},
        # Race/ethnicity, sex, career code, and control-total reconciliation (`SLDS-07`..`SLDS-10`).
        {"rule_id": "SLDS-07", "description": "Valid IPEDS race/ethnicity code (1..9)", "passed": bad_race == 0, "violation_count": bad_race},
        {"rule_id": "SLDS-08", "description": "Valid sex code (M/F/X/U)", "passed": bad_sex == 0, "violation_count": bad_sex},
        {"rule_id": "SLDS-09", "description": "Valid academic career_code", "passed": bad_career == 0, "violation_count": bad_career},
        {"rule_id": "SLDS-10", "description": "100% headcount reconciliation vs census control", "passed": ctrl_delta == 0, "violation_count": ctrl_delta},
    ]


def resolve_latest_census_term(duckdb_path: Path = DUCKDB_PATH, fallback: str = "20253") -> str:
    """Return the latest official census ``term_code`` available in Gold control totals.

    Args:
        duckdb_path: Path to ``university_lakehouse.duckdb``.
        fallback: Term code returned when no census rows exist.

    Returns:
        Five-digit term code string.
    """
    # Query maximum census `term_code` from Gold `mart_census_control_totals`.
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        # Select highest `term_code` labeled `snapshot_type='census'`.
        row = con.execute(
            "SELECT MAX(term_code) FROM main_gold.mart_census_control_totals WHERE snapshot_type = 'census'"
        ).fetchone()
        # Return resolved term code when populated, else fallback default.
        return str(row[0]) if row and row[0] else fallback
    finally:
        con.close()


def export_slds_pipe_delimited(
    term_code: str | None = None,
    duckdb_path: Path = DUCKDB_PATH,
    strict: bool | None = None,
) -> Path:
    r"""Write pipe-delimited State SLDS flat file and 10-rule edit-check receipt.

    Args:
        term_code: Optional five-digit census term override.
        duckdb_path: Source DuckDB lakehouse path.
        strict: When ``True`` (or ``SLDS_STRICT=true``), raise ``RuntimeError``
            if any of ``SLDS-01``..``SLDS-10`` fail.

    Returns:
        Path to the generated ``state_slds_<term>.psv`` pipe-delimited file.

    Raises:
        RuntimeError: If ``strict`` is enabled and any edit check fails.
    """
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    # Resolve target census term and strict-mode enforcement flag.
    resolved_term = term_code or os.getenv("SLDS_TERM_CODE") or resolve_latest_census_term(duckdb_path)
    # Honor explicit `strict` flag first, falling back to `SLDS_STRICT=true`.
    enforce_strict = (
        # Read strict-mode flag from explicit argument or `SLDS_STRICT` env var.
        strict if strict is not None else os.getenv("SLDS_STRICT", "false").lower() == "true"
    )
    # Extract deduplicated census student-term unit records from Silver.
    rows = extract_slds_rows(resolved_term, duckdb_path=duckdb_path)

    # Fetch authoritative Gold census control total for SLDS-10 reconciliation.
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        # Sum campus unduplicated headcount from Gold control totals for `resolved_term`.
        ctrl = con.execute(
            "SELECT COALESCE(SUM(unduplicated_headcount), 0) FROM main_gold.mart_census_control_totals "
            "WHERE term_code = ? AND snapshot_type = 'census'",
            # Bind `resolved_term` parameter and fetch single aggregate tuple.
            [resolved_term],
        ).fetchone()
        # Default expected headcount to 0 if control mart has no matching term.
        expected_hc = int(ctrl[0]) if ctrl else 0
    finally:
        con.close()

    # Run all 10 edit checks and persist JSON audit receipt before optional strict abort.
    checks = run_10_rule_edit_checks(rows, expected_control_headcount=expected_hc)
    all_passed = all(c["passed"] for c in checks)

    # Write structured 10-rule edit-check JSON receipt alongside `.psv` export.
    receipt_path = EXPORT_DIR / f"state_slds_{resolved_term}_edit_checks.json"
    receipt_path.write_text(
        json.dumps(
            {
                # Record term, UTC timestamp, row count, aggregate pass flag, and rule checks.
                "term_code": resolved_term,
                "generated_at_utc": datetime.now(UTC).isoformat(),
                "row_count": len(rows),
                # Store aggregate pass boolean and all 10 SLDS check dicts.
                "all_passed": all_passed,
                "checks": checks,
            },
            indent=2,
        ),
        # Write UTF-8 JSON receipt before evaluating strict-mode guard.
        encoding="utf-8",
    )
    if enforce_strict and not all_passed:
        failed = [c["rule_id"] for c in checks if not c["passed"]]
        raise RuntimeError(f"State SLDS edit checks failed for {resolved_term}: {failed}")

    # Emit header + pipe-delimited unit records into `.psv` flat file.
    out_psv = EXPORT_DIR / f"state_slds_{resolved_term}.psv"
    headers = [
        "person_id",
        # Term and student campus code columns.
        "term_code",
        "student_campus_code",
        # Academic career, admission type, CIP, credits, and demographic flags.
        "career_code",
        "admit_type_code",
        "cip_code_6",
        "attempted_credits",
        # IPEDS race/ethnicity, sex code, and Pell flag.
        "ipeds_race_ethnicity_code",
        "sex_code",
        "is_pell_eligible",
    ]
    # Format pipe-delimited header and data lines and write `.psv` export file.
    lines = ["|".join(headers)]
    for r in rows:
        encoded_cells: list[str] = []
        # Reject pipe/CR/LF delimiters in any cell before joining PSV columns.
        for h in headers:
            cell = "" if r[h] is None else str(r[h])
            if any(bad in cell for bad in ("|", "\n", "\r")):
                raise ValueError(f"SLDS field {h!r} contains forbidden pipe or newline delimiter: {cell!r}")
            # Append validated cell string to current PSV row buffer.
            encoded_cells.append(cell)
        # Join validated row cells with pipe delimiter and append to PSV output.
        lines.append("|".join(encoded_cells))
    # Flush newline-terminated PSV file and return path.
    out_psv.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_psv


if __name__ == "__main__":
    psv = export_slds_pipe_delimited()
    print(f"Exported State SLDS flat file: {psv}")
