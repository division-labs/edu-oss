-- Shadow reconciliation analysis: Legacy ODS vs. Gold mart_net_tuition_aid
-- Run with: dbt compile --select reconcile_net_tuition_aid [--vars '{legacy_schema: legacy_ods}']

{% set legacy_schema = var('legacy_schema', none) %}
{% set legacy_table = var('legacy_ntr_table', 'mart_net_tuition_aid') %}

{% set a_query %}
    {% if legacy_schema %}
    select
        academic_year,
        student_campus_code,
        billed_students,
        gross_tuition_fees,
        unfunded_institutional_discount,
        endowed_aid_offset,
        net_tuition_revenue,
        bursar_billed_gross_tuition_fees,
        bursar_waivers_discounts,
        bursar_r2t4_refunds,
        bursar_net_tuition_revenue,
        institutional_discount_rate_pct,
        bursar_bad_debt_writeoff
    from {{ target.database }}.{{ legacy_schema }}.{{ legacy_table }}
    {% else %}
    select
        academic_year,
        student_campus_code,
        billed_students,
        gross_tuition_fees,
        unfunded_institutional_discount,
        endowed_aid_offset,
        net_tuition_revenue,
        bursar_billed_gross_tuition_fees,
        bursar_waivers_discounts,
        bursar_r2t4_refunds,
        bursar_net_tuition_revenue,
        institutional_discount_rate_pct,
        bursar_bad_debt_writeoff
    from {{ ref('mart_net_tuition_aid') }}
    {% endif %}
{% endset %}

{% set b_query %}
    select
        academic_year,
        student_campus_code,
        billed_students,
        gross_tuition_fees,
        unfunded_institutional_discount,
        endowed_aid_offset,
        net_tuition_revenue,
        bursar_billed_gross_tuition_fees,
        bursar_waivers_discounts,
        bursar_r2t4_refunds,
        bursar_net_tuition_revenue,
        institutional_discount_rate_pct,
        bursar_bad_debt_writeoff
    from {{ ref('mart_net_tuition_aid') }}
{% endset %}

{{ audit_helper.compare_and_classify_query_results(
    a_query=a_query,
    b_query=b_query,
    primary_key_columns=['academic_year', 'student_campus_code'],
    columns=[
        'academic_year',
        'student_campus_code',
        'billed_students',
        'gross_tuition_fees',
        'unfunded_institutional_discount',
        'endowed_aid_offset',
        'net_tuition_revenue',
        'bursar_billed_gross_tuition_fees',
        'bursar_waivers_discounts',
        'bursar_r2t4_refunds',
        'bursar_net_tuition_revenue',
        'institutional_discount_rate_pct',
        'bursar_bad_debt_writeoff'
    ]
) }}
