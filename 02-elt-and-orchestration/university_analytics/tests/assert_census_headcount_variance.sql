WITH term_totals AS (
    SELECT
        term_code,
        SUM(unduplicated_headcount) AS total_headcount
    FROM {{ ref('mart_census_control_totals') }}
    GROUP BY 1
),
with_prev AS (
    SELECT
        term_code,
        total_headcount,
        LAG(total_headcount) OVER (ORDER BY term_code) AS prev_headcount
    FROM term_totals
)
SELECT
    term_code,
    total_headcount,
    prev_headcount
FROM with_prev
WHERE prev_headcount > 0
  AND ABS(total_headcount - prev_headcount) / CAST(prev_headcount AS DOUBLE) > 0.65
