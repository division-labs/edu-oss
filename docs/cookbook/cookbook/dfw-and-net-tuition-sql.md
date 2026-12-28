---
brief: Certified DuckDB SQL recipes for gateway course DFW bottlenecks and net tuition
  revenue discount-rate analysis.
owner: Provost Academic Affairs & CFO Budget Stewards
frappe_queue: ir-steward-curriculum
priority: Medium
review_cycle: semiannual
---

# SQL Cookbook: Gateway DFW Bottlenecks & Net Tuition Revenue

## 1. Gateway & Developmental Course DFW Bottlenecks

`main_gold.mart_course_bottlenecks` filters strictly to primary instructional components (preventing zero-credit lab double-counting) and computes `effective_final_grade = COALESCE(amended_grade, final_grade)` so post-term grade appeals update DFW metrics without altering frozen `'eot'` grades.

=== "Top Gateway DFW Bottlenecks (`20253`)"

    ```sql
    SELECT
        college_code,
        subject_code,
        course_number,
        course_title,
        is_gateway_course,
        is_developmental,
        SUM(enrollment_n) AS total_enrolled,
        SUM(dfw_n) AS total_dfw,
        ROUND(
            100.0 * SUM(dfw_n) / NULLIF(SUM(enrollment_n), 0),
            2
        ) AS weighted_dfw_pct
    FROM main_gold.mart_course_bottlenecks
    WHERE term_code = '20253'
      AND (is_gateway_course OR is_developmental)
    GROUP BY 1, 2, 3, 4, 5, 6
    HAVING SUM(enrollment_n) >= 20
    ORDER BY weighted_dfw_pct DESC
    LIMIT 20;
    ```

=== "Campus-Scoped DFW Comparison"

    ```sql
    SELECT
        class_campus_code,
        college_code,
        COUNT(DISTINCT subject_code || '-' || course_number) AS gateway_courses,
        SUM(enrollment_n) AS enrollments,
        ROUND(100.0 * SUM(dfw_n) / NULLIF(SUM(enrollment_n), 0), 2) AS dfw_rate_pct
    FROM main_gold.mart_course_bottlenecks
    WHERE term_code = '20253'
      AND is_gateway_course
    GROUP BY 1, 2
    ORDER BY dfw_rate_pct DESC;
    ```

## 2. Net Tuition Revenue (NTR) & Tuition Discounting

!!! info "Role Scope Policy (`L2_Internal` — Finance)"
    `main_gold.mart_net_tuition_aid` is classified **`L2_Internal`** and authorized for **`Admin`**, **`Provost`**, and **`IR Analyst`**. College Dean RLS roles (`Dean (ENG)`) are intentionally excluded in both Superset and EduAI.

=== "Net Tuition & Unfunded Discount Rate"

    ```sql
    SELECT
        academic_year,
        SUM(billed_students) AS total_billed_students,
        ROUND(SUM(gross_tuition_fees), 0) AS gross_tuition,
        ROUND(SUM(unfunded_institutional_discount), 0) AS unfunded_discount,
        ROUND(SUM(endowed_aid_offset), 0) AS endowed_aid,
        ROUND(SUM(net_tuition_revenue), 0) AS net_tuition_revenue,
        ROUND(
            100.0 * SUM(unfunded_institutional_discount)
            / NULLIF(SUM(gross_tuition_fees), 0),
            2
        ) AS discount_rate_pct
    FROM main_gold.mart_net_tuition_aid
    GROUP BY academic_year
    ORDER BY academic_year DESC;
    ```

=== "NTR by Student Campus"

    ```sql
    SELECT
        academic_year,
        student_campus_code,
        billed_students,
        ROUND(gross_tuition_fees, 0) AS gross_tuition,
        ROUND(unfunded_institutional_discount, 0) AS unfunded_discount,
        ROUND(net_tuition_revenue, 0) AS net_tuition_revenue
    FROM main_gold.mart_net_tuition_aid
    ORDER BY academic_year DESC, net_tuition_revenue DESC;
    ```
