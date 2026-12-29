-- Tabularis Reconciliation Recipe #03: Official Census Control Totals vs. Semantic KPI Parity (#292)
-- Run inside Tabularis (`/dba/`) during SOP-01 Pre-Submission Checklist to confirm
-- zero variance between `mart_census_control_totals` and `sem_enrollment_kpis`.

WITH control_totals AS (
    SELECT
        term_code,
        snapshot_version,
        student_campus_code,
        SUM(unduplicated_headcount) AS control_headcount,
        SUM(total_attempted_credits) AS control_credits
    FROM main_gold.mart_census_control_totals
    WHERE snapshot_type = 'census'
    GROUP BY 1, 2, 3
),

semantic_totals AS (
    SELECT
        term_code,
        student_campus_code,
        SUM(headcount_by_student_campus) AS semantic_headcount,
        SUM(sch_by_class_campus) AS semantic_sch
    FROM main_semantic.sem_enrollment_kpis
    WHERE snapshot_type = 'census'
    GROUP BY 1, 2
)

SELECT
    c.term_code,
    c.snapshot_version,
    c.student_campus_code,
    c.control_headcount,
    s.semantic_headcount,
    (c.control_headcount - COALESCE(s.semantic_headcount, 0)) AS headcount_variance,
    c.control_credits,
    s.semantic_sch
FROM control_totals AS c
LEFT JOIN semantic_totals AS s
    ON
        c.term_code = s.term_code
        AND c.student_campus_code = s.student_campus_code
ORDER BY c.term_code DESC, c.student_campus_code ASC;
