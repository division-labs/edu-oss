#!/usr/bin/env python3
"""dlt pipeline: extract Server 1 PostgreSQL SIS tables & CDC ledgers into DuckDB Bronze.

References:
  - dlt (data load tool) PostgreSQL & DuckDB destination specs (dlthub.com/docs)
  - Armbrust et al. (2021), Lakehouse: A New Generation of Open Platforms
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import dlt
import psycopg2
from dotenv import load_dotenv

load_dotenv()

SIS_TABLES = [
    "ref_terms",
    "xw_term_year",
    "ref_term_calendar",
    "ref_campuses",
    "ref_tuition_rates",
    "ref_ipeds_race_ethnicity",
    "ref_residency_codes",
    "ref_reg_status_codes",
    "ref_enrollment_status_codes",
    "ref_grade_codes",
    "ref_aid_fund_codes",
    "xw_program_plan",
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
    "sis_registration_events",
    "sis_financial_aid_events",
]

# Explicit column type hints for nullable columns that may be all-NULL in synthetic/CI loads
TABLE_COLUMN_HINTS: dict[str, dict[str, dict[str, str]]] = {
    "ref_residency_codes": {"effective_to_term": {"data_type": "text"}},
    "ref_aid_fund_codes": {"effective_to_term": {"data_type": "text"}},
    "xw_program_plan": {
        "effective_to_term": {"data_type": "text"},
        "subplan_title": {"data_type": "text"},
    },
    "sis_person_identity": {"preferred_name": {"data_type": "text"}},
    "sis_course_catalog": {"effective_to_term": {"data_type": "text"}},
    "sis_financial_aid_awards": {
        "cancelled_at": {"data_type": "timestamp"},
        "cancelled_by": {"data_type": "text"},
        "aid_adjustment_reason_code": {"data_type": "text"},
    },
    "sis_registration_events": {"prev_reg_status_code": {"data_type": "text"}},
}


def extract_table(table_name: str) -> Iterator[list[dict[str, object]]]:
    conn = psycopg2.connect(
        host=os.getenv("SIS_POSTGRES_HOST", "localhost"),
        port=int(os.getenv("SIS_POSTGRES_PORT", "5432")),
        dbname=os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
        user=os.getenv("SIS_POSTGRES_USER", "sis_admin"),
        password=os.getenv("SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
    )
    try:
        with conn.cursor(name=f"cur_{table_name}") as cur:
            cur.itersize = 10_000
            cur.execute(f"SELECT * FROM {table_name};")
            cols: list[str] | None = None
            while True:
                batch = cur.fetchmany(10_000)
                if not batch:
                    break
                if cols is None:
                    cols = [d[0] for d in cur.description]
                yield [dict(zip(cols, row, strict=True)) for row in batch]
    finally:
        conn.close()


def run_sis_bronze() -> None:
    duckdb_path = Path(os.getenv("DUCKDB_PATH", "./data/university_lakehouse.duckdb"))
    duckdb_path.parent.mkdir(parents=True, exist_ok=True)

    pipeline = dlt.pipeline(
        pipeline_name="sis_oltp_to_bronze",
        destination=dlt.destinations.duckdb(str(duckdb_path)),
        dataset_name="raw_sis",
    )

    resources = [
        dlt.resource(
            extract_table(tbl),
            name=tbl,
            write_disposition="replace",
            columns=TABLE_COLUMN_HINTS.get(tbl),
        )
        for tbl in SIS_TABLES
    ]
    info = pipeline.run(resources)
    print(f"SIS Bronze load complete -> {duckdb_path}: {info}")


if __name__ == "__main__":
    run_sis_bronze()
