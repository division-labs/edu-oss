---
brief: Column-level sensitivity and FERPA high-water-mark QA reference queries against
  sem_column_governance.
owner: IR Data Governance & CISO Security
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
---

# Column Classification Reference & QA High-Water-Mark

Every table and column governed in OpenMetadata and dbt is synchronized into **`main_gold.dim_column_governance`** and **`main_semantic.sem_column_governance`** (`L1_Public` / `T1_Non_FERPA`). Analysts can join this reference table during QA to immediately determine the highest sensitivity, FERPA tier, and regulated privacy flags (`is_pii`, `is_rhi`, `is_phi`, `is_ferpa_record`, `is_title_iv`) included in any dataset or query.

## Copy-Paste QA High-Water-Mark SQL

```sql
WITH referenced_columns AS (
    SELECT
        'main_semantic' AS table_schema,
        'sem_enrollment_kpis' AS table_name,
        'headcount_by_student_campus' AS column_name
    UNION ALL
    SELECT
        'main_gold',
        'mart_ipeds_retention',
        'cohort_n_suppressed'
)
SELECT
    COUNT(*) AS matched_columns,
    MAX(g.sensitivity_rank) AS max_sensitivity_rank,
    CASE MAX(g.sensitivity_rank)
        WHEN 4 THEN 'L4_Restricted'
        WHEN 3 THEN 'L3_Confidential'
        WHEN 2 THEN 'L2_Internal'
        WHEN 1 THEN 'L1_Public'
        ELSE 'UNKNOWN'
    END AS max_sensitivity_level,
    MAX(g.ferpa_rank) AS max_ferpa_rank,
    BOOL_OR(g.is_pii) AS any_pii,
    BOOL_OR(g.is_rhi) AS any_rhi,
    BOOL_OR(g.is_phi) AS any_phi,
    BOOL_OR(g.is_ferpa_record) AS any_ferpa_record,
    BOOL_OR(g.is_title_iv) AS any_title_iv
FROM referenced_columns AS rc
INNER JOIN main_semantic.sem_column_governance AS g
    ON rc.table_schema = g.table_schema
   AND rc.table_name = g.table_name
   AND LOWER(rc.column_name) = g.column_name;
```

In dbt models or audits, you can also invoke the reusable macro `{{ qa_max_classification('referenced_columns_cte') }}` from `macros/qa_classification.sql`.
