with census_b as (
    select
        term_code as reporting_term_code,
        count(distinct canonical_person_id) as total_ug_headcount,
        count(distinct case when attempted_credits >= 12.0 then canonical_person_id end) as full_time_ug_headcount,
        count(distinct case when attempted_credits < 12.0 then canonical_person_id end) as part_time_ug_headcount
    from {{ ref('int_student_term_cohort') }}
    where
        career_code = 'UG'
        and counts_in_census is TRUE
    group by 1
),

admissions_c as (
    select
        admit_term_code as reporting_term_code,
        count(distinct case when is_applied is TRUE then person_id end) as total_applicants,
        count(distinct case when is_admitted is TRUE then person_id end) as total_admitted,
        count(distinct case when is_matriculated is TRUE then person_id end) as total_enrolled_ftft
    from {{ ref('stg_sis__admissions') }}
    where admit_type_code = 'FTFT'
    group by 1
)

select
    b.reporting_term_code,
    b.total_ug_headcount,
    b.full_time_ug_headcount,
    b.part_time_ug_headcount,
    coalesce(c.total_applicants, 0) as cds_c1_applicants,
    coalesce(c.total_admitted, 0) as cds_c1_admitted,
    coalesce(c.total_enrolled_ftft, 0) as cds_c1_enrolled,
    case
        when coalesce(c.total_applicants, 0) > 0
            then round(100.0 * coalesce(c.total_admitted, 0) / c.total_applicants, 2)
    end as admit_rate_pct,
    case
        when coalesce(c.total_admitted, 0) > 0
            then round(100.0 * coalesce(c.total_enrolled_ftft, 0) / c.total_admitted, 2)
    end as yield_rate_pct,
    '{{ invocation_id }}' as invocation_id
from census_b as b
left join admissions_c as c
    on b.reporting_term_code = c.reporting_term_code
