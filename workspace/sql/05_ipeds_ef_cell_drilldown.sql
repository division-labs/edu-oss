-- Tabularis Statutory QA Recipe #05: IPEDS Fall Enrollment & 150% Graduation Cell Drilldown (#292)
-- Run inside Tabularis (`/dba/`) before publishing IPEDS DCS files to `lakehouse-statutory-filings`
-- to audit visible vs. suppressed (`n < 10`) cohort cells and verify 150% completion rates.

SELECT
    cohort_term_code,
    cohort_academic_year,
    ipeds_race_ethnicity_code,
    sex_code,
    full_time_part_time,
    is_entry_pell_eligible,
    cohort_n_suppressed,
    grad_150_n_suppressed,
    grad_150_rate_pct,
    suppression_status
FROM main_gold.mart_ipeds_fall_enrollment_gr
ORDER BY
    cohort_term_code DESC,
    ipeds_race_ethnicity_code ASC,
    sex_code ASC,
    full_time_part_time ASC;
