#!/usr/bin/env python3
"""dlt pipeline: extract Server 1 PostgreSQL SIS tables & CDC ledgers into DuckDB Bronze.

References:
  - dlt (data load tool) PostgreSQL & DuckDB destination specs (dlthub.com/docs)
  - Armbrust et al. (2021), Lakehouse: A New Generation of Open Platforms
"""

from __future__ import annotations

import gc
import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import dlt
import psycopg2
import pyarrow as pa
import pyarrow.csv as pacsv
from dlt.destinations.impl.duckdb.configuration import DuckDbCredentials
from dotenv import load_dotenv

load_dotenv()

_PG_TO_PA: dict[str, pa.DataType] = {
    "smallint": pa.int64(),
    "integer": pa.int64(),
    "bigint": pa.int64(),
    "boolean": pa.bool_(),
    "date": pa.date32(),
    "time without time zone": pa.time64("us"),
    "timestamp without time zone": pa.timestamp("us"),
    "timestamp with time zone": pa.timestamp("us", tz="UTC"),
    "numeric": pa.decimal128(38, 9),
    "double precision": pa.float64(),
    "real": pa.float64(),
    "character varying": pa.string(),
    "character": pa.string(),
    "text": pa.string(),
}

SIS_TABLES = [
    "ref_terms",
    "xw_term_year",
    "ref_term_calendar",
    "ref_campuses",
    "ref_tuition_rates",
    "ref_fte_rules",
    "ref_act_sat_concordance",
    "ref_charge_codes",
    "ref_buildings",
    "ref_rooms",
    "ref_residence_halls",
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
    "sis_section_instructors",
    "sis_transfer_credits",
    "sis_student_cohorts",
    "sis_student_holds",
    "sis_advisor_assignments",
    "sis_student_test_scores",
    "sis_student_prior_education",
    "sis_student_charges",
    "sis_student_payments",
    "gl_finance_transactions",
    "sis_section_meetings",
    "sis_housing_assignments",
    "sis_meal_plan_assignments",
    "adv_constituents",
    "adv_gifts_pledges",
    "adv_alumni_outcomes",
    "sis_registration_events",
    "sis_application_events",
    "sis_financial_aid_events",
]

# Explicit column type hints for nullable columns that may be all-NULL in synthetic/CI loads
TABLE_COLUMN_HINTS: dict[str, dict[str, dict[str, str]]] = {
    "ref_residency_codes": {"effective_to_term": {"data_type": "text"}},
    "ref_aid_fund_codes": {"effective_to_term": {"data_type": "text"}},
    "ref_fte_rules": {"parttime_headcount_factor": {"data_type": "decimal"}},
    "ref_buildings": {"year_renovated": {"data_type": "bigint"}},
    "xw_program_plan": {
        "effective_to_term": {"data_type": "text"},
        "subplan_title": {"data_type": "text"},
    },
    "sis_person_identity": {
        "preferred_name": {"data_type": "text"},
        "home_county_fips": {"data_type": "text"},
        "home_postal_prefix": {"data_type": "text"},
    },
    "sis_course_catalog": {"effective_to_term": {"data_type": "text"}},
    "sis_faculty_appointments": {
        "secondary_dept_code": {"data_type": "text"},
        "secondary_college_code": {"data_type": "text"},
        "salary_base_annual": {"data_type": "decimal"},
        "salary_9mo_equated": {"data_type": "decimal"},
    },
    "sis_transfer_credits": {},
    "sis_student_cohorts": {"end_term_code": {"data_type": "text"}},
    "sis_student_holds": {
        "amount_owed_usd": {"data_type": "decimal"},
        "released_at": {"data_type": "timestamp"},
        "release_reason_code": {"data_type": "text"},
    },
    "sis_advisor_assignments": {"effective_to_date": {"data_type": "date"}},
    "sis_student_test_scores": {
        "subscore_erw": {"data_type": "bigint"},
        "subscore_english": {"data_type": "bigint"},
        "subscore_math": {"data_type": "bigint"},
        "subscore_reading": {"data_type": "bigint"},
        "subscore_science": {"data_type": "bigint"},
    },
    "sis_student_prior_education": {
        "class_rank": {"data_type": "bigint"},
        "class_size": {"data_type": "bigint"},
        "degree_earned_code": {"data_type": "text"},
    },
    "gl_finance_transactions": {"term_code": {"data_type": "text"}},
    "sis_housing_assignments": {"move_out_date": {"data_type": "date"}},
    "adv_constituents": {"person_id": {"data_type": "bigint"}},
    "adv_alumni_outcomes": {
        "is_in_field_employment": {"data_type": "bool"},
        "annual_starting_salary_usd": {"data_type": "decimal"},
        "continuing_ed_institution": {"data_type": "text"},
    },
    "sis_financial_aid_awards": {
        "cancelled_at": {"data_type": "timestamp"},
        "cancelled_by": {"data_type": "text"},
        "aid_adjustment_reason_code": {"data_type": "text"},
    },
    "sis_registration_events": {"prev_reg_status_code": {"data_type": "text"}},
}


def _fetch_pg_arrow_column_types(
    conn: psycopg2.extensions.connection,
) -> dict[str, dict[str, pa.DataType]]:
    r"""Query PostgreSQL `information_schema.columns` once to pin exact Arrow types during CSV COPY."""
    col_map: dict[str, dict[str, pa.DataType]] = {}
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name, column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = 'public'
            ORDER BY table_name, ordinal_position;
            """
        )
        for tbl, col, dtype in cur.fetchall():
            col_map.setdefault(str(tbl), {})[str(col)] = _PG_TO_PA.get(str(dtype), pa.string())
    return col_map


def extract_table_arrow(
    table_name: str,
    conn: psycopg2.extensions.connection,
    col_types: dict[str, pa.DataType],
) -> Iterator[pa.RecordBatch]:
    r"""Stream a PostgreSQL table (including partitioned tables) via COPY -> PyArrow CSV batches."""
    with tempfile.TemporaryFile() as tmp:
        with conn.cursor() as cur:
            cur.copy_expert(
                f'COPY (SELECT * FROM "{table_name}") TO STDOUT WITH (FORMAT csv, HEADER true, NULL \'\\N\')',
                tmp,
            )
        tmp.seek(0)
        reader = pacsv.open_csv(
            tmp,
            read_options=pacsv.ReadOptions(block_size=8 * 1024 * 1024),
            parse_options=pacsv.ParseOptions(newlines_in_values=True),
            convert_options=pacsv.ConvertOptions(
                column_types=col_types,
                null_values=["\\N"],
                strings_can_be_null=True,
                quoted_strings_can_be_null=False,
                true_values=["t", "true", "True", "TRUE"],
                false_values=["f", "false", "False", "FALSE"],
            ),
        )
        for batch in reader:
            if batch.num_rows > 0:
                yield batch


def _ensure_staging_dirs() -> None:
    for env_key in ("TMPDIR", "DLT_DATA_DIR"):
        val = os.getenv(env_key, "").strip()
        if val:
            Path(val).mkdir(parents=True, exist_ok=True)


def extract_table(table_name: str) -> Iterator[list[dict[str, object]]]:
    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_pg_connect_kwargs

    safe_tbl = table_name.replace('"', '""')
    conn = psycopg2.connect(**get_pg_connect_kwargs())
    try:
        conn.set_session(readonly=True, autocommit=True)
        with conn.cursor(name=f"cur_{table_name}") as cur:
            cur.itersize = 5_000
            cur.execute(f'SELECT * FROM "{safe_tbl}";')
            cols: list[str] | None = None
            while True:
                batch = cur.fetchmany(5_000)
                if not batch:
                    break
                if cols is None:
                    cols = [d[0] for d in (cur.description or ())]
                yield [dict(zip(cols, row, strict=True)) for row in batch]
    finally:
        conn.close()


def run_sis_bronze(duckdb_path: Path | None = None) -> None:
    os.environ.setdefault("EXTRACT__WORKERS", "1")
    os.environ.setdefault("NORMALIZE__WORKERS", "1")
    os.environ.setdefault("LOAD__WORKERS", "1")
    os.environ.setdefault("NORMALIZE__PARQUET_NORMALIZER__ADD_DLT_LOAD_ID", "true")
    os.environ.setdefault("NORMALIZE__PARQUET_NORMALIZER__ADD_DLT_ID", "true")
    os.environ.setdefault("DATA_WRITER__BUFFER_MAX_ITEMS", "2000")
    os.environ.setdefault("DATA_WRITER__FILE_MAX_ITEMS", "25000")

    _ensure_staging_dirs()
    repo_root = Path(__file__).resolve().parents[2]
    for path_entry in (str(repo_root / "scripts"), str(repo_root / "02-elt-and-orchestration")):
        if path_entry not in sys.path:
            sys.path.insert(0, path_entry)
    from runtime_env import resolve_duckdb_path
    from runtime_secrets import get_pg_connect_kwargs

    target_duckdb = duckdb_path if duckdb_path is not None else resolve_duckdb_path(repo_root)
    target_duckdb.parent.mkdir(parents=True, exist_ok=True)
    mem_limit = os.getenv("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB")

    from ingestion.connectors.router import reconcile_pending_dlt_packages

    pipeline = dlt.pipeline(
        pipeline_name="sis_oltp_to_bronze",
        destination=dlt.destinations.duckdb(
            DuckDbCredentials(
                str(target_duckdb),
                global_config={"memory_limit": mem_limit, "threads": 2},
            )
        ),
        dataset_name="raw_sis",
    )
    reconcile_pending_dlt_packages(pipeline, write_disposition="replace")

    ref_tables = [t for t in SIS_TABLES if t.startswith(("ref_", "xw_"))]
    data_tables = [t for t in SIS_TABLES if t not in ref_tables]
    batches: list[list[str]] = [ref_tables[i : i + 9] for i in range(0, len(ref_tables), 9)] + [
        [t] for t in data_tables
    ]

    load_infos: list[object] = []
    conn = psycopg2.connect(**get_pg_connect_kwargs())
    try:
        conn.set_session(readonly=True, autocommit=True)
        with conn.cursor() as cur:
            cur.execute("SET datestyle = ISO; SET timezone = 'UTC';")
        pg_col_types = _fetch_pg_arrow_column_types(conn)
        for batch_tables in batches:
            resources = [
                dlt.resource(
                    cast("Any", extract_table_arrow(tbl, conn, pg_col_types[tbl]))
                    if tbl in pg_col_types
                    else extract_table(tbl),
                    name=tbl,
                    write_disposition="replace",
                    columns=cast("Any", TABLE_COLUMN_HINTS.get(tbl)),
                )
                for tbl in batch_tables
            ]
            load_infos.append(pipeline.run(resources, loader_file_format="parquet"))
            gc.collect()
    finally:
        conn.close()
    print(
        f"SIS Bronze load complete ({len(SIS_TABLES)} tables, {len(load_infos)} batches) "
        f"-> {target_duckdb}: {load_infos[-1] if load_infos else None}"
    )


if __name__ == "__main__":
    run_sis_bronze()
