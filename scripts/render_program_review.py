#!/usr/bin/env python3
"""Modular, reproducible per-department Academic Program Review HTML/PDF packet generator.

Queries certified Gold marts read-only from DuckDB, optionally enriches with MLflow
Fairlearn/SHAP audit metadata, enforces defense-in-depth FERPA small-cell suppression,
renders print-ready HTML using canonical ``scripts/brand_tokens.py`` tokens, compiles PDF
via ``scripts/render_pdf.py`` (Edge/Chrome/Chromium, zero LaTeX), and writes a SHA-256
provenance manifest suitable for HLC/SACSCOC accreditation archives.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

from brand_tokens import BRAND_PALETTE, FONT_DISPLAY, FONT_MONO, FONT_SANS
from render_pdf import find_chromium_executable, render_html_to_pdf


@dataclass(frozen=True)
class SectionSpec:
    """Declarative section definition for modular Academic Program Review packets."""

    key: str
    title: str
    source_table: str
    accreditation_ref: str


SECTION_REGISTRY: tuple[SectionSpec, ...] = (
    SectionSpec(
        key="portfolio",
        title="Academic Program Portfolio, Demand & Federal FVT/GE Readiness",
        source_table="main_gold.mart_program_portfolio_viability",
        accreditation_ref="HLC 4.A / 34 CFR Part 668",
    ),
    SectionSpec(
        key="modality",
        title="Instructional Modality & Location Parity (Online / Hybrid vs. In-Person)",
        source_table="main_gold.mart_modality_parity",
        accreditation_ref="HLC 3.A / SACSCOC 10.6",
    ),
    SectionSpec(
        key="bottlenecks",
        title="Curricular Prerequisite Network & High-Impact Bottleneck Courses",
        source_table="main_gold.mart_curricular_bottleneck_network",
        accreditation_ref="Heileman et al. (2018) Curricular Analytics",
    ),
    SectionSpec(
        key="scnc",
        title="Some College, No Credential (SCNC) Near-Completer Re-Enrollment Opportunity",
        source_table="main_gold.mart_scnc_near_completers",
        accreditation_ref="HLC 4.C Persistence & Completion",
    ),
    SectionSpec(
        key="faculty_credentials",
        title="Faculty Instructional Qualification Roster (Degree, 18+ Grad Credits & Exceptions)",
        source_table="main_gold.mart_faculty_credentials_roster",
        accreditation_ref="HLC 3.C / SACSCOC 6.2a",
    ),
    SectionSpec(
        key="slo_assessment",
        title="Direct Student Learning Outcomes (SLO) Attainment & Loop-Closing Actions",
        source_table="main_gold.mart_slo_assessment_actions",
        accreditation_ref="HLC 4.B / SACSCOC 8.2a-c",
    ),
    SectionSpec(
        key="licensure_thresholds",
        title="Institution-Set Achievement Floors & External Licensure Exam Pass Rates",
        source_table="main_gold.mart_licensure_outcomes",
        accreditation_ref="HLC 4.C / SACSCOC 8.1",
    ),
    SectionSpec(
        key="ml_fairness",
        title="Gateway Course Risk Modeling, SHAP Drivers & Fairlearn Equity Audit",
        source_table="main_gold.mart_ml_gateway_dfw_risk",
        accreditation_ref="NIST AI RMF / Fairlearn Parity Audit",
    ),
)

DEFAULT_SECTION_KEYS: tuple[str, ...] = tuple(spec.key for spec in SECTION_REGISTRY)
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")


@dataclass(frozen=True)
class DepartmentTarget:
    """Normalized department and owning college target discovered from Gold marts."""

    college_code: str
    dept_code: str


@dataclass
class DepartmentReviewData:
    """Structured read-only dataset extracted for one department's review packet."""

    target: DepartmentTarget
    academic_year: int | None
    generated_at_utc: str
    sections: tuple[str, ...]
    available_tables: set[str] = field(default_factory=set)
    portfolio_rows: list[dict[str, object]] = field(default_factory=list)
    modality_rows: list[dict[str, object]] = field(default_factory=list)
    bottleneck_rows: list[dict[str, object]] = field(default_factory=list)
    scnc_rows: list[dict[str, object]] = field(default_factory=list)
    faculty_cred_rows: list[dict[str, object]] = field(default_factory=list)
    slo_rows: list[dict[str, object]] = field(default_factory=list)
    licensure_rows: list[dict[str, object]] = field(default_factory=list)
    ml_rows: list[dict[str, object]] = field(default_factory=list)
    mlflow_summary: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class RenderedPacketRecord:
    """Manifest entry for one generated HTML/PDF program review packet."""

    college_code: str
    dept_code: str
    academic_year: int | None
    html_file: str
    html_sha256: str
    html_bytes: int
    pdf_file: str | None
    pdf_sha256: str | None
    pdf_bytes: int | None
    sections_included: list[str]


def _sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of a file using streaming 64 KiB chunks.

    Args:
        path: Target file path to hash.

    Returns:
        Lowercase hexadecimal SHA-256 digest string.
    """
    # Stream file in 64 KiB chunks to avoid loading large PDFs into memory at once.
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    # Return lowercase hex SHA-256 digest string.
    return digest.hexdigest()


def _safe_slug(raw: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("_", raw.strip()).strip("_").lower()
    return cleaned or "unknown"


def _list_gold_tables(con: duckdb.DuckDBPyConnection) -> set[str]:
    """Return qualified `main_gold.<table>` names currently materialized in DuckDB.

    Args:
        con: Active read-only DuckDB connection.

    Returns:
        Set of schema-qualified `main_gold` table identifiers.
    """
    # Query DuckDB information_schema for materialized Gold layer marts.
    rows = con.execute(
        """
        SELECT table_schema || '.' || table_name
        FROM information_schema.tables
        WHERE table_schema = 'main_gold'
        """
    ).fetchall()
    # Normalize returned names into a set of `main_gold.<table>` strings.
    return {str(r[0]) for r in rows}


def _fetch_dicts(
    con: duckdb.DuckDBPyConnection,
    query: str,
    params: Sequence[object] = (),
) -> list[dict[str, object]]:
    """Execute a parameterized DuckDB query and return rows as column-keyed dicts.

    Args:
        con: Active read-only DuckDB connection.
        query: Parameterized SQL query string.
        params: Positional bind parameter sequence.

    Returns:
        List of row dictionaries keyed by column name.
    """
    # Execute query with positional parameters and map column headers to row tuples.
    cur = con.execute(query, list(params))
    desc = cur.description or ()
    cols = [str(d[0]) for d in desc]
    return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]


def format_ferpa_count(value: object, *, threshold: int = 10) -> str:
    """Format an integer count with defense-in-depth FERPA n < threshold suppression.

    Args:
        value: Raw count value to format.
        threshold: Minimum unsuppressed cohort/cell size (default `10`).

    Returns:
        Comma-formatted count string, suppressed label, or HTML-escaped text.
    """
    # Treat NULL values as suppressed and pass booleans through verbatim.
    if value is None:
        return f"< {threshold} (Suppressed)"
    if isinstance(value, bool):
        return str(value)
    # Suppress positive non-zero counts strictly below the FERPA threshold.
    if isinstance(value, (int, float)):
        num = int(round(value))
        if 0 < num < threshold:
            return f"< {threshold} (Suppressed)"
        # Format unsuppressed integer headcounts with thousands separators.
        return f"{num:,}"
    # Escape non-numeric fallback strings safely for HTML insertion.
    return html.escape(str(value))


def _fmt_num(value: object, *, digits: int = 2, prefix: str = "", suffix: str = "") -> str:
    """Format numeric KPI/table values with optional currency/percentage affixes.

    Args:
        value: Raw cell value to format.
        digits: Decimal precision passed to format specifier.
        prefix: Optional string prefix (for example `$`).
        suffix: Optional string suffix (for example `%` or ` pp`).

    Returns:
        Formatted numeric string, `N/A` for None, or HTML-escaped fallback string.
    """
    # Render NULL values as N/A and coerce numeric strings to float where possible.
    if value is None:
        return "N/A"
    if isinstance(value, (int, float)):
        num = float(value)
    else:
        # Parse stringified numbers or fall back to HTML-escaped raw text.
        try:
            num = float(str(value))
        except ValueError:
            return html.escape(str(value))
    # Clamp sub-precision negative zero residuals to `+0.0` before formatting.
    if abs(num) < 0.5 * (10.0 ** (-digits)):
        num = 0.0
    return f"{prefix}{num:,.{digits}f}{suffix}"


def discover_departments(
    db_path: Path,
    *,
    college_code: str | None = None,
    dept_codes: Sequence[str] | None = None,
) -> list[DepartmentTarget]:
    """Discover distinct (college_code, dept_code) pairs across available Gold marts.

    Args:
        db_path: Path to the read-only DuckDB lakehouse database.
        college_code: Optional owning college filter.
        dept_codes: Optional sequence of department codes to include.

    Returns:
        Sorted list of `DepartmentTarget(college_code, dept_code)` entries.
    """
    requested_depts = {d.strip().upper() for d in (dept_codes or ()) if d.strip()}
    requested_college = college_code.strip().upper() if college_code and college_code.strip() else None

    # Open read-only DuckDB connection to inspect materialized department marts.
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        # Enumerate available Gold marts and probe each department-scoped source table.
        tables = _list_gold_tables(con)
        # Initialize `{dept_code: college_code}` map and probe ordered Gold candidate tables.
        discovered: dict[str, str] = {}
        candidate_queries = (
            (
                "main_gold.mart_program_portfolio_viability",
                "SELECT DISTINCT college_code, dept_code FROM main_gold.mart_program_portfolio_viability WHERE dept_code IS NOT NULL",
            ),
            # Include curricular bottleneck network for departments missing portfolio rows.
            (
                "main_gold.mart_curricular_bottleneck_network",
                "SELECT DISTINCT college_code, dept_code FROM main_gold.mart_curricular_bottleneck_network WHERE dept_code IS NOT NULL",
            ),
            # Include SCNC near-completers and faculty credentials Gold marts.
            (
                "main_gold.mart_scnc_near_completers",
                "SELECT DISTINCT college_code, dept_code FROM main_gold.mart_scnc_near_completers WHERE dept_code IS NOT NULL",
            ),
            (
                "main_gold.mart_faculty_credentials_roster",
                "SELECT DISTINCT college_code, dept_code FROM main_gold.mart_faculty_credentials_roster WHERE dept_code IS NOT NULL",
            ),
            # Include SLO assessment actions and external licensure outcomes marts.
            (
                "main_gold.mart_slo_assessment_actions",
                "SELECT DISTINCT college_code, dept_code FROM main_gold.mart_slo_assessment_actions WHERE dept_code IS NOT NULL",
            ),
            (
                "main_gold.mart_licensure_outcomes",
                "SELECT DISTINCT college_code, dept_code FROM main_gold.mart_licensure_outcomes WHERE dept_code IS NOT NULL",
            ),
            # Include ML gateway DFW risk predictions as final department discovery source.
            (
                "main_gold.mart_ml_gateway_dfw_risk",
                "SELECT DISTINCT college_code, dept_code FROM main_gold.mart_ml_gateway_dfw_risk WHERE dept_code IS NOT NULL",
            ),
        )
        # Query each materialized candidate mart and prefer non-UNKN college attributions.
        for tbl, sql in candidate_queries:
            if tbl not in tables:
                continue
            # Merge normalized `(college_code, dept_code)` pairs into `discovered`.
            for col_code, d_code in con.execute(sql).fetchall():
                dept = str(d_code or "").strip().upper()
                col = str(col_code or "UNKN").strip().upper()
                # Skip rows lacking a meaningful department identifier.
                if not dept or dept == "UNKN":
                    continue
                # Preserve the first resolved non-UNKN college mapping per department.
                if dept not in discovered or discovered[dept] == "UNKN":
                    discovered[dept] = col
    finally:
        con.close()

    # Filter discovered targets by requested college/department filters and sort deterministically.
    results = [
        DepartmentTarget(college_code=col, dept_code=dept)
        for dept, col in sorted(discovered.items(), key=lambda kv: (kv[1], kv[0]))
        if (requested_college is None or col == requested_college)
        # Apply optional explicit department allowlist.
        and (not requested_depts or dept in requested_depts)
    ]
    return results


def load_department_review_data(
    db_path: Path,
    target: DepartmentTarget,
    *,
    academic_year: int | None = None,
    sections: Sequence[str] = DEFAULT_SECTION_KEYS,
    mlflow_summary: Mapping[str, object] | None = None,
) -> DepartmentReviewData:
    """Extract read-only Gold mart slices for one academic department.

    Args:
        db_path: Path to the read-only DuckDB lakehouse database.
        target: Target `(college_code, dept_code)` department identifier.
        academic_year: Optional academic year override (defaults to latest in portfolio mart).
        sections: Ordered sequence of section keys to extract.
        mlflow_summary: Optional MLflow audit metadata attached to the ML fairness section.

    Returns:
        Populated `DepartmentReviewData` bundle ready for HTML/PDF rendering.
    """
    valid_keys = {spec.key for spec in SECTION_REGISTRY}
    selected = tuple(k for k in sections if k in valid_keys)
    now_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Open read-only DuckDB handle for extracting per-section Gold mart slices.
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        # Resolve latest reporting academic year from portfolio viability when omitted.
        tables = _list_gold_tables(con)
        # Keep caller-supplied academic year if specified, else query portfolio max year.
        resolved_year = academic_year
        if resolved_year is None and "main_gold.mart_program_portfolio_viability" in tables:
            row = con.execute(
                "SELECT MAX(academic_year) FROM main_gold.mart_program_portfolio_viability WHERE UPPER(dept_code) = ?",
                # Bind uppercase department code for max academic year lookup.
                [target.dept_code.upper()],
            ).fetchone()
            # Store integer academic year when the department has portfolio rows.
            if row and row[0] is not None:
                resolved_year = int(row[0])

        # Initialize review data container with available tables and MLflow provenance.
        data = DepartmentReviewData(
            target=target,
            academic_year=resolved_year,
            generated_at_utc=now_utc,
            # Record validated section tuple, Gold table set, and MLflow summary dict.
            sections=selected,
            available_tables=tables,
            mlflow_summary=dict(mlflow_summary or {}),
        )

        # Extract Section 1: Program portfolio viability, wage benchmarks, and FVT/GE status.
        if "portfolio" in selected and "main_gold.mart_program_portfolio_viability" in tables:
            if resolved_year is not None:
                # Filter portfolio viability to the resolved reporting academic year.
                data.portfolio_rows = _fetch_dicts(
                    con,
                    """
                    SELECT academic_year, program_code, plan_code, cip_code_6,
                           headcount_n_suppressed, yoy_headcount_growth_pct, sch_total,
                           completions_n, dept_avg_dfw_rate_pct, dept_sch_per_faculty_fte,
                           bls_real_2025_median_wage, bls_growth_10yr_pct, fvt_ge_status
                    FROM main_gold.mart_program_portfolio_viability
                    WHERE UPPER(dept_code) = ? AND academic_year = ?
                    ORDER BY headcount_n DESC NULLS LAST, program_code, plan_code
                    """,
                    # Bind uppercase department code and resolved academic year.
                    [target.dept_code.upper(), resolved_year],
                )
            else:
                # Fall back to the top 25 most recent rows when academic year is unknown.
                data.portfolio_rows = _fetch_dicts(
                    con,
                    """
                    SELECT academic_year, program_code, plan_code, cip_code_6,
                           headcount_n_suppressed, yoy_headcount_growth_pct, sch_total,
                           completions_n, dept_avg_dfw_rate_pct, dept_sch_per_faculty_fte,
                           bls_real_2025_median_wage, bls_growth_10yr_pct, fvt_ge_status
                    FROM main_gold.mart_program_portfolio_viability
                    WHERE UPPER(dept_code) = ?
                    ORDER BY academic_year DESC, headcount_n DESC NULLS LAST
                    LIMIT 25
                    """,
                    # Bind uppercase department code parameter.
                    [target.dept_code.upper()],
                )

        # Extract Section 2: College-level modality parity (pass/DFW/GPA gaps vs in-person).
        if "modality" in selected and "main_gold.mart_modality_parity" in tables:
            # Query top 20 latest college-scoped modality parity rows.
            data.modality_rows = _fetch_dicts(
                con,
                """
                SELECT term_code, class_campus_code, delivery_mode, course_level_code,
                       enrollment_n_suppressed, pass_rate_pct, dfw_rate_pct,
                       dfw_gap_vs_in_person_pp, avg_grade_points, gpa_gap_vs_in_person
                FROM main_gold.mart_modality_parity
                WHERE UPPER(college_code) = ?
                ORDER BY term_code DESC, delivery_mode, course_level_code
                LIMIT 20
                """,
                # Filter modality parity rows by owning college code.
                [target.college_code.upper()],
            )

        # Extract Section 3: Curricular bottleneck prerequisite network impact metrics.
        if "bottlenecks" in selected and "main_gold.mart_curricular_bottleneck_network" in tables:
            # Query top 15 bottleneck courses ranked by blocked student DFW impact.
            data.bottleneck_rows = _fetch_dicts(
                con,
                """
                SELECT course_code, course_title, is_gateway_course,
                       blocking_factor, delay_factor, structural_complexity,
                       total_enrollment_n, overall_dfw_rate_pct, student_dfw_blocked_impact
                FROM main_gold.mart_curricular_bottleneck_network
                WHERE UPPER(dept_code) = ?
                ORDER BY student_dfw_blocked_impact DESC NULLS LAST, structural_complexity DESC
                LIMIT 15
                """,
                # Filter prerequisite bottleneck rows by department code.
                [target.dept_code.upper()],
            )

        # Extract Section 4: Stopped-out near-completers (SCNC) and bursar micro-grant costs.
        if "scnc" in selected and "main_gold.mart_scnc_near_completers" in tables:
            # Query top 25 near-completer cohorts prioritized by contact eligibility.
            data.scnc_rows = _fetch_dicts(
                con,
                """
                SELECT last_enrolled_term_code, program_code, bursar_blocker_band,
                       is_contact_eligible, near_completer_n_suppressed, suppression_status,
                       avg_earned_credits, avg_cum_gpa, small_balance_microgrant_cost_usd
                FROM main_gold.mart_scnc_near_completers
                WHERE UPPER(dept_code) = ?
                ORDER BY is_contact_eligible DESC, near_completer_n_suppressed DESC NULLS LAST, program_code
                LIMIT 25
                """,
                # Filter near-completer cohorts by department code.
                [target.dept_code.upper()],
            )

        # Extract Section 5: Faculty credentials and HLC 3.C compliance aggregation.
        if "faculty_credentials" in selected and "main_gold.mart_faculty_credentials_roster" in tables:
            # Aggregate section-level credential compliance by term, level, and degree.
            data.faculty_cred_rows = _fetch_dicts(
                con,
                """
                SELECT term_code, course_level_code, highest_degree, qualification_status,
                       COUNT(*) AS sections_n,
                       SUM(CASE WHEN meets_accreditor_standard THEN 1 ELSE 0 END) AS compliant_sections_n,
                       SUM(CASE WHEN tested_experience_approved THEN 1 ELSE 0 END) AS tested_exp_n
                FROM main_gold.mart_faculty_credentials_roster
                WHERE UPPER(dept_code) = ?
                GROUP BY 1, 2, 3, 4
                ORDER BY term_code DESC, sections_n DESC
                LIMIT 25
                """,
                # Filter faculty credential sections by department code.
                [target.dept_code.upper()],
            )

        # Extract Section 6: Student Learning Outcomes (SLO) attainment and loop-closing actions.
        if "slo_assessment" in selected and "main_gold.mart_slo_assessment_actions" in tables:
            # Query latest 25 SLO attainment and loop-closing action rows.
            data.slo_rows = _fetch_dicts(
                con,
                """
                SELECT academic_year, assessment_domain, program_code, outcome_code, outcome_title,
                       assessed_students_n_suppressed, attainment_pct, target_attainment_pct,
                       gap_vs_target_pp, action_status, loop_closing_action
                FROM main_gold.mart_slo_assessment_actions
                WHERE UPPER(dept_code) = ?
                ORDER BY academic_year DESC, assessment_domain, outcome_code
                LIMIT 25
                """,
                # Filter SLO assessment outcomes by department code.
                [target.dept_code.upper()],
            )

        # Extract Section 7: External licensure pass rates vs institutional floors and goals.
        if "licensure_thresholds" in selected and "main_gold.mart_licensure_outcomes" in tables:
            # Query latest 20 external licensure benchmark rows for the department.
            data.licensure_rows = _fetch_dicts(
                con,
                """
                SELECT academic_year, exam_code, exam_name, program_code,
                       first_time_takers_n_suppressed, first_time_pass_rate_pct,
                       national_benchmark_pct, institution_floor_pct, aspirational_goal_pct,
                       threshold_status
                FROM main_gold.mart_licensure_outcomes
                WHERE UPPER(dept_code) = ?
                ORDER BY academic_year DESC, exam_code
                LIMIT 20
                """,
                # Filter external licensure exam records by department code.
                [target.dept_code.upper()],
            )

        # Extract Section 8: ML gateway DFW risk scores and Fairlearn parity metrics.
        if "ml_fairness" in selected and "main_gold.mart_ml_gateway_dfw_risk" in tables:
            # Query top 15 gateway courses ordered by predicted high-DFW risk probability.
            data.ml_rows = _fetch_dicts(
                con,
                """
                SELECT term_code, subject_code, course_number, course_title,
                       enrollment_n, dfw_rate_pct, predicted_high_dfw_prob,
                       risk_tier, model_version, demographic_parity_diff, top_shap_drivers
                FROM main_gold.mart_ml_gateway_dfw_risk
                WHERE UPPER(dept_code) = ?
                ORDER BY predicted_high_dfw_prob DESC NULLS LAST, enrollment_n DESC
                LIMIT 15
                """,
                # Filter gateway DFW risk scores by department code.
                [target.dept_code.upper()],
            )
    finally:
        # Always close read-only DuckDB handle after collecting section slices.
        con.close()

    return data


def _status_text(raw: object) -> str:
    label = str(raw or "N/A").strip()
    return f'<span class="status-text">{html.escape(label)}</span>'


def _sum_int(rows: Sequence[Mapping[str, object]], key: str) -> int:
    """Sum numeric non-boolean values for a given key across row mappings.

    Args:
        rows: Sequence of row dictionaries.
        key: Column key to accumulate.

    Returns:
        Integer sum across all numeric entries for `key`.
    """
    # Accumulate integer-coerced values while skipping booleans and non-numeric cells.
    total = 0
    for row in rows:
        val = row.get(key)
        # Skip booleans (subclass of int) and non-numeric cells.
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            total += int(val)
    # Return accumulated integer total.
    return total


def _render_kpi_strip(data: DepartmentReviewData, *, ferpa_threshold: int) -> str:
    """Render the four-card executive KPI strip at the top of the review packet.

    Args:
        data: Extracted `DepartmentReviewData` payload.
        ferpa_threshold: Minimum unsuppressed cell count for FERPA headcount display.

    Returns:
        HTML fragment string for the `.kpi-strip` header grid.
    """
    # Compute portfolio headcount and HLC 3.C credential compliance summary KPIs.
    program_count = len(data.portfolio_rows)
    total_hc = _sum_int(data.portfolio_rows, "headcount_n_suppressed")
    total_sections = _sum_int(data.faculty_cred_rows, "sections_n")
    compliant_sections = _sum_int(data.faculty_cred_rows, "compliant_sections_n")
    # Format compliance percentage and count closed-loop SLO assessment actions.
    cred_pct = f"{(100.0 * compliant_sections / total_sections):.1f}%" if total_sections > 0 else "N/A"
    # Count implemented or verified SLO loop-closing actions.
    slo_total = len(data.slo_rows)
    slo_closed = sum(
        1 for r in data.slo_rows if str(r.get("action_status", "")).upper() in {"IMPLEMENTED", "VERIFIED_IMPROVED"}
    )
    slo_label = f"{slo_closed} / {slo_total}" if slo_total > 0 else "N/A"
    # Assemble four top-level KPI label/value tuples with FERPA suppression applied.
    cards = (
        ("Active Programs", f"{program_count:,}" if program_count > 0 else "N/A"),
        ("Reported Headcount", format_ferpa_count(total_hc, threshold=ferpa_threshold) if total_hc > 0 else "N/A"),
        # Display HLC credential compliance and closed-loop SLO summary cards.
        ("HLC 3.C Credential Compliance", cred_pct),
        ("SLO Loops Closed", slo_label),
    )
    # Render KPI cards into an escaped HTML grid container.
    return (
        '<div class="kpi-strip">'
        + "".join(
            # Escape each card label and formatted value to prevent HTML injection.
            f'<div class="kpi-card"><div class="kpi-label">{html.escape(lbl)}</div>'
            f'<div class="kpi-value">{html.escape(val)}</div></div>'
            for lbl, val in cards
        )
        + "</div>"
    )


def _render_table(headers: Sequence[str], rows: Sequence[Sequence[str]], empty_note: str) -> str:
    """Render an HTML `<table>` from pre-escaped cell fragments or an empty-state note.

    Args:
        headers: Column header labels (HTML-escaped automatically).
        rows: Sequence of pre-escaped HTML cell sequences per row.
        empty_note: Fallback note rendered when `rows` is empty.

    Returns:
        Rendered HTML table or empty-state paragraph string.
    """
    # Return styled empty-state paragraph when no rows exist for the section.
    if not rows:
        return f'<p class="empty-note">{html.escape(empty_note)}</p>'
    # Escape column headers and assemble `<thead>` / `<tbody>` HTML markup.
    head_html = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body_html = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    # Wrap header and row cells inside a complete HTML table element.
    return f"<table><thead><tr>{head_html}</tr></thead><tbody>{body_html}</tbody></table>"


def render_program_review_html(
    data: DepartmentReviewData,
    *,
    institution_name: str | None = None,
    ferpa_threshold: int = 10,
) -> str:
    """Render a self-contained, print-ready Academic Program Review HTML document.

    Args:
        data: Extracted `DepartmentReviewData` payload for one department.
        institution_name: Optional institution display name overriding env defaults.
        ferpa_threshold: Small-cell suppression threshold applied to counts.

    Returns:
        Complete self-contained HTML5 string with print CSS and KPI/section tables.
    """
    # Resolve institution header label, reporting year, and section metadata lookup.
    inst = institution_name or os.getenv("EDUOSS_INSTITUTION_NAME", "EduOSS University")
    year_label = str(data.academic_year) if data.academic_year is not None else "Latest Available"
    spec_by_key = {spec.key: spec for spec in SECTION_REGISTRY}

    # Render each selected section block or emit a missing-table diagnostic notice.
    blocks: list[str] = []
    for key in data.sections:
        spec = spec_by_key[key]
        # Build section container header with title and accreditation citation badge.
        header_html = (
            f'<section class="review-section">'
            # Include section heading and accreditation standard badge.
            f'<div class="section-header">'
            f"<h2>{html.escape(spec.title)}</h2>"
            f'<span class="badge">{html.escape(spec.accreditation_ref)}</span>'
            f"</div>"
        )
        # Skip table formatting cleanly when the backing Gold mart is not yet materialized.
        if spec.source_table not in data.available_tables:
            blocks.append(
                header_html
                + f'<p class="empty-note">Source table <code>{html.escape(spec.source_table)}</code> '
                # Inform reviewers that this optional Gold mart was omitted from the snapshot.
                "is not materialized in this snapshot.</p></section>"
            )
            # Advance to next selected section after emitting placeholder note.
            continue

        # Render Section 1: Program portfolio viability table.
        if key == "portfolio":
            tbl_rows = [
                [
                    html.escape(f"{r.get('program_code', '')} / {r.get('plan_code', '')}"),
                    html.escape(str(r.get("cip_code_6", ""))),
                    # Apply FERPA small-cell suppression to headcount and completion counts.
                    format_ferpa_count(r.get("headcount_n_suppressed"), threshold=ferpa_threshold),
                    _fmt_num(r.get("yoy_headcount_growth_pct"), digits=1, suffix="%"),
                    _fmt_num(r.get("sch_total"), digits=0),
                    format_ferpa_count(r.get("completions_n"), threshold=ferpa_threshold),
                    # Format DFW rate, SCH/FTE productivity, BLS wage, and FVT/GE status.
                    _fmt_num(r.get("dept_avg_dfw_rate_pct"), digits=1, suffix="%"),
                    _fmt_num(r.get("dept_sch_per_faculty_fte"), digits=1),
                    _fmt_num(r.get("bls_real_2025_median_wage"), digits=0, prefix="$"),
                    _status_text(r.get("fvt_ge_status", "N/A")),
                ]
                # Iterate over extracted department program portfolio rows.
                for r in data.portfolio_rows
            ]
            # Render portfolio viability HTML table with empty-state fallback.
            body = _render_table(
                [
                    "Program / Plan",
                    "CIP",
                    # Include headcount, growth, SCH, completions, and productivity headers.
                    "Headcount",
                    "YoY Growth",
                    "SCH",
                    "Completions",
                    # Include DFW, SCH/FTE, BLS wage, and FVT/GE compliance headers.
                    "Dept DFW",
                    "SCH / FTE",
                    "BLS Wage",
                    "FVT/GE",
                ],
                # Pass formatted rows and empty-state note to HTML table builder.
                tbl_rows,
                f"No active program portfolio rows for department {data.target.dept_code}.",
            )
        # Render Section 2: College modality parity comparison table.
        elif key == "modality":
            tbl_rows = [
                [
                    html.escape(str(r.get("term_code", ""))),
                    html.escape(str(r.get("class_campus_code", ""))),
                    # Format delivery modality, level, and FERPA-suppressed enrollment count.
                    html.escape(str(r.get("delivery_mode", ""))),
                    html.escape(str(r.get("course_level_code", ""))),
                    format_ferpa_count(r.get("enrollment_n_suppressed"), threshold=ferpa_threshold),
                    _fmt_num(r.get("pass_rate_pct"), digits=1, suffix="%"),
                    # Format DFW rate, percentage-point gap, and average GPA parity delta.
                    _fmt_num(r.get("dfw_rate_pct"), digits=1, suffix="%"),
                    _fmt_num(r.get("dfw_gap_vs_in_person_pp"), digits=1, suffix=" pp"),
                    _fmt_num(r.get("avg_grade_points"), digits=2),
                    _fmt_num(r.get("gpa_gap_vs_in_person"), digits=2),
                ]
                # Iterate over extracted college modality parity rows.
                for r in data.modality_rows
            ]
            # Render college modality parity HTML table.
            body = _render_table(
                [
                    "Term",
                    "Campus",
                    # Include modality, course level, and suppressed enrollment headers.
                    "Modality",
                    "Level",
                    "Enrollments",
                    "Pass %",
                    # Include DFW/GPA rates and in-person parity gap headers.
                    "DFW %",
                    "DFW Gap",
                    "Avg GPA",
                    "GPA Gap",
                ],
                # Pass formatted rows and college-level empty-state note.
                tbl_rows,
                f"No college modality parity rows found for college {data.target.college_code}.",
            )
        # Render Section 3: Curricular bottleneck prerequisite graph table.
        elif key == "bottlenecks":
            tbl_rows = [
                [
                    f"<code>{html.escape(str(r.get('course_code', '')))}</code>",
                    html.escape(str(r.get("course_title", ""))),
                    # Render gateway flag and prerequisite graph centrality metrics.
                    "Yes" if r.get("is_gateway_course") else "No",
                    _fmt_num(r.get("blocking_factor"), digits=0),
                    _fmt_num(r.get("delay_factor"), digits=0),
                    _fmt_num(r.get("structural_complexity"), digits=0),
                    # Format suppressed seats, DFW rate, and blocked student impact score.
                    format_ferpa_count(r.get("total_enrollment_n"), threshold=ferpa_threshold),
                    _fmt_num(r.get("overall_dfw_rate_pct"), digits=1, suffix="%"),
                    _fmt_num(r.get("student_dfw_blocked_impact"), digits=0),
                ]
                # Iterate over extracted curricular bottleneck rows.
                for r in data.bottleneck_rows
            ]
            # Render curricular bottleneck network HTML table.
            body = _render_table(
                [
                    "Course",
                    "Title",
                    # Include gateway flag and structural graph centrality headers.
                    "Gateway",
                    "Blocking",
                    "Delay",
                    "Complexity",
                    # Include seats, DFW percentage, and blocked student impact headers.
                    "Seats",
                    "DFW %",
                    "Blocked Impact",
                ],
                # Pass formatted bottleneck rows and empty-state fallback note.
                tbl_rows,
                f"No prerequisite network rows found for department {data.target.dept_code}.",
            )
        # Render Section 4: Stopped-out near-completers (SCNC) table.
        elif key == "scnc":
            tbl_rows = [
                [
                    html.escape(str(r.get("last_enrolled_term_code", ""))),
                    html.escape(str(r.get("program_code", ""))),
                    # Format bursar blocker tier, contact eligibility, and suppressed counts.
                    html.escape(str(r.get("bursar_blocker_band", ""))),
                    "Eligible" if r.get("is_contact_eligible") else "Gated",
                    format_ferpa_count(r.get("near_completer_n_suppressed"), threshold=ferpa_threshold),
                    _fmt_num(r.get("avg_earned_credits"), digits=1),
                    # Format cumulative GPA and estimated small-balance micro-grant cost.
                    _fmt_num(r.get("avg_cum_gpa"), digits=2),
                    _fmt_num(r.get("small_balance_microgrant_cost_usd"), digits=0, prefix="$"),
                ]
                # Iterate over extracted near-completer cohort rows.
                for r in data.scnc_rows
            ]
            # Render SCNC near-completer HTML table.
            body = _render_table(
                [
                    "Last Term",
                    "Program",
                    # Include bursar hold band, contact gate, and suppressed count headers.
                    "Bursar Blocker",
                    "Contact Gate",
                    "Students",
                    "Avg Credits",
                    # Include GPA and micro-grant remediation cost headers.
                    "Avg GPA",
                    "Micro-Grant Cost",
                ],
                tbl_rows,
                f"No SCNC near-completer rows found for department {data.target.dept_code}.",
            )
        # Render Section 5: Faculty credentials & HLC 3.C compliance table.
        elif key == "faculty_credentials":
            tbl_rows = [
                [
                    html.escape(str(r.get("term_code", ""))),
                    html.escape(str(r.get("course_level_code", ""))),
                    # Format highest degree, qualification status, and section counts.
                    html.escape(str(r.get("highest_degree", ""))),
                    html.escape(str(r.get("qualification_status", ""))),
                    _fmt_num(r.get("sections_n"), digits=0),
                    _fmt_num(r.get("compliant_sections_n"), digits=0),
                    # Format tested-experience approval counts.
                    _fmt_num(r.get("tested_exp_n"), digits=0),
                ]
                # Iterate over aggregated faculty credential rows.
                for r in data.faculty_cred_rows
            ]
            # Render faculty credential compliance HTML table.
            body = _render_table(
                [
                    "Term",
                    "Level",
                    # Include degree, qualification status, and section count headers.
                    "Highest Degree",
                    "Qualification Status",
                    "Sections",
                    # Include compliant section count and tested-experience column headers.
                    "Compliant",
                    "Tested Exp.",
                ],
                # Pass aggregated faculty credential rows and empty-state message.
                tbl_rows,
                f"No section faculty credential records found for department {data.target.dept_code}.",
            )
        # Render Section 6: Student Learning Outcomes (SLO) loop-closing table.
        elif key == "slo_assessment":
            tbl_rows = [
                [
                    html.escape(str(r.get("academic_year", ""))),
                    html.escape(str(r.get("assessment_domain", ""))),
                    # Format outcome identifier, title, and suppressed assessed headcount.
                    f"<code>{html.escape(str(r.get('outcome_code', '')))}</code>",
                    html.escape(str(r.get("outcome_title", ""))),
                    format_ferpa_count(r.get("assessed_students_n_suppressed"), threshold=ferpa_threshold),
                    _fmt_num(r.get("attainment_pct"), digits=1, suffix="%"),
                    # Format target percentage, action status badge, and remediation note.
                    _fmt_num(r.get("target_attainment_pct"), digits=1, suffix="%"),
                    _status_text(r.get("action_status", "")),
                    html.escape(str(r.get("loop_closing_action", ""))),
                ]
                # Iterate over extracted SLO assessment outcome rows.
                for r in data.slo_rows
            ]
            # Render SLO assessment loop-closing HTML table.
            body = _render_table(
                [
                    "AY",
                    "Domain",
                    # Include outcome code, title, and assessed count headers.
                    "Outcome",
                    "Title",
                    "Assessed",
                    "Attained",
                    # Include target benchmark, status, and loop-closing action headers.
                    "Target",
                    "Status",
                    "Loop-Closing Action",
                ],
                # Pass formatted SLO rows and empty-state note.
                tbl_rows,
                f"No SLO assessment records found for department {data.target.dept_code}.",
            )
        # Render Section 7: External licensure thresholds comparison table.
        elif key == "licensure_thresholds":
            tbl_rows = [
                [
                    html.escape(str(r.get("academic_year", ""))),
                    f"<code>{html.escape(str(r.get('exam_code', '')))}</code>",
                    # Format exam title, suppressed takers, and first-time pass rate.
                    html.escape(str(r.get("exam_name", ""))),
                    format_ferpa_count(r.get("first_time_takers_n_suppressed"), threshold=ferpa_threshold),
                    _fmt_num(r.get("first_time_pass_rate_pct"), digits=1, suffix="%"),
                    _fmt_num(r.get("national_benchmark_pct"), digits=1, suffix="%"),
                    # Format institutional floor, aspirational goal, and status text.
                    _fmt_num(r.get("institution_floor_pct"), digits=1, suffix="%"),
                    _fmt_num(r.get("aspirational_goal_pct"), digits=1, suffix="%"),
                    _status_text(r.get("threshold_status", "")),
                ]
                # Iterate over external licensure outcome rows.
                for r in data.licensure_rows
            ]
            # Render licensure outcome HTML table.
            body = _render_table(
                [
                    "AY",
                    "Exam",
                    # Include exam title, takers, pass rate, and national benchmark headers.
                    "Title",
                    "Takers",
                    "Pass %",
                    "National %",
                    # Include institutional floor, goal, and threshold status headers.
                    "Inst. Floor",
                    "Goal",
                    "Status",
                ],
                # Pass formatted licensure rows and empty-state message.
                tbl_rows,
                f"No external licensure exam records apply to department {data.target.dept_code}.",
            )
        else:
            # Render Section 8: MLflow / Fairlearn provenance callout and gateway DFW risk table.
            mlflow_note = ""
            if data.mlflow_summary:
                run_id = html.escape(str(data.mlflow_summary.get("run_id", "N/A")))
                model_name = html.escape(str(data.mlflow_summary.get("model_name", "gateway_dfw_classifier")))
                # Format demographic parity difference metric for the MLflow audit banner.
                dp_diff = _fmt_num(data.mlflow_summary.get("demographic_parity_diff"), digits=4)
                # Build audit callout banner from explicit MLflow summary JSON.
                mlflow_note = (
                    f'<div class="callout"><strong>MLflow Audit Card:</strong> '
                    # Display registered model name, run ID, and parity difference.
                    f"Model <code>{model_name}</code> | Run <code>{run_id}</code> | "
                    f"Fairlearn Demographic Parity Diff: <code>{dp_diff}</code></div>"
                )
            elif data.ml_rows:
                # Fall back to model provenance columns embedded in Gold mart rows.
                mv = html.escape(str(data.ml_rows[0].get("model_version", "sql_baseline_v0")))
                dp = _fmt_num(data.ml_rows[0].get("demographic_parity_diff"), digits=4)
                # Render provenance callout from Gold table scorer metadata.
                mlflow_note = (
                    f'<div class="callout"><strong>Model Provenance:</strong> '
                    f"Active scorer <code>{mv}</code> | Demographic Parity Diff: <code>{dp}</code></div>"
                )
            # Build ML gateway risk table rows with truncated SHAP driver snippets.
            tbl_rows = [
                [
                    html.escape(str(r.get("term_code", ""))),
                    f"<code>{html.escape(str(r.get('subject_code', '')))} {html.escape(str(r.get('course_number', '')))}</code>",
                    # Escape course title and apply FERPA suppression to seat counts.
                    html.escape(str(r.get("course_title", ""))),
                    format_ferpa_count(r.get("enrollment_n"), threshold=ferpa_threshold),
                    _fmt_num(r.get("dfw_rate_pct"), digits=1, suffix="%"),
                    _fmt_num(r.get("predicted_high_dfw_prob"), digits=3),
                    # Format risk tier badge and truncated top SHAP attribution drivers.
                    _status_text(r.get("risk_tier", "")),
                    f"<code>{html.escape(str(r.get('top_shap_drivers', ''))[:64])}</code>",
                ]
                # Iterate over gateway DFW risk prediction rows.
                for r in data.ml_rows
            ]
            # Render ML provenance callout above the gateway DFW risk table.
            body = mlflow_note + _render_table(
                [
                    "Term",
                    "Course",
                    # Include title, suppressed seats, observed DFW, and predicted risk headers.
                    "Title",
                    "Seats",
                    "Observed DFW",
                    "Pred. Risk",
                    # Include risk tier and top SHAP drivers headers.
                    "Tier",
                    "Top SHAP Drivers",
                ],
                tbl_rows,
                f"No gateway risk predictions found for department {data.target.dept_code}.",
            )

        # Append completed section HTML wrapper to packet body list.
        blocks.append(header_html + body + "</section>")

    # Join section blocks into the full print-ready HTML5 document template.
    sections_html = "\n".join(blocks)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Academic Program Review Packet - {html.escape(data.target.dept_code)}</title>
  <style>
    @page {{ size: letter landscape; margin: 0.55in; }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 24px;
      background: {BRAND_PALETTE['surface']};
      color: {BRAND_PALETTE['text']};
      font-family: {FONT_SANS};
      font-size: 11px;
      line-height: 1.45;
    }}
    header.packet-header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-end;
      border-bottom: 2px solid {BRAND_PALETTE['ink']};
      padding-bottom: 10px;
      margin-bottom: 18px;
    }}
    header.packet-header h1 {{
      margin: 0 0 4px 0;
      font-family: {FONT_DISPLAY};
      font-size: 20px;
      color: {BRAND_PALETTE['ink']};
    }}
    header.packet-header .subtitle {{
      color: {BRAND_PALETTE['muted']};
      font-size: 11px;
    }}
    .meta-grid {{
      text-align: right;
      font-size: 10px;
      color: {BRAND_PALETTE['muted']};
    }}
    .review-section {{
      margin-bottom: 16px;
    }}
    .section-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 6px;
      break-after: avoid;
      page-break-after: avoid;
    }}
    .kpi-strip {{
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 12px;
      padding: 8px 0 10px 0;
      margin-bottom: 14px;
      border-bottom: 1px solid {BRAND_PALETTE['border_strong']};
      break-inside: avoid;
      page-break-inside: avoid;
    }}
    .kpi-card {{
      padding: 0 8px 0 0;
      border-right: 1px solid {BRAND_PALETTE['border']};
    }}
    .kpi-card:last-child {{
      border-right: none;
    }}
    .kpi-label {{
      font-size: 8.5px;
      text-transform: uppercase;
      letter-spacing: 0.03em;
      color: {BRAND_PALETTE['muted']};
      margin-bottom: 2px;
    }}
    .kpi-value {{
      font-family: {FONT_DISPLAY};
      font-size: 14px;
      font-weight: 600;
      color: {BRAND_PALETTE['ink']};
      font-variant-numeric: tabular-nums;
    }}
    .badge {{
      color: {BRAND_PALETTE['muted']};
      font-size: 9px;
      font-weight: 500;
    }}
    .status-text {{
      font-family: {FONT_MONO};
      font-size: 9px;
      color: {BRAND_PALETTE['ink']};
      white-space: nowrap;
    }}
    thead {{ display: table-header-group; }}
    tr {{ break-inside: avoid; page-break-inside: avoid; }}
    td {{ font-variant-numeric: tabular-nums; }}
    .section-header h2 {{
      margin: 0;
      font-family: {FONT_DISPLAY};
      font-size: 13px;
      color: {BRAND_PALETTE['ink']};
    }}
    .callout {{
      padding: 6px 10px;
      margin-bottom: 8px;
      border-left: 2px solid {BRAND_PALETTE['ink']};
      background: {BRAND_PALETTE['surface_subtle']};
      font-size: 10px;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 10px;
    }}
    th, td {{
      padding: 5px 6px;
      border-bottom: 1px solid {BRAND_PALETTE['border']};
      text-align: left;
      vertical-align: top;
    }}
    th {{
      background: {BRAND_PALETTE['surface_subtle']};
      color: {BRAND_PALETTE['ink']};
      font-weight: 600;
      border-bottom: 1px solid {BRAND_PALETTE['border_strong']};
    }}
    code {{
      font-family: {FONT_MONO};
      font-size: 9.5px;
    }}
    .empty-note {{
      color: {BRAND_PALETTE['muted']};
      font-style: italic;
      margin: 4px 0;
    }}
    footer.packet-footer {{
      margin-top: 20px;
      padding-top: 8px;
      border-top: 1px solid {BRAND_PALETTE['border_strong']};
      display: flex;
      justify-content: space-between;
      font-size: 9.5px;
      color: {BRAND_PALETTE['muted']};
    }}
  </style>
</head>
<body>
  <header class="packet-header">
    <div>
      <h1>{html.escape(inst)} &middot; Academic Program Review Packet</h1>
      <div class="subtitle">
        Department: <strong>{html.escape(data.target.dept_code)}</strong>
        &nbsp;|&nbsp; College: <strong>{html.escape(data.target.college_code)}</strong>
        &nbsp;|&nbsp; Academic Year: <strong>{html.escape(year_label)}</strong>
      </div>
    </div>
    <div class="meta-grid">
      <div>Generated UTC: {html.escape(data.generated_at_utc)}</div>
      <div>Privacy Policy: FERPA Small-Cell Suppression (n &lt; {ferpa_threshold})</div>
    </div>
  </header>
  {_render_kpi_strip(data, ferpa_threshold=ferpa_threshold)}
  {sections_html}
  <footer class="packet-footer">
    <div>Certified Read-Only Lakehouse Snapshot &middot; Open-Source EduOSS</div>
    <div>Department {html.escape(data.target.dept_code)} ({html.escape(data.target.college_code)})</div>
  </footer>
</body>
</html>
"""


def generate_program_review_packets(
    db_path: Path,
    output_dir: Path,
    *,
    college_code: str | None = None,
    dept_codes: Sequence[str] | None = None,
    academic_year: int | None = None,
    sections: Sequence[str] = DEFAULT_SECTION_KEYS,
    mlflow_summary_path: Path | None = None,
    institution_name: str | None = None,
    ferpa_threshold: int = 10,
    html_only: bool = False,
    browser_executable: str | None = None,
) -> Path:
    """Generate HTML (and optional PDF) packets plus a SHA-256 provenance manifest.

    Args:
        db_path: Path to the read-only DuckDB lakehouse snapshot.
        output_dir: Destination root directory for department folders and manifest JSON.
        college_code: Optional owning college filter.
        dept_codes: Optional sequence of department codes to render.
        academic_year: Optional reporting academic year override.
        sections: Ordered sequence of packet section keys to include.
        mlflow_summary_path: Optional JSON file containing MLflow Fairlearn/SHAP summary metadata.
        institution_name: Optional institution display name for packet headers.
        ferpa_threshold: Small-cell suppression threshold (default `10`).
        html_only: If True, skip Chromium PDF conversion even if a browser binary exists.
        browser_executable: Optional explicit Chromium/Chrome binary path override.

    Returns:
        `Path` to the written `program_review_manifest.json` provenance file.
    """
    if not db_path.is_file():
        raise FileNotFoundError(f"DuckDB lakehouse not found: {db_path}")

    # Load optional MLflow Fairlearn/SHAP audit summary JSON if provided on disk.
    mlflow_summary: dict[str, object] = {}
    if mlflow_summary_path is not None and mlflow_summary_path.is_file():
        # Parse MLflow audit summary JSON mapping when present on disk.
        raw_mlflow = json.loads(mlflow_summary_path.read_text(encoding="utf-8"))
        if isinstance(raw_mlflow, dict):
            mlflow_summary = {str(k): v for k, v in raw_mlflow.items()}

    # Discover target departments and detect Chromium availability for optional PDF rendering.
    targets = discover_departments(db_path, college_code=college_code, dept_codes=dept_codes)
    output_dir.mkdir(parents=True, exist_ok=True)
    # Enable PDF generation only when `--html-only` is unset and Chromium is installed.
    can_render_pdf = not html_only and find_chromium_executable(browser_executable) is not None
    records: list[RenderedPacketRecord] = []

    # Extract Gold data and render HTML (+ optional PDF) per target department.
    for target in targets:
        # Query Gold mart slices for the current target department.
        review_data = load_department_review_data(
            db_path,
            target,
            # Pass reporting year, section allowlist, and optional MLflow summary.
            academic_year=academic_year,
            sections=sections,
            mlflow_summary=mlflow_summary,
        )
        # Render self-contained HTML packet and create safe department output folder.
        rendered_html = render_program_review_html(
            review_data,
            institution_name=institution_name,
            ferpa_threshold=ferpa_threshold,
        )
        # Normalize department slug and write HTML packet to disk.
        dept_slug = _safe_slug(target.dept_code)
        dept_dir = output_dir / dept_slug
        dept_dir.mkdir(parents=True, exist_ok=True)
        # Write self-contained department HTML packet file.
        html_path = dept_dir / f"program_review_{dept_slug}.html"
        html_path.write_text(rendered_html, encoding="utf-8")

        # Render headless Chromium PDF alongside HTML when PDF generation is enabled.
        pdf_file: str | None = None
        pdf_sha: str | None = None
        pdf_bytes: int | None = None
        if can_render_pdf:
            # Print HTML packet to PDF and compute relative path, SHA-256, and byte size.
            pdf_path = dept_dir / f"program_review_{dept_slug}.pdf"
            render_html_to_pdf(html_path, pdf_path, executable=browser_executable)
            pdf_file = str(pdf_path.relative_to(output_dir))
            # Compute SHA-256 digest and byte size of the generated PDF artifact.
            pdf_sha = _sha256_file(pdf_path)
            pdf_bytes = pdf_path.stat().st_size

        # Record SHA-256 provenance entry for the rendered department packet.
        records.append(
            RenderedPacketRecord(
                college_code=target.college_code,
                dept_code=target.dept_code,
                # Store resolved year, HTML relative path, SHA-256 digest, and byte count.
                academic_year=review_data.academic_year,
                html_file=str(html_path.relative_to(output_dir)),
                html_sha256=_sha256_file(html_path),
                html_bytes=html_path.stat().st_size,
                # Store optional PDF metadata and included section keys.
                pdf_file=pdf_file,
                pdf_sha256=pdf_sha,
                pdf_bytes=pdf_bytes,
                sections_included=list(review_data.sections),
            )
        )

    # Assemble and persist top-level SHA-256 provenance manifest JSON.
    manifest = {
        "schema_version": "1.0",
        "generated_at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        # Record institution display name, FERPA threshold, and PDF flag.
        "institution_name": institution_name or os.getenv("EDUOSS_INSTITUTION_NAME", "EduOSS University"),
        "ferpa_suppression_threshold": ferpa_threshold,
        "pdf_rendered": can_render_pdf,
        # Record packet count and per-department provenance metadata.
        "packet_count": len(records),
        "packets": [asdict(rec) for rec in records],
    }
    # Write provenance manifest JSON to output directory and return its path.
    manifest_path = output_dir / "program_review_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for generating Academic Program Review HTML/PDF packets.

    Args:
        argv: Optional CLI argument list overriding `sys.argv[1:]`.

    Returns:
        Exit code `0` after writing packets and `program_review_manifest.json`.
    """
    # Configure CLI parser for lakehouse DB, output folder, and department filters.
    parser = argparse.ArgumentParser(
        description="Generate reproducible per-department Academic Program Review HTML/PDF packets."
    )
    # Register Lakehouse DuckDB input path option.
    parser.add_argument(
        "--db",
        type=Path,
        # Default to `DUCKDB_PATH` or the standard local lakehouse DuckDB path.
        default=Path(os.getenv("DUCKDB_PATH", str(REPO_ROOT / "data" / "university_lakehouse.duckdb"))),
        help="Path to DuckDB lakehouse snapshot",
    )
    # Register output directory and college/department filter options.
    parser.add_argument(
        "--output-dir",
        type=Path,
        # Default packet artifacts to `data/program_reviews`.
        default=REPO_ROOT / "data" / "program_reviews",
        help="Output directory for HTML, PDF, and manifest artifacts",
    )
    parser.add_argument("--college", default=None, help="Filter to one owning college_code")
    # Support repeatable `--dept` flags and reporting year override.
    parser.add_argument(
        "--dept",
        action="append",
        dest="depts",
        # Allow repeating `--dept` for selective department regeneration.
        default=None,
        help="Filter to one or more dept_code values (repeatable)",
    )
    parser.add_argument("--academic-year", type=int, default=None, help="Override reporting academic year")
    # Register comma-separated sections, MLflow summary, and institution label options.
    parser.add_argument(
        "--sections",
        default=",".join(DEFAULT_SECTION_KEYS),
        # Document all supported comma-separated section identifiers.
        help=f"Comma-separated sections ({','.join(DEFAULT_SECTION_KEYS)})",
    )
    parser.add_argument("--mlflow-summary-json", type=Path, default=None, help="Optional MLflow Fairlearn/SHAP summary JSON")
    parser.add_argument("--institution-name", default=None, help="Override institution name in packet header")
    # Register FERPA threshold, HTML-only flag, and Chromium binary path options.
    parser.add_argument("--ferpa-threshold", type=int, default=10, help="Small-cell suppression threshold (default 10)")
    parser.add_argument("--html-only", action="store_true", help="Emit HTML packets and manifest without invoking Chromium")
    parser.add_argument("--browser", default=None, help="Explicit Chromium/Edge/Chrome binary path")
    args = parser.parse_args(argv)

    # Parse comma-separated section list and generate all matching department packets.
    section_list = [s.strip() for s in str(args.sections).split(",") if s.strip()]
    # Render HTML/PDF packets and write SHA-256 manifest to `args.output_dir`.
    manifest_path = generate_program_review_packets(
        args.db,
        args.output_dir,
        # Pass college/department filters, academic year, and selected section keys.
        college_code=args.college,
        dept_codes=args.depts,
        academic_year=args.academic_year,
        sections=section_list,
        # Pass MLflow audit JSON, institution label, FERPA threshold, and PDF options.
        mlflow_summary_path=args.mlflow_summary_json,
        institution_name=args.institution_name,
        ferpa_threshold=args.ferpa_threshold,
        # Forward HTML-only flag and optional Chromium binary path.
        html_only=args.html_only,
        browser_executable=args.browser,
    )
    # Print manifest path confirmation and return success exit code.
    print(f"Wrote Academic Program Review manifest -> {manifest_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
