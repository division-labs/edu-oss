-- Shadow reconciliation analysis: Legacy ODS vs. Gold mart_census_control_totals
-- Run with: dbt compile --select reconcile_census_control_totals [--vars '{legacy_schema: legacy_ods}']

{% set legacy_schema = var('legacy_schema', none) %}
{% set legacy_table = var('legacy_census_table', 'mart_census_control_totals') %}

{% set a_query %}
    {% if legacy_schema %}
    select
        term_code,
        snapshot_type,
        snapshot_version,
        student_campus_code,
        unduplicated_headcount,
        total_attempted_credits,
        pell_career_records
    from {{ target.database }}.{{ legacy_schema }}.{{ legacy_table }}
    {% else %}
    select
        term_code,
        snapshot_type,
        snapshot_version,
        student_campus_code,
        unduplicated_headcount,
        total_attempted_credits,
        pell_career_records
    from {{ ref('mart_census_control_totals') }}
    {% endif %}
{% endset %}

{% set b_query %}
    select
        term_code,
        snapshot_type,
        snapshot_version,
        student_campus_code,
        unduplicated_headcount,
        total_attempted_credits,
        pell_career_records
    from {{ ref('mart_census_control_totals') }}
{% endset %}

{{ audit_helper.compare_and_classify_query_results(
    a_query=a_query,
    b_query=b_query,
    primary_key_columns=['term_code', 'student_campus_code', 'snapshot_type', 'snapshot_version'],
    columns=[
        'term_code',
        'snapshot_type',
        'snapshot_version',
        'student_campus_code',
        'unduplicated_headcount',
        'total_attempted_credits',
        'pell_career_records'
    ]
) }}
