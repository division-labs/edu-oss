WITH bronze_counts AS (
    SELECT
        term_code,
        COUNT(DISTINCT person_id) AS bronze_headcount
    FROM {{ source('raw_sis', 'sis_student_term_record') }} AS str
    INNER JOIN {{ source('raw_sis', 'ref_enrollment_status_codes') }} AS es
        ON str.enrollment_status_code = es.enrollment_status_code
    WHERE es.counts_in_census IS TRUE
    GROUP BY 1
),
gold_counts AS (
    SELECT
        term_code,
        SUM(unduplicated_headcount) AS gold_headcount
    FROM {{ ref('mart_census_control_totals') }}
    GROUP BY 1
)
SELECT
    b.term_code,
    b.bronze_headcount,
    g.gold_headcount
FROM bronze_counts AS b
LEFT JOIN gold_counts AS g
    ON b.term_code = g.term_code
WHERE ABS(b.bronze_headcount - COALESCE(g.gold_headcount, 0)) > (b.bronze_headcount * 0.03)
