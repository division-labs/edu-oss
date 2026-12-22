-- Zero-Download Tabularis (BI DuckDB L1/L2) -> VSCodium Parquet Handoff (#233)
-- Run inside Tabularis (`/dba/`, BI DuckDB connection) to write Zstd Parquet
-- directly to the shared L2 staging folder without downloading data locally.
-- Immediately readable in VSCodium (`/ide/`) at:
--   /home/eduoss/workspace/exports/gateway_bottlenecks_handoff.parquet
--   (also mounted at /app/data/exports/ml/gateway_bottlenecks_handoff.parquet)

COPY (
    SELECT
        term_code,
        class_campus_code,
        college_code,
        dept_code,
        subject_code,
        course_number,
        course_title,
        is_gateway_course,
        is_developmental,
        enrollment_n,
        sch_by_class_campus,
        dfw_n,
        dfw_rate_pct
    FROM main_gold.mart_course_bottlenecks
    WHERE is_gateway_course = TRUE
    ORDER BY term_code DESC, dfw_rate_pct DESC
) TO '/exports/ml/gateway_bottlenecks_handoff.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);
