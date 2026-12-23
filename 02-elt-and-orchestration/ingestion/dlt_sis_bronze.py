#!/usr/bin/env python3
"""dlt pipeline: extract Server 1 PostgreSQL SIS tables & CDC ledgers into DuckDB Bronze.

Streams all 47 OLTP reference, crosswalk, entity, and append-only CDC ledger tables
from Server 1 PostgreSQL into the ``raw_sis`` schema of Server 2 DuckDB using
PostgreSQL ``COPY ... TO STDOUT`` paired with PyArrow's C++ CSV reader.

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

# Map PostgreSQL information_schema `data_type` strings to explicit PyArrow types
# so pacsv never guesses schemas per 8 MiB chunk (which would strip leading zeros
# from strings like "003037" or widen integers inconsistently across chunks).
_PG_TO_PA: dict[str, pa.DataType] = {
    "smallint": pa.int64(),
    "integer": pa.int64(),
    "bigint": pa.int64(),
    "boolean": pa.bool_(),
    "date": pa.date32(),
    "time without time zone": pa.time64("us"),
    "timestamp without time zone": pa.timestamp("us"),
    "timestamp with time zone": pa.timestamp("us", tz="UTC"),
    # INVARIANT: Pin numeric to decimal128(38, 9) to match dlt's default DECIMAL
    # mapping and prevent DuckDB precision/scale mismatch on `write_disposition="replace"`.
    "numeric": pa.decimal128(38, 9),
    "double precision": pa.float64(),
    "real": pa.float64(),
    "character varying": pa.string(),
    "character": pa.string(),
    "text": pa.string(),
}

# Canonical extraction order for all 47 Server 1 SIS tables:
# reference/crosswalk tables (`ref_*`, `xw_*`) come first, followed by core
# person/student entities, operational fact tables, and append-only CDC ledgers.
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

# Explicit dlt column type hints for nullable columns that may be 100% NULL in
# small `--scale ci` synthetic loads. Without these hints, dlt omits or types
# all-NULL Parquet columns unpredictably, breaking downstream dbt staging casts.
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
    """Query PostgreSQL ``information_schema.columns`` once to pin Arrow CSV types.

    Args:
        conn: Open read-only ``psycopg2`` connection to the Server 1 SIS database.

    Returns:
        Nested dict ``{table_name: {column_name: pyarrow.DataType}}`` ordered by
        PostgreSQL ``ordinal_position`` for every table in ``public``.

    Raises:
        psycopg2.Error: If the metadata query against ``information_schema`` fails.
    """
    col_map: dict[str, dict[str, pa.DataType]] = {}
    with conn.cursor() as cur:
        # Ordering by ordinal_position mirrors the exact column order emitted by
        # `SELECT *` during COPY TO STDOUT.
        cur.execute(
            """
            SELECT table_name, column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = 'public'
            ORDER BY table_name, ordinal_position;
            """
        )
        for tbl, col, dtype in cur.fetchall():
            # Default unknown PostgreSQL custom/enum types to Arrow string so COPY never fails.
            col_map.setdefault(str(tbl), {})[str(col)] = _PG_TO_PA.get(str(dtype), pa.string())
    return col_map


def extract_table_arrow(
    table_name: str,
    conn: psycopg2.extensions.connection,
    col_types: dict[str, pa.DataType],
) -> Iterator[pa.RecordBatch]:
    """Stream a PostgreSQL table into PyArrow RecordBatches via CSV ``COPY``.

    Uses PostgreSQL's bulk ``COPY ... TO STDOUT`` protocol into an unlinked OS
    temp file, then parses it with PyArrow's C++ CSV reader so millions of rows
    bypass Python per-row dict allocation before entering ``dlt``.

    Args:
        table_name: Unqualified PostgreSQL table name in the ``public`` schema.
        conn: Open read-only ``psycopg2`` connection configured with ISO dates
            and UTC timezone.
        col_types: Mapping of column name to explicit ``pyarrow.DataType``
            derived from ``information_schema.columns``.

    Yields:
        Non-empty ``pyarrow.RecordBatch`` chunks (up to 8 MiB raw CSV each).

    Raises:
        psycopg2.Error: If the server-side ``COPY`` query fails.
        pyarrow.ArrowInvalid: If CSV values violate pinned ``col_types``.
    """
    # TemporaryFile unlinks immediately on POSIX and streams in OS page cache/disk
    # without creating orphaned staging files or exhausting container RAM.
    with tempfile.TemporaryFile() as tmp:
        with conn.cursor() as cur:
            # INVARIANT: Always use `COPY (SELECT * FROM "tbl") TO STDOUT`, not
            # bare `COPY "tbl" TO STDOUT`. PostgreSQL rejects bare `COPY tbl` on
            # declarative partitioned tables such as `sis_student_registrations`.
            cur.copy_expert(
                f'COPY (SELECT * FROM "{table_name}") TO STDOUT WITH (FORMAT csv, HEADER true, NULL \'\\N\')',
                tmp,
            )
        # Rewind file descriptor to byte 0 so PyArrow reads from the CSV header row.
        tmp.seek(0)
        # Stream in 8 MiB C++ blocks rather than `read_csv()` full-table materialization.
        reader = pacsv.open_csv(
            tmp,
            read_options=pacsv.ReadOptions(block_size=8 * 1024 * 1024),
            # Preserve embedded newlines inside quoted descriptions/notes.
            parse_options=pacsv.ParseOptions(newlines_in_values=True),
            convert_options=pacsv.ConvertOptions(
                # Apply explicit PostgreSQL->PyArrow type overrides so sparse columns keep SQL types.
                column_types=col_types,
                null_values=["\\N"],
                strings_can_be_null=True,
                # INVARIANT: Keep empty quoted strings ("") distinct from \N SQL NULLs
                # so dbt NOT NULL contracts match psycopg2 row-by-row extraction.
                quoted_strings_can_be_null=False,
                # PostgreSQL CSV COPY emits lowercase 't'/'f' for booleans.
                true_values=["t", "true", "True", "TRUE"],
                false_values=["f", "false", "False", "FALSE"],
            ),
        )
        for batch in reader:
            # dlt skips or mis-normalizes zero-row Arrow batches on empty tables.
            if batch.num_rows > 0:
                yield batch


def _ensure_staging_dirs() -> None:
    """Create ``TMPDIR`` and ``DLT_DATA_DIR`` directories if configured via env vars."""
    for env_key in ("TMPDIR", "DLT_DATA_DIR"):
        val = os.getenv(env_key, "").strip()
        if val:
            Path(val).mkdir(parents=True, exist_ok=True)


def extract_table(table_name: str) -> Iterator[list[dict[str, object]]]:
    """Fallback row-dict extractor using a PostgreSQL server-side cursor.

    Retained for tables absent from ``information_schema`` lookup or caller
    compatibility; fetches 5,000 rows per round trip to keep memory flat.

    Args:
        table_name: Unqualified PostgreSQL table name in ``public``.

    Yields:
        Lists of ``{column_name: value}`` row dicts (up to 5,000 rows each).

    Raises:
        psycopg2.Error: If connecting or streaming via server cursor fails.
    """
    # Ensure `scripts/` is on `sys.path` so `runtime_secrets` resolves Postgres kwargs.
    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_pg_connect_kwargs

    # Escape any double-quotes inside identifier and open read-only Postgres connection.
    safe_tbl = table_name.replace('"', '""')
    conn = psycopg2.connect(**get_pg_connect_kwargs())
    try:
        conn.set_session(readonly=True, autocommit=True)
        # Named server-side cursor streams results via FETCH rather than buffering
        # the entire table inside libpq on the client.
        with conn.cursor(name=f"cur_{table_name}") as cur:
            # Fetch 5,000 rows per network round-trip to balance memory and latency.
            cur.itersize = 5_000
            cur.execute(f'SELECT * FROM "{safe_tbl}";')
            cols: list[str] | None = None
            while True:
                # Stream next 5,000-row page via PostgreSQL cursor FETCH protocol.
                batch = cur.fetchmany(5_000)
                if not batch:
                    break
                if cols is None:
                    # `cur.description` holds 7-tuples whose [0] element is column name.
                    cols = [d[0] for d in (cur.description or ())]
                # Use `strict=True` so column/value tuple width mismatches fail fast.
                yield [dict(zip(cols, row, strict=True)) for row in batch]
    finally:
        conn.close()


def run_sis_bronze(duckdb_path: Path | None = None) -> None:
    """Run the full 47-table Server 1 SIS -> Server 2 DuckDB Bronze ``dlt`` load.

    Args:
        duckdb_path: Optional override path for the target DuckDB lakehouse file.
            Defaults to ``resolve_duckdb_path(repo_root)`` (``DUCKDB_PATH`` env).

    Raises:
        psycopg2.Error: If the Server 1 PostgreSQL connection or extraction fails.
        dlt.pipeline.exceptions.PipelineStepFailed: If Parquet staging or DuckDB
            loading fails.
    """
    # INVARIANT: Keep dlt worker counts pinned to 1 so low-RAM containers (12 GiB VM)
    # do not spawn parallel Parquet/DuckDB writers that trigger OOM kills.
    os.environ.setdefault("EXTRACT__WORKERS", "1")
    os.environ.setdefault("NORMALIZE__WORKERS", "1")
    os.environ.setdefault("LOAD__WORKERS", "1")
    # INVARIANT: Arrow RecordBatches bypass dlt's Python row normalizer, so dlt
    # will NOT inject `_dlt_load_id` or `_dlt_id` unless these two Parquet
    # normalizer flags are explicitly enabled (required by DuckDB NOT NULL schema).
    os.environ.setdefault("NORMALIZE__PARQUET_NORMALIZER__ADD_DLT_LOAD_ID", "true")
    os.environ.setdefault("NORMALIZE__PARQUET_NORMALIZER__ADD_DLT_ID", "true")
    # Cap in-memory Arrow/dict buffer sizes before flushing intermediate Parquet chunks.
    os.environ.setdefault("DATA_WRITER__BUFFER_MAX_ITEMS", "2000")
    os.environ.setdefault("DATA_WRITER__FILE_MAX_ITEMS", "25000")

    # Ensure staging/temp directories exist before importing runtime helpers.
    _ensure_staging_dirs()
    repo_root = Path(__file__).resolve().parents[2]
    # Add shared repo scripts and Phase 2 ingestion root to `sys.path` if absent.
    for path_entry in (str(repo_root / "scripts"), str(repo_root / "02-elt-and-orchestration")):
        if path_entry not in sys.path:
            sys.path.insert(0, path_entry)
    # Load DuckDB path and Postgres ODS secret helpers after updating `sys.path`.
    from runtime_env import resolve_duckdb_path
    from runtime_secrets import get_pg_connect_kwargs

    # Resolve DuckDB destination file and ensure parent directory exists before dlt init.
    target_duckdb = duckdb_path if duckdb_path is not None else resolve_duckdb_path(repo_root)
    target_duckdb.parent.mkdir(parents=True, exist_ok=True)
    mem_limit = os.getenv("EDUOSS_DUCKDB_MEM_LIMIT", "1500MB")

    # Configure dlt to write into `raw_sis` on the local DuckDB file with bounded
    # memory and 2 threads so container limits are respected.
    from ingestion.connectors.router import reconcile_pending_dlt_packages

    pipeline = dlt.pipeline(
        pipeline_name="sis_oltp_to_bronze",
        destination=dlt.destinations.duckdb(
            # Pass `global_config` PRAGMAs so DuckDB stays within memory_limit/threads.
            DuckDbCredentials(
                # Target DuckDB lakehouse path and cap memory/thread usage via PRAGMAs.
                str(target_duckdb),
                global_config={"memory_limit": mem_limit, "threads": 2},
            )
        ),
        dataset_name="raw_sis",
    )
    reconcile_pending_dlt_packages(pipeline, write_disposition="replace")

    # Batch small reference/crosswalk tables in groups of 9 to cut dlt load-package
    # overhead, while isolating each large fact/entity table into its own run.
    ref_tables = [t for t in SIS_TABLES if t.startswith(("ref_", "xw_"))]
    data_tables = [t for t in SIS_TABLES if t not in ref_tables]
    batches: list[list[str]] = [ref_tables[i : i + 9] for i in range(0, len(ref_tables), 9)] + [
        [t] for t in data_tables
    ]

    # Open one persistent read-only Server 1 Postgres connection across all table batches.
    load_infos: list[object] = []
    conn = psycopg2.connect(**get_pg_connect_kwargs())
    try:
        # Read-only + autocommit avoids long-lived idle-in-transaction locks across batches.
        conn.set_session(readonly=True, autocommit=True)
        with conn.cursor() as cur:
            # Force ISO date/timestamp formatting and UTC so PyArrow's parser never
            # depends on host locale or Postgres server timezone settings.
            cur.execute("SET datestyle = ISO; SET timezone = 'UTC';")
        # Introspect Server 1 column types once to map Postgres scalars to PyArrow types.
        pg_col_types = _fetch_pg_arrow_column_types(conn)
        for batch_tables in batches:
            # Wrap each table extractor in a `dlt.resource` so dlt handles Parquet
            # serialization, `_dlt_load_id` injection, and DuckDB table replacement.
            resources = [
                dlt.resource(
                    # Prefer zero-copy Arrow COPY extraction when `information_schema`
                    # column types exist; fall back to server-side cursor otherwise.
                    cast("Any", extract_table_arrow(tbl, conn, pg_col_types[tbl]))
                    if tbl in pg_col_types
                    else extract_table(tbl),
                    # Target Bronze table name and full-replace disposition per snapshot run.
                    name=tbl,
                    write_disposition="replace",
                    # Supply TABLE_COLUMN_HINTS so all-NULL columns in CI loads still
                    # materialize with the expected SQL type in DuckDB.
                    columns=cast("Any", TABLE_COLUMN_HINTS.get(tbl)),
                )
                for tbl in batch_tables
            ]
            # Load via Parquet so DuckDB ingests columnar Arrow buffers directly.
            load_infos.append(pipeline.run(resources, loader_file_format="parquet"))
            # Reclaim PyArrow/dlt staging buffers between batches to stay within 1.5 GB RAM.
            gc.collect()
    finally:
        # Always close the persistent read-only Server 1 PostgreSQL socket.
        conn.close()
    print(
        f"SIS Bronze load complete ({len(SIS_TABLES)} tables, {len(load_infos)} batches) "
        f"-> {target_duckdb}: {load_infos[-1] if load_infos else None}"
    )


if __name__ == "__main__":
    run_sis_bronze()
