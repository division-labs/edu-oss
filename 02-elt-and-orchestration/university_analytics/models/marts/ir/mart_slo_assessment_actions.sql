with base as (
    select
        cast(academic_year as integer) as academic_year,
        cast(assessed_students_n as integer) as assessed_students_n,
        cast(met_benchmark_n as integer) as met_benchmark_n,
        cast(target_attainment_pct as double) as target_attainment_pct,
        upper(trim(cast(assessment_domain as varchar))) as assessment_domain,
        upper(trim(cast(college_code as varchar))) as college_code,
        upper(trim(cast(dept_code as varchar))) as dept_code,
        upper(trim(cast(program_code as varchar))) as program_code,
        trim(cast(outcome_code as varchar)) as outcome_code,
        trim(cast(outcome_title as varchar)) as outcome_title,
        trim(cast(assessment_method as varchar)) as assessment_method,
        trim(cast(loop_closing_action as varchar)) as loop_closing_action,
        trim(cast(resource_allocation_note as varchar)) as resource_allocation_note,
        upper(trim(cast(action_status as varchar))) as action_status,
        trim(cast(reviewed_by_role as varchar)) as reviewed_by_role
    from {{ ref('seed_slo_assessment_log') }}
),

scored as (
    select
        academic_year,
        assessment_domain,
        college_code,
        dept_code,
        program_code,
        outcome_code,
        outcome_title,
        assessment_method,
        assessed_students_n,
        met_benchmark_n,
        target_attainment_pct,
        loop_closing_action,
        resource_allocation_note,
        action_status,
        reviewed_by_role,
        round(100.0 * met_benchmark_n / nullif(assessed_students_n, 0), 2) as attainment_pct
    from base
)

select
    academic_year,
    assessment_domain,
    college_code,
    dept_code,
    program_code,
    outcome_code,
    outcome_title,
    assessment_method,
    target_attainment_pct,
    loop_closing_action,
    resource_allocation_note,
    action_status,
    reviewed_by_role,
    {{ ferpa_suppress_count('assessed_students_n') }} as assessed_students_n_suppressed,
    {{ ferpa_suppression_status('assessed_students_n') }} as suppression_status,
    {{ ferpa_suppress_value('attainment_pct', 'assessed_students_n') }} as attainment_pct,
    {{ ferpa_suppress_value('round(attainment_pct - target_attainment_pct, 2)', 'assessed_students_n') }}
        as gap_vs_target_pp,
    coalesce(attainment_pct >= target_attainment_pct, FALSE) as meets_target,
    (
        action_status in ('IMPLEMENTED', 'VERIFIED_IMPROVED')
        and length(coalesce(loop_closing_action, '')) > 0
    ) as loop_closed_flag
from scored
