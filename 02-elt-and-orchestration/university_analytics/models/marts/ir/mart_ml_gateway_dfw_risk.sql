with college_retention as (
    select
        entry_college_code as college_code,
        round(
            100.0 * sum(case when is_entry_pell_eligible then coalesce(cohort_n_suppressed, 0) else 0 end)
            / nullif(sum(coalesce(cohort_n_suppressed, 0)), 0),
            2
        ) as college_pell_share_pct,
        round(avg(retention_rate_pct), 2) as college_retention_rate_pct
    from {{ ref('mart_ipeds_retention') }}
    group by 1
),

scored_baseline as (
    select
        b.term_code,
        b.class_campus_code,
        b.college_code,
        b.dept_code,
        b.subject_code,
        b.course_number,
        b.course_title,
        b.is_gateway_course,
        b.is_developmental,
        b.enrollment_n,
        b.dfw_rate_pct,
        round(
            least(
                0.99,
                greatest(
                    0.01,
                    0.15
                    + (case when b.is_gateway_course then 0.20 else 0.0 end)
                    + (case when b.is_developmental then 0.25 else 0.0 end)
                    + (coalesce(b.dfw_rate_pct, 0.0) / 100.0) * 0.55
                    + (coalesce(cr.college_pell_share_pct, 25.0) / 100.0) * 0.05
                )
            ),
            4
        )::double as predicted_high_dfw_prob
    from {{ ref('mart_course_bottlenecks') }} as b
    left join college_retention as cr
        on b.college_code = cr.college_code
)

select
    term_code,
    class_campus_code,
    college_code,
    dept_code,
    subject_code,
    course_number,
    course_title,
    is_gateway_course,
    is_developmental,
    enrollment_n,
    dfw_rate_pct,
    predicted_high_dfw_prob,
    '{"baseline":"sql_prior","driver":"dfw_rate_pct"}' as top_shap_drivers,
    'sql_baseline_v0' as model_version,
    0.0::double as demographic_parity_diff,
    case
        when predicted_high_dfw_prob >= 0.65 then 'HIGH'
        when predicted_high_dfw_prob >= 0.35 then 'MODERATE'
        else 'LOW'
    end as risk_tier,
    strftime(current_timestamp, '%Y-%m-%dT%H:%M:%SZ') as scored_at_utc
from scored_baseline
