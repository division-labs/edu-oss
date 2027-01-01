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
from eduoss.core.clients import connect_duckdb
from dlt.destinations.impl.duckdb.configuration import DuckDbCredentials
from dotenv import load_dotenv

load_dotenv()


def run_external_bronze(seed: int = 42, duckdb_path: Path | None = None) -> None:
    os.environ.setdefault("EXTRACT__WORKERS", "1")
    os.environ.setdefault("NORMALIZE__WORKERS", "1")
    os.environ.setdefault("LOAD__WORKERS", "1")
    os.environ.setdefault("DATA_WRITER__BUFFER_MAX_ITEMS", "2000")

    for env_key in ("TMPDIR", "DLT_DATA_DIR"):
        val = os.getenv(env_key, "").strip()
        if val:
            Path(val).mkdir(parents=True, exist_ok=True)

    repo_root = Path(__file__).resolve().parents[2]
    for path_entry in (str(repo_root / "02-elt-and-orchestration")):
        if path_entry not in sys.path:
            sys.path.insert(0, path_entry)
    from eduoss.core.env import resolve_duckdb_path

    rng = random.Random(seed)
    target_duckdb = duckdb_path if duckdb_path is not None else resolve_duckdb_path(repo_root)
    target_duckdb.parent.mkdir(parents=True, exist_ok=True)
    mem_limit = os.getenv("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB")

    con = connect_duckdb(target_duckdb, read_only=False, memory_limit=mem_limit, threads=2)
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
    con.close()

    now_ts = datetime.now(UTC)

    # 1. Slate Query Web Service JSON + Common App SDS fields (upstream source of demographics & Two-Question race/ethnicity)
    crm_rows = [
        {
            "guid": f"sl-per-{pid:08d}",
            "ref": f"{100000000 + pid}",
            "app_guid": f"sl-app-{pid:08d}",
            "common_app_id": f"CA{pid:08d}" if src == "COMMON_APP" else None,
            "sis_person_id": pid,
            "university_id": uid,
            "first": fname,
            "last": lname,
            "birthdate": bdate.isoformat() if bdate else None,
            "sex": sex,
            "citizenship": cit,
            "visa_type": visa,
            "hispanic_latino": is_hisp,
            "race_aian": r_aian,
            "race_asian": r_asian,
            "race_black": r_black,
            "race_nhpi": r_nhpi,
            "race_white": r_white,
            "first_generation": first_gen,
            "entry_term": term,
            "applicant_type": "First-Year" if admit_type == "FTFT" else "Transfer",
            "round": rng.choice(["Early Action", "Regular Decision", "Rolling"]),
            "admission_plan": rng.choice(["EA", "RD", "ROLL"]),
            "bin": "Decision Released" if dec else "Awaiting Review",
            "submitted_date": applied_at.isoformat() if applied_at else None,
            "decision": dec,
            "decision_released": admitted_at.isoformat() if admitted_at else None,
            "intended_program": prog,
            "intended_plan": plan,
            "ceeb_code": ceeb,
            "hs_gpa": float(hs_gpa) if hs_gpa is not None else None,
            "sat_composite": sat,
            "act_composite": act,
            "fee_waiver_used": bool(first_gen and rng.random() < 0.45),
            "source_name": "Common Application" if src == "COMMON_APP" else "Slate Direct",
            "utm_source": rng.choice(["commonapp_explore", "hs_visit", "collegeboard_search", "organic"]),
            "source_system_code": src,
            "ingested_at": now_ts.isoformat(),
        }
        for (
            pid, uid, term, src, admit_type, prog, plan, applied_at, admitted_at, dec,
            fname, lname, bdate, sex, cit, visa, is_hisp, r_aian, r_asian, r_black, r_nhpi, r_white,
            first_gen, ceeb, hs_gpa, sat, act,
        ) in applicants
    ]

    # 2. Canvas LMS REST API v1: Enrollment & Submission objects
    canvas_enrollments = []
    canvas_submissions = []
    for idx, (pid, uid, term, crn, enrolled_at, fgrade) in enumerate(registrations, start=1):
        last_act = now_ts - timedelta(days=rng.randint(0, 21))
        cur_score = round(rng.uniform(58.0, 99.5), 2)
        canvas_enrollments.append({
            "id": 100000 + idx,
            "course_id": 5000 + (idx % 40),
            "sis_course_id": f"{term}-{crn}",
            "course_section_id": 8000 + (idx % 100),
            "sis_section_id": f"{term}-{crn}-001",
            "sis_user_id": uid,
            "user_id": 20000 + pid,
            "type": "StudentEnrollment",
            "role": "StudentEnrollment",
            "enrollment_state": "active",
            "created_at": enrolled_at.isoformat() if enrolled_at else now_ts.isoformat(),
            "updated_at": last_act.isoformat(),
            "last_activity_at": last_act.isoformat(),
            "last_attended_at": last_act.isoformat(),
            "total_activity_time": rng.randint(1200, 86400),
            "grades": {
                "current_score": cur_score,
                "current_grade": fgrade or "B",
                "final_score": cur_score,
                "final_grade": fgrade,
            },
        })
        is_missing = rng.random() < 0.08
        is_late = (not is_missing) and (rng.random() < 0.12)
        canvas_submissions.append({
            "assignment_id": 9000 + (idx % 12),
            "user_id": 20000 + pid,
            "sis_user_id": uid,
            "sis_section_id": f"{term}-{crn}-001",
            "attempt": 1 if not is_missing else None,
            "score": None if is_missing else round(rng.uniform(10.0, 20.0), 1),
            "grade": None if is_missing else rng.choice(["A", "B", "C"]),
            "submission_type": None if is_missing else rng.choice(["online_upload", "online_quiz", "online_text_entry"]),
            "submitted_at": None if is_missing else (last_act - timedelta(hours=2)).isoformat(),
            "graded_at": None if is_missing else last_act.isoformat(),
            "grader_id": None if is_missing else 7001,
            "late": is_late,
            "missing": is_missing,
            "late_policy_status": "missing" if is_missing else ("late" if is_late else "none"),
            "seconds_late": rng.randint(60, 7200) if is_late else 0,
            "workflow_state": "unsubmitted" if is_missing else "graded",
        })

    # 3. National Student Clearinghouse (NSC) StudentTracker 3.0 standard layout
    nsc_rows = []
    for _idx, (pid, uid, term, *_) in enumerate(applicants[:800], start=1):
        graduated = rng.random() < 0.22
        begin_dt = datetime(int(term[:4]) + 1, 8, 25, tzinfo=UTC).date()
        end_dt = begin_dt + timedelta(days=110)
        nsc_rows.append({
            "your_unique_identifier": uid,
            "person_id": pid,
            "record_found": "Y",
            "college_code_branch": f"{rng.randint(1000, 9999):06d}-00",
            "college_name": rng.choice(["Regional State University", "Metro Community College", "Tech Polytechnic"]),
            "college_state": rng.choice(["OH", "MI", "PA", "IN", "NC"]),
            "two_year_four_year": rng.choice(["4", "4", "2"]),
            "public_private": rng.choice(["Public", "Public", "Private"]),
            "enrollment_begin": begin_dt.isoformat(),
            "enrollment_end": end_dt.isoformat(),
            "enrollment_status": rng.choice(["F", "H", "Q", "W"]),
            "graduated": "Y" if graduated else "N",
            "graduation_date": (end_dt + timedelta(days=180)).isoformat() if graduated else None,
            "degree_title": "Bachelor of Science" if graduated else None,
            "major_cip_1": rng.choice(["11.0701", "51.3801", "52.0301", "26.0101"]) if graduated else None,
        })

    from ingestion.connectors.router import reconcile_pending_dlt_packages

    pipeline = dlt.pipeline(
        pipeline_name="external_sources_to_bronze",
        destination=dlt.destinations.duckdb(
            DuckDbCredentials(
                str(target_duckdb),
                global_config={"memory_limit": mem_limit, "threads": 2},
            )
        ),
        dataset_name="raw_external",
    )
    reconcile_pending_dlt_packages(pipeline, write_disposition="replace")
    info = pipeline.run(
        [
            dlt.resource(crm_rows, name="crm_prospects_apps", write_disposition="replace"),
            dlt.resource(canvas_enrollments, name="canvas_enrollments", write_disposition="replace"),
            dlt.resource(canvas_submissions, name="canvas_submissions", write_disposition="replace"),
            dlt.resource(nsc_rows, name="nsc_student_tracker", write_disposition="replace"),
        ],
        loader_file_format="parquet",
    )
    print(f"External Bronze load complete -> {target_duckdb}: {info}")


if __name__ == "__main__":
    run_external_bronze()
