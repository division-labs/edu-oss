with exams as (
    select
        cast(academic_year as integer) as academic_year,
        cast(first_time_takers_n as integer) as first_time_takers_n,
        cast(first_time_passers_n as integer) as first_time_passers_n,
        cast(national_benchmark_pct as double) as national_benchmark_pct,
        cast(state_benchmark_pct as double) as state_benchmark_pct,
        upper(trim(cast(exam_code as varchar))) as exam_code,
        trim(cast(exam_name as varchar)) as exam_name,
        upper(trim(cast(college_code as varchar))) as college_code,
        upper(trim(cast(dept_code as varchar))) as dept_code,
        upper(trim(cast(program_code as varchar))) as program_code,
        trim(cast(reporting_agency as varchar)) as reporting_agency
    from {{ ref('seed_licensure_exam_results') }}
),

thresholds as (
    select
        cast(institution_floor_pct as double) as institution_floor_pct,
        cast(aspirational_goal_pct as double) as aspirational_goal_pct,
        upper(trim(cast(metric_code as varchar))) as metric_code,
        trim(cast(governance_body as varchar)) as governance_body
    from {{ ref('seed_achievement_thresholds') }}
    qualify row_number() over (
        partition by upper(trim(cast(metric_code as varchar)))
        order by cast(effective_academic_year as integer) desc
    ) = 1
),

joined as (
    select
        e.academic_year,
        e.exam_code,
        e.exam_name,
        e.college_code,
        e.dept_code,
        e.program_code,
        e.first_time_takers_n,
        e.first_time_passers_n,
        e.national_benchmark_pct,
        e.state_benchmark_pct,
        e.reporting_agency,
        t.institution_floor_pct,
        t.aspirational_goal_pct,
        t.governance_body,
        round(100.0 * e.first_time_passers_n / nullif(e.first_time_takers_n, 0), 2) as first_time_pass_rate_pct
    from exams as e
    left join thresholds as t
        on e.exam_code = t.metric_code
)

select
    academic_year,
    exam_code,
    exam_name,
    college_code,
    dept_code,
    program_code,
    national_benchmark_pct,
    state_benchmark_pct,
    institution_floor_pct,
    aspirational_goal_pct,
    reporting_agency,
    governance_body,
    {{ ferpa_suppress_count('first_time_takers_n') }} as first_time_takers_n_suppressed,
    {{ ferpa_suppress_count('first_time_passers_n') }} as first_time_passers_n_suppressed,
    {{ ferpa_suppression_status('first_time_takers_n') }} as suppression_status,
    {{ ferpa_suppress_value('first_time_pass_rate_pct', 'first_time_takers_n') }} as first_time_pass_rate_pct,
    {{ ferpa_suppress_value('round(first_time_pass_rate_pct - national_benchmark_pct, 2)', 'first_time_takers_n') }}
        as gap_vs_national_pp,
    {{ ferpa_suppress_value('round(first_time_pass_rate_pct - institution_floor_pct, 2)', 'first_time_takers_n') }}
        as gap_vs_institution_floor_pp,
    {{ ferpa_suppress_value('round(first_time_pass_rate_pct - aspirational_goal_pct, 2)', 'first_time_takers_n') }}
        as gap_vs_aspirational_goal_pp,
    case
        when institution_floor_pct is NULL then 'FLOOR_NOT_CONFIGURED'
        when aspirational_goal_pct is not NULL and first_time_pass_rate_pct >= aspirational_goal_pct
            then 'EXCEEDS_ASPIRATIONAL_GOAL'
        when first_time_pass_rate_pct >= institution_floor_pct
            then 'MEETS_INSTITUTION_FLOOR'
        else 'BELOW_INSTITUTION_FLOOR'
    end as threshold_status
from joined
