---
brief: Certified DuckDB SQL recipes for student-campus headcount, class-campus SCH,
  census control totals, and CDS Section C1 funnels.
owner: University Registrar & Institutional Research
frappe_queue: ir-steward-registrar
priority: Medium
review_cycle: semiannual
---

# SQL Cookbook: Enrollment, SCH & Census Control Totals

!!! warning "Campus Attribution Rule: Student Campus vs. Class Campus"
    In `main_semantic.sem_enrollment_kpis`:

    - `headcount_by_student_campus` attributes each student to their **home/primary student campus** (`student_campus_code`), summing cleanly to unduplicated institutional headcount.
    - `sch_by_class_campus` attributes Student Credit Hours to the **campus delivering the course section** (`class_campus_code`) — so a `CAMP_01` student taking an online (`CAMP_ONL`) course adds headcount to `CAMP_01` and SCH to `CAMP_ONL`.

## Copy-Paste DuckDB Recipes

=== "Campus Headcount & SCH (Fall `20253`)"

    ```sql
    SELECT
        term_code,
        student_campus_code,
        headcount_by_student_campus,
        ROUND(sch_by_class_campus, 0) AS instructional_sch,
        ROUND(
            sch_by_class_campus / NULLIF(headcount_by_student_campus, 0),
            2
        ) AS avg_sch_per_student
    FROM main_semantic.sem_enrollment_kpis
    WHERE term_code = '20253'
      AND snapshot_type = 'census'
      AND snapshot_version = 1
    ORDER BY headcount_by_student_campus DESC;
    ```

=== "Multi-Year Fall Enrollment Trend"

    ```sql
    SELECT
        term_code,
        SUM(headcount_by_student_campus) AS total_headcount,
        ROUND(SUM(sch_by_class_campus), 0) AS total_sch
    FROM main_semantic.sem_enrollment_kpis
    WHERE term_code LIKE '%3'
      AND snapshot_type = 'census'
      AND snapshot_version = 1
    GROUP BY term_code
    ORDER BY term_code;
    ```

=== "Census Control & Pell Audit"

    ```sql
    SELECT
        term_code,
        student_campus_code,
        unduplicated_headcount,
        ROUND(total_attempted_credits, 1) AS total_sch,
        pell_career_records,
        ROUND(
            100.0 * pell_career_records / NULLIF(unduplicated_headcount, 0),
            1
        ) AS pell_pct
    FROM main_gold.mart_census_control_totals
    WHERE term_code = '20253'
      AND snapshot_type = 'census'
      AND snapshot_version = 1
    ORDER BY student_campus_code;
    ```

=== "CDS Section C1 Admissions Funnel"

    ```sql
    SELECT
        reporting_term_code,
        cds_c1_applicants,
        cds_c1_admitted,
        cds_c1_enrolled,
        admit_rate_pct,
        yield_rate_pct,
        total_ug_headcount
    FROM main_gold.mart_cds_enrollment_admissions
    ORDER BY reporting_term_code DESC;
    ```
