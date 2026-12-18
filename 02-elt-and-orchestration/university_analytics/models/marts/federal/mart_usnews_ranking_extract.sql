-- U.S. News & World Report Best Colleges Statistical Survey Extract
with section_sizes as (
    select
        e.term_code,
        coalesce(e.combined_section_id, e.term_code || '::' || e.crn) as section_group_key,
        count(*) as enrolled_n
    from {{ ref('stg_sis__enrollments') }} as e
    where
        e.term_code like '%3'
        and e.counts_in_census is TRUE
        and e.is_primary_component is TRUE
        and e.component_code = 'LEC'
    group by 1, 2
),

class_brackets as (
    select
        term_code,
        count(*) as total_lecture_sections,
        round(100.0 * avg(case when enrolled_n < 20 then 1.0 else 0.0 end), 2)
            as class_size_under_20_pct,
        round(100.0 * avg(case when enrolled_n between 20 and 29 then 1.0 else 0.0 end), 2)
            as class_size_20_to_29_pct,
        round(100.0 * avg(case when enrolled_n between 30 and 39 then 1.0 else 0.0 end), 2)
            as class_size_30_to_39_pct,
        round(100.0 * avg(case when enrolled_n between 40 and 49 then 1.0 else 0.0 end), 2)
            as class_size_40_to_49_pct,
        round(100.0 * avg(case when enrolled_n between 50 and 99 then 1.0 else 0.0 end), 2)
            as class_size_50_to_99_pct,
        round(100.0 * avg(case when enrolled_n >= 100 then 1.0 else 0.0 end), 2)
            as class_size_100_plus_pct
    from section_sizes
    group by 1
),

faculty_stats as (
    select
        term_code,
        count(distinct person_id) as total_faculty_n,
        sum(case when not is_adjunct then 1.0 else 0.333333 end) as faculty_fte_cds,
        round(100.0 * avg(case when not is_adjunct then 1.0 else 0.0 end), 2)
            as pct_faculty_full_time,
        round(
            100.0 * avg(
                case when highest_degree_code in ('PHD', 'MFA', 'JD', 'MD') then 1.0 else 0.0 end
            ),
            2
        ) as pct_faculty_terminal_degree
    from {{ ref('stg_sis__faculty_appointments') }}
    group by 1
),

hs_rank as (
    select
        tc.term_code,
        round(
            100.0 * avg(
                case
                    when pe.class_rank is not NULL and pe.class_size > 0
                        then case when (pe.class_rank * 1.0 / pe.class_size) <= 0.10 then 1.0 else 0.0 end
                end
            ),
            2
        ) as pct_ftft_top_10_pct_hs,
        round(
            100.0 * avg(
                case
                    when pe.class_rank is not NULL and pe.class_size > 0
                        then case when (pe.class_rank * 1.0 / pe.class_size) <= 0.25 then 1.0 else 0.0 end
                end
            ),
            2
        ) as pct_ftft_top_25_pct_hs
    from {{ ref('int_student_term_cohort') }} as tc
    inner join {{ ref('stg_sis__prior_education') }} as pe
        on tc.person_id = pe.person_id and pe.institution_type_code = 'HIGH_SCHOOL'
    where
        tc.career_code = 'UG'
        and tc.cohort_admit_type_code = 'FTFT'
        and tc.term_code = tc.cohort_term_code
        and tc.term_code like '%3'
        and tc.counts_in_census is TRUE
    group by 1
),

alumni_giving as (
    select round(avg(alumni_participation_rate_pct), 2) as alumni_giving_rate_avg_pct
    from (
        select
            fiscal_year,
            round(
                100.0 * sum(vse_alumni_donors) / nullif(sum(vse_alumni_solicitable_base), 0),
                2
            ) as alumni_participation_rate_pct
        from {{ ref('mart_advancement_vse') }}
        group by 1
        order by 1 desc
        limit 2
    )
)

select
    cds.reporting_term_code,
    cds.total_ug_headcount,
    cds.cds_ug_fte_onethird,
    cds.admit_rate_pct,
    cds.yield_rate_pct,
    cds.cds_sat_25th,
    cds.cds_sat_75th,
    cds.cds_act_25th,
    cds.cds_act_75th,
    cb.total_lecture_sections,
    cb.class_size_under_20_pct,
    cb.class_size_20_to_29_pct,
    cb.class_size_30_to_39_pct,
    cb.class_size_40_to_49_pct,
    cb.class_size_50_to_99_pct,
    cb.class_size_100_plus_pct,
    fs.pct_faculty_full_time,
    fs.pct_faculty_terminal_degree,
    hr.pct_ftft_top_10_pct_hs,
    hr.pct_ftft_top_25_pct_hs,
    ag.alumni_giving_rate_avg_pct,
    round(cds.cds_ug_fte_onethird / nullif(fs.faculty_fte_cds, 0), 1)
        as student_faculty_ratio_cds,
    '{{ invocation_id }}' as invocation_id
from {{ ref('mart_cds_enrollment_admissions') }} as cds
left join class_brackets as cb
    on cds.reporting_term_code = cb.term_code
left join faculty_stats as fs
    on cds.reporting_term_code = fs.term_code
left join hs_rank as hr
    on cds.reporting_term_code = hr.term_code
cross join alumni_giving as ag
where cds.reporting_term_code like '%3'
