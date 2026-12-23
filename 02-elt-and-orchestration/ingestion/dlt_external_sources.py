#!/usr/bin/env python3
"""Deterministic mock dlt extractors aligned to Canvas, NSC, Slate, and Common App schemas.

References:
  - Canvas LMS REST API v1: Enrollments & Submissions
    (https://canvas.instructure.com/doc/api/enrollments.html, submissions.html)
  - National Student Clearinghouse (NSC) StudentTracker 3.0 standard layout
    (https://www.studentclearinghouse.org/solutions/ed-insights/st3/)
  - Technolutions Slate Query Web Service JSON & Common App SDS export conventions
"""

from __future__ import annotations

import os
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import dlt
import duckdb
from dlt.destinations.impl.duckdb.configuration import DuckDbCredentials
from dotenv import load_dotenv

load_dotenv()


def run_external_bronze(seed: int = 42, duckdb_path: Path | None = None) -> None:
    """Generate and load deterministic external-system Bronze tables into DuckDB.

    Reads bounded slices of ``raw_sis.sis_admissions_applications`` and
    ``raw_sis.sis_student_registrations`` so generated Slate/Common App, Canvas
    LMS, and NSC StudentTracker 3.0 records share referential ``person_id`` and
    ``university_id`` keys with the SIS load.

    Args:
        seed: Deterministic PRNG seed for synthetic external payloads.
        duckdb_path: Optional override path to the DuckDB lakehouse file.
            Defaults to ``resolve_duckdb_path(repo_root)``.
    """
    # INVARIANT: Keep dlt worker counts pinned to 1 to avoid parallel Parquet/DuckDB
    # writers colliding on memory or DuckDB file locks inside small Docker VMs.
    os.environ.setdefault("EXTRACT__WORKERS", "1")
    os.environ.setdefault("NORMALIZE__WORKERS", "1")
    os.environ.setdefault("LOAD__WORKERS", "1")
    # Limit in-memory batch buffering before dlt spills Parquet chunks to staging.
    os.environ.setdefault("DATA_WRITER__BUFFER_MAX_ITEMS", "2000")

    # Pre-create temp/staging directories when injected via container env vars.
    for env_key in ("TMPDIR", "DLT_DATA_DIR"):
        val = os.getenv(env_key, "").strip()
        if val:
            Path(val).mkdir(parents=True, exist_ok=True)

    # Ensure `scripts/` is importable so `resolve_duckdb_path` locates the active DB.
    repo_root = Path(__file__).resolve().parents[2]
    for path_entry in (str(repo_root / "scripts"), str(repo_root / "02-elt-and-orchestration")):
        if path_entry not in sys.path:
            sys.path.insert(0, path_entry)
    # Import shared lakehouse path resolver once repo paths are on `sys.path`.
    from runtime_env import resolve_duckdb_path

    # Seed PRNG deterministically so CI and local snapshots emit identical rows.
    rng = random.Random(seed)
    target_duckdb = duckdb_path if duckdb_path is not None else resolve_duckdb_path(repo_root)
    target_duckdb.parent.mkdir(parents=True, exist_ok=True)
    mem_limit = os.getenv("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB")

    # Open DuckDB briefly to sample joined applicant/registration keys, then close
    # before dlt opens its own destination write connection (DuckDB single-writer lock).
    con = duckdb.connect(str(target_duckdb), config={"memory_limit": mem_limit, "threads": 2})
    # Sample up to 5,000 SIS applicants with person identity fields so Slate/NSC
    # records align 1:1 with real `person_id` and `university_id` keys.
    applicants = con.execute(
        """
        SELECT aa.person_id, pi.university_id, aa.admit_term_code, aa.source_system_code,
               aa.admit_type_code, aa.intended_program_code, aa.intended_plan_code,
               aa.applied_at, aa.admitted_at, aa.decision_code,
               pi.legal_first_name, pi.legal_last_name, pi.birth_date, pi.sex_code,
               pi.citizenship_code, pi.visa_type, pi.is_hispanic_latino,
               pi.is_race_aian, pi.is_race_asian, pi.is_race_black, pi.is_race_nhpi, pi.is_race_white,
               pi.is_first_gen, pi.high_school_ceeb, pi.hs_gpa, pi.sat_composite, pi.act_composite
        FROM raw_sis.sis_admissions_applications AS aa
        JOIN raw_sis.sis_person_identity AS pi ON aa.person_id = pi.person_id
        ORDER BY aa.person_id
        LIMIT 5000;
        """
    ).fetchall()
    # Sample up to 3,000 active (`RE`) course registrations for Canvas LMS activity.
    registrations = con.execute(
        """
        SELECT r.person_id, pi.university_id, r.term_code, r.crn, r.enrolled_at, r.final_grade
        FROM raw_sis.sis_student_registrations AS r
        JOIN raw_sis.sis_person_identity AS pi ON r.person_id = pi.person_id
        WHERE r.reg_status_code = 'RE'
        ORDER BY r.person_id, r.term_code, r.crn
        LIMIT 3000;
        """
    ).fetchall()
    # Close read handle immediately so dlt can acquire DuckDB's single-writer lock.
    con.close()

    now_ts = datetime.now(UTC)

    # 1. Slate Query Web Service JSON + Common App SDS fields (upstream source of demographics & Two-Question race/ethnicity)
    crm_rows = [
        {
            "guid": f"sl-per-{pid:08d}",
            "ref": f"{100000000 + pid}",
            "app_guid": f"sl-app-{pid:08d}",
            # Populate Common App ID only when SIS marks the applicant from `COMMON_APP`.
            "common_app_id": f"CA{pid:08d}" if src == "COMMON_APP" else None,
            "sis_person_id": pid,
            "university_id": uid,
            # Carry legal first/last names from `sis_person_identity`.
            "first": fname,
            "last": lname,
            # Convert Python date objects to ISO-8601 strings to match REST JSON payloads.
            "birthdate": bdate.isoformat() if bdate else None,
            "sex": sex,
            "citizenship": cit,
            "visa_type": visa,
            # Preserve federal Two-Question ethnicity/race boolean flags from SIS identity.
            "hispanic_latino": is_hisp,
            "race_aian": r_aian,
            "race_asian": r_asian,
            "race_black": r_black,
            # Keep NHPI, White, and first-generation indicator booleans aligned with IPEDS.
            "race_nhpi": r_nhpi,
            "race_white": r_white,
            "first_generation": first_gen,
            "entry_term": term,
            # Map SIS `FTFT` admit code to Slate `First-Year` label; others to `Transfer`.
            "applicant_type": "First-Year" if admit_type == "FTFT" else "Transfer",
            # Synthesize Slate admissions round and workflow bin metadata.
            "round": rng.choice(["Early Action", "Regular Decision", "Rolling"]),
            "admission_plan": rng.choice(["EA", "RD", "ROLL"]),
            "bin": "Decision Released" if dec else "Awaiting Review",
            "submitted_date": applied_at.isoformat() if applied_at else None,
            # Emit decision timestamp and intended academic program/plan codes.
            "decision": dec,
            "decision_released": admitted_at.isoformat() if admitted_at else None,
            "intended_program": prog,
            # Intended major plan code and high-school CEEB identifier.
            "intended_plan": plan,
            "ceeb_code": ceeb,
            # Cast Decimal HS GPA to Python float so Parquet/JSON serialization never fails.
            "hs_gpa": float(hs_gpa) if hs_gpa is not None else None,
            "sat_composite": sat,
            "act_composite": act,
            # Synthesize application fee-waiver indicator for first-generation applicants.
            "fee_waiver_used": bool(first_gen and rng.random() < 0.45),
            # Record CRM channel attribution (`Common Application` vs `Slate Direct`).
            "source_name": "Common Application" if src == "COMMON_APP" else "Slate Direct",
            "utm_source": rng.choice(["commonapp_explore", "hs_visit", "collegeboard_search", "organic"]),
            "source_system_code": src,
            "ingested_at": now_ts.isoformat(),
        }
        # Unpack tuple columns matching the exact SELECT projection order above.
        for (
            # Person/application keys, program, decision, and timestamps.
            pid, uid, term, src, admit_type, prog, plan, applied_at, admitted_at, dec,
            # Identity demographics, citizenship, visa, and Two-Question race/ethnicity flags.
            fname, lname, bdate, sex, cit, visa, is_hisp, r_aian, r_asian, r_black, r_nhpi, r_white,
            # First-gen flag, HS CEEB/GPA, and SAT/ACT scores.
            first_gen, ceeb, hs_gpa, sat, act,
        ) in applicants
    ]

    # 2. Canvas LMS REST API v1: Enrollment & Submission objects
    canvas_enrollments = []
    canvas_submissions = []
    for idx, (pid, uid, term, crn, enrolled_at, fgrade) in enumerate(registrations, start=1):
        # Generate recent LMS engagement timestamps within the trailing 21 days.
        last_act = now_ts - timedelta(days=rng.randint(0, 21))
        cur_score = round(rng.uniform(58.0, 99.5), 2)
        # Emit Canvas `StudentEnrollment` JSON object keyed by synthetic enrollment ID.
        canvas_enrollments.append({
            # Synthetic Canvas enrollment and course/section IDs.
            "id": 100000 + idx,
            "course_id": 5000 + (idx % 40),
            "sis_course_id": f"{term}-{crn}",
            "course_section_id": 8000 + (idx % 100),
            # Canvas SIS integration IDs follow `<term>-<crn>-<section>` convention.
            "sis_section_id": f"{term}-{crn}-001",
            "sis_user_id": uid,
            "user_id": 20000 + pid,
            "type": "StudentEnrollment",
            # Canvas `role` mirrors `StudentEnrollment` for learners.
            "role": "StudentEnrollment",
            # Emit standard Canvas active enrollment state and engagement metrics.
            "enrollment_state": "active",
            "created_at": enrolled_at.isoformat() if enrolled_at else now_ts.isoformat(),
            "updated_at": last_act.isoformat(),
            "last_activity_at": last_act.isoformat(),
            # Record simulated session attendance timestamp and cumulative LMS seconds.
            "last_attended_at": last_act.isoformat(),
            "total_activity_time": rng.randint(1200, 86400),
            # Nested `grades` object mirrors Canvas API v1 and flattens to `grades__*` in dlt.
            "grades": {
                # Current and final Canvas percentage scores and letter grades.
                "current_score": cur_score,
                "current_grade": fgrade or "B",
                # Mirror final score/grade fields from current term grading rollup.
                "final_score": cur_score,
                "final_grade": fgrade,
            },
        })
        # Model ~8% missing and ~12% late assignment submissions for early-alert signals.
        is_missing = rng.random() < 0.08
        is_late = (not is_missing) and (rng.random() < 0.12)
        # Emit Canvas Submission JSON payload keyed by `(assignment_id, sis_user_id, sis_section_id)`.
        canvas_submissions.append({
            # Assignment, user, and SIS section identifiers.
            "assignment_id": 9000 + (idx % 12),
            "user_id": 20000 + pid,
            "sis_user_id": uid,
            "sis_section_id": f"{term}-{crn}-001",
            # Leave attempt/score/grade NULL when `is_missing` matches Canvas `unsubmitted`.
            "attempt": 1 if not is_missing else None,
            "score": None if is_missing else round(rng.uniform(10.0, 20.0), 1),
            # Populate synthetic letter grade when the submission was turned in.
            "grade": None if is_missing else rng.choice(["A", "B", "C"]),
            # Submission modality and UTC submission timestamp.
            "submission_type": None if is_missing else rng.choice(["online_upload", "online_quiz", "online_text_entry"]),
            "submitted_at": None if is_missing else (last_act - timedelta(hours=2)).isoformat(),
            # Populate grader audit timestamps and Canvas `late_policy_status` flags.
            "graded_at": None if is_missing else last_act.isoformat(),
            "grader_id": None if is_missing else 7001,
            "late": is_late,
            "missing": is_missing,
            # Track late seconds and Canvas workflow state (`unsubmitted` vs `graded`).
            "late_policy_status": "missing" if is_missing else ("late" if is_late else "none"),
            "seconds_late": rng.randint(60, 7200) if is_late else 0,
            "workflow_state": "unsubmitted" if is_missing else "graded",
        })

    # 3. National Student Clearinghouse (NSC) StudentTracker 3.0 standard layout
    nsc_rows = []
    for _idx, (pid, uid, term, *_) in enumerate(applicants[:800], start=1):
        # Simulate subsequent transfer/graduation spells (~22% degree completion rate).
        graduated = rng.random() < 0.22
        begin_dt = datetime(int(term[:4]) + 1, 8, 25, tzinfo=UTC).date()
        end_dt = begin_dt + timedelta(days=110)
        # Build NSC StudentTracker 3.0 record for post-exit transfer/degree tracking.
        nsc_rows.append({
            # Map SIS university ID and internal person key to NSC return identifier.
            "your_unique_identifier": uid,
            "person_id": pid,
            "record_found": "Y",
            # Format 6-digit OPEID + 2-digit branch code (`001234-00`) per NSC ST3 spec.
            "college_code_branch": f"{rng.randint(1000, 9999):06d}-00",
            "college_name": rng.choice(["Regional State University", "Metro Community College", "Tech Polytechnic"]),
            "college_state": rng.choice(["OH", "MI", "PA", "IN", "NC"]),
            # 2-year vs 4-year institution sector and public/private control flags.
            "two_year_four_year": rng.choice(["4", "4", "2"]),
            "public_private": rng.choice(["Public", "Public", "Private"]),
            # Emit NSC enrollment spell dates and status (`F`=Full, `H`=Half, `Q`=Quarter, `W`=Withdrawn).
            "enrollment_begin": begin_dt.isoformat(),
            "enrollment_end": end_dt.isoformat(),
            "enrollment_status": rng.choice(["F", "H", "Q", "W"]),
            "graduated": "Y" if graduated else "N",
            # Populate degree title and 6-digit CIP code only for graduated spells.
            "graduation_date": (end_dt + timedelta(days=180)).isoformat() if graduated else None,
            "degree_title": "Bachelor of Science" if graduated else None,
            "major_cip_1": rng.choice(["11.0701", "51.3801", "52.0301", "26.0101"]) if graduated else None,
        })

    # Materialize all four external sources into DuckDB `raw_external` via Parquet
    # staging; nested Canvas `grades` dicts are automatically flattened by dlt.
    from ingestion.connectors.router import reconcile_pending_dlt_packages

    pipeline = dlt.pipeline(
        # Logical dlt pipeline identifier for external sources state & schema storage.
        pipeline_name="external_sources_to_bronze",
        destination=dlt.destinations.duckdb(
            # Constrain DuckDB RAM/threads for safe side-by-side container runs.
            DuckDbCredentials(
                # Configure target DuckDB file and bounded memory/thread PRAGMAs.
                str(target_duckdb),
                global_config={"memory_limit": mem_limit, "threads": 2},
            )
        ),
        # Target DuckDB schema name (`raw_external`).
        dataset_name="raw_external",
    )
    # Run all four external resources in a single Parquet load package into `raw_external`.
    reconcile_pending_dlt_packages(pipeline, write_disposition="replace")
    info = pipeline.run(
        [
            dlt.resource(crm_rows, name="crm_prospects_apps", write_disposition="replace"),
            # Stage Canvas LMS enrollments, submissions, and NSC transfer/degree records.
            dlt.resource(canvas_enrollments, name="canvas_enrollments", write_disposition="replace"),
            dlt.resource(canvas_submissions, name="canvas_submissions", write_disposition="replace"),
            # Stage National Student Clearinghouse transfer/graduation return rows.
            dlt.resource(nsc_rows, name="nsc_student_tracker", write_disposition="replace"),
        ],
        loader_file_format="parquet",
    )
    print(f"External Bronze load complete -> {target_duckdb}: {info}")


if __name__ == "__main__":
    run_external_bronze()
