---
brief: Certified DuckDB SQL recipes for FTFT retention, Pell equity gaps, and 150%
  6-year graduation rates with FERPA small-cell masking.
owner: Director of Institutional Research
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
---

# SQL Cookbook: Retention, 6-Year Graduation & FERPA Suppression

To comply with 34 CFR § 99.31 and institutional FERPA small-cell policy, `mart_ipeds_retention` and `mart_ipeds_fall_enrollment_gr` publish pre-suppressed counts (`cohort_n_suppressed`, `retained_n_suppressed`, `grad_150_n_suppressed`) paired with an explicit `suppression_status` column (`VISIBLE`, `SUPPRESSED_PRIMARY`, or `SUPPRESSED_COMPLEMENTARY`).

!!! tip "Deans: Querying Within Your RLS Scope"
    When signed into Apache Superset or EduAI as `dean_eng_user` (`ENG`), you do **not** need to alter the SQL below — Row-Level Security (`entry_college_code = 'ENG'`) is injected automatically at execution time.

## Copy-Paste DuckDB Recipes

=== "FTFT Retention by College & Pell"

    ```sql
    SELECT
        cohort_term_code,
        cohort_academic_year,
        entry_college_code,
        is_entry_pell_eligible,
        cohort_n_suppressed,
        retained_n_suppressed,
        retention_rate_pct,
        suppression_status
    FROM main_gold.mart_ipeds_retention
    ORDER BY cohort_term_code DESC, entry_college_code, is_entry_pell_eligible;
    ```

=== "Pell Equity Gap (Percentage-Point Delta)"

    ```sql
    WITH visible AS (
        SELECT
            cohort_term_code,
            entry_college_code,
            MAX(
                CASE WHEN NOT is_entry_pell_eligible THEN retention_rate_pct END
            ) AS non_pell_ret_pct,
            MAX(
                CASE WHEN is_entry_pell_eligible THEN retention_rate_pct END
            ) AS pell_ret_pct
        FROM main_gold.mart_ipeds_retention
        WHERE suppression_status = 'VISIBLE'
        GROUP BY 1, 2
    )
    SELECT
        cohort_term_code,
        entry_college_code,
        non_pell_ret_pct,
        pell_ret_pct,
        ROUND(pell_ret_pct - non_pell_ret_pct, 2) AS pell_equity_gap_pp
    FROM visible
    WHERE non_pell_ret_pct IS NOT NULL AND pell_ret_pct IS NOT NULL
    ORDER BY cohort_term_code DESC, pell_equity_gap_pp ASC;
    ```

=== "IPEDS 150% 6-Year Graduation Rate"

    ```sql
    SELECT
        cohort_term_code,
        cohort_academic_year,
        full_time_part_time,
        is_entry_pell_eligible,
        ipeds_race_ethnicity_code,
        sex_code,
        cohort_n_suppressed,
        grad_150_n_suppressed,
        grad_rate_150_pct,
        suppression_status
    FROM main_gold.mart_ipeds_fall_enrollment_gr
    WHERE suppression_status = 'VISIBLE'
    ORDER BY cohort_term_code DESC, grad_rate_150_pct ASC
    LIMIT 30;
    ```
