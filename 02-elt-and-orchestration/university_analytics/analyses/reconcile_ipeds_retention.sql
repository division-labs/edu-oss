-- Shadow reconciliation analysis: Legacy ODS vs. Gold mart_ipeds_retention
-- Run with: dbt compile --select reconcile_ipeds_retention [--vars '{legacy_schema: legacy_ods}']

{% set legacy_schema = var('legacy_schema', none) %}
{% set legacy_table = var('legacy_retention_table', 'mart_ipeds_retention') %}

{% set a_query %}
    {% if legacy_schema %}
    select
        cohort_term_code,
        cohort_academic_year,
        entry_college_code,
        is_entry_pell_eligible,
        cohort_n_suppressed,
        retained_n_suppressed,
        suppression_status,
        retention_rate_pct
    from {{ target.database }}.{{ legacy_schema }}.{{ legacy_table }}
    {% else %}
    select
        cohort_term_code,
        cohort_academic_year,
        entry_college_code,
        is_entry_pell_eligible,
        cohort_n_suppressed,
        retained_n_suppressed,
        suppression_status,
        retention_rate_pct
    from {{ ref('mart_ipeds_retention') }}
    {% endif %}
{% endset %}

{% set b_query %}
    select
        cohort_term_code,
        cohort_academic_year,
        entry_college_code,
        is_entry_pell_eligible,
        cohort_n_suppressed,
        retained_n_suppressed,
        suppression_status,
        retention_rate_pct
    from {{ ref('mart_ipeds_retention') }}
{% endset %}

{{ audit_helper.compare_and_classify_query_results(
    a_query=a_query,
    b_query=b_query,
    primary_key_columns=['cohort_term_code', 'entry_college_code', 'is_entry_pell_eligible'],
    columns=[
        'cohort_term_code',
        'cohort_academic_year',
        'entry_college_code',
        'is_entry_pell_eligible',
        'cohort_n_suppressed',
        'retained_n_suppressed',
        'suppression_status',
        'retention_rate_pct'
    ]
) }}
