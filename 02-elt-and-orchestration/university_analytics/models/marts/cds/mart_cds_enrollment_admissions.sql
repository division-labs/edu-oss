with census_b as (
    select
        tc.term_code as reporting_term_code,
        count(distinct tc.canonical_person_id) as total_ug_headcount,
        count(distinct case when tc.attempted_credits >= 12.0 then tc.canonical_person_id end)
            as full_time_ug_headcount,
        count(distinct case when tc.attempted_credits < 12.0 then tc.canonical_person_id end)
            as part_time_ug_headcount,
        round(sum(coalesce(fte.fte_cds_onethird, 0.0)), 2) as cds_ug_fte_onethird
    from {{ ref('int_student_term_cohort') }} as tc
    left join {{ ref('int_student_fte_metrics') }} as fte
        on
            tc.person_id = fte.person_id
            and tc.career_id = fte.career_id
            and tc.term_code = fte.term_code
    where
        tc.career_code = 'UG'
        and tc.counts_in_census is TRUE
    group by 1
),

term_census as (
    select
        term_code as reporting_term_code,
        min(calendar_date) as term_census_date
    from {{ ref('dim_institutional_calendar') }}
    where career_code = 'UG' and is_census_day is TRUE and term_code is not NULL
    group by 1
),

admissions_c as (
    select
        a.admit_term_code as reporting_term_code,
        count(distinct case when a.is_applied is TRUE then a.person_id end) as total_applicants,
        count(distinct case when a.is_admitted is TRUE then a.person_id end) as total_admitted,
        count(distinct case when a.is_confirmed is TRUE then a.person_id end) as total_confirmed,
        count(distinct case when a.is_matriculated is TRUE then a.person_id end) as total_enrolled_ftft,
        count(distinct case when a.is_melted is TRUE then a.person_id end) as summer_melt_count,
        round(
            avg(
                case
                    when a.admitted_at is not NULL and tc.term_census_date is not NULL
                        then tc.term_census_date - cast(a.admitted_at as DATE)
                end
            ),
            1
        ) as mean_admit_to_census_days
    from {{ ref('stg_sis__admissions') }} as a
    left join term_census as tc
        on a.admit_term_code = tc.reporting_term_code
    where a.admit_type_code = 'FTFT'
    group by 1
),

ftft_scores_f1 as (
    select
        tc.term_code as reporting_term_code,
        count(distinct tc.canonical_person_id) as ftft_enrolled_n,
        count(
            distinct case when ts.has_cds_considered_sat then tc.canonical_person_id end
        ) as sat_submit_n,
        count(
            distinct case when ts.has_cds_considered_act then tc.canonical_person_id end
        ) as act_submit_n,
        quantile_cont(ts.sat_cds_superscore_total, 0.25) as cds_sat_25th,
        quantile_cont(ts.sat_cds_superscore_total, 0.50) as cds_sat_50th,
        quantile_cont(ts.sat_cds_superscore_total, 0.75) as cds_sat_75th,
        quantile_cont(ts.act_cds_single_sitting, 0.25) as cds_act_25th,
        quantile_cont(ts.act_cds_single_sitting, 0.50) as cds_act_50th,
        quantile_cont(ts.act_cds_single_sitting, 0.75) as cds_act_75th,
        count(
            distinct case
                when ha.housing_status_code in ('CHECKED_IN', 'ASSIGNED')
                    then tc.canonical_person_id
            end
        ) as ftft_housed_n
    from {{ ref('int_student_term_cohort') }} as tc
    left join {{ ref('int_student_test_superscores') }} as ts
        on tc.person_id = ts.person_id
    left join {{ ref('stg_housing__assignments') }} as ha
        on
            tc.person_id = ha.person_id
            and tc.career_id = ha.career_id
            and tc.term_code = ha.term_code
    where
        tc.career_code = 'UG'
        and tc.cohort_admit_type_code = 'FTFT'
        and tc.term_code = tc.cohort_term_code
        and tc.counts_in_census is TRUE
    group by 1
),

ug_housing as (
    select
        tc.term_code as reporting_term_code,
        count(
            distinct case
                when ha.housing_status_code in ('CHECKED_IN', 'ASSIGNED')
                    then tc.canonical_person_id
            end
        ) as ug_housed_n
    from {{ ref('int_student_term_cohort') }} as tc
    inner join {{ ref('stg_housing__assignments') }} as ha
        on
            tc.person_id = ha.person_id
            and tc.career_id = ha.career_id
            and tc.term_code = ha.term_code
    where
        tc.career_code = 'UG'
        and tc.counts_in_census is TRUE
    group by 1
)

select
    b.reporting_term_code,
    b.total_ug_headcount,
    b.full_time_ug_headcount,
    b.part_time_ug_headcount,
    b.cds_ug_fte_onethird,
    coalesce(c.total_applicants, 0) as cds_c1_applicants,
    coalesce(c.total_admitted, 0) as cds_c1_admitted,
    coalesce(c.total_enrolled_ftft, 0) as cds_c1_enrolled,
    coalesce(c.summer_melt_count, 0) as summer_melt_count,
    case
        when coalesce(c.total_confirmed, 0) > 0
            then round(100.0 * coalesce(c.summer_melt_count, 0) / c.total_confirmed, 2)
    end as summer_melt_rate_pct,
    tc.term_census_date,
    c.mean_admit_to_census_days,
    round(fs.cds_sat_25th, 0) as cds_sat_25th,
    round(fs.cds_sat_50th, 0) as cds_sat_50th,
    round(fs.cds_sat_75th, 0) as cds_sat_75th,
    round(fs.cds_act_25th, 0) as cds_act_25th,
    round(fs.cds_act_50th, 0) as cds_act_50th,
    round(fs.cds_act_75th, 0) as cds_act_75th,
    case
        when coalesce(c.total_applicants, 0) > 0
            then round(100.0 * coalesce(c.total_admitted, 0) / c.total_applicants, 2)
    end as admit_rate_pct,
    case
        when coalesce(c.total_admitted, 0) > 0
            then round(100.0 * coalesce(c.total_enrolled_ftft, 0) / c.total_admitted, 2)
    end as yield_rate_pct,
    case
        when coalesce(fs.ftft_enrolled_n, 0) > 0
            then round(100.0 * fs.sat_submit_n / fs.ftft_enrolled_n, 2)
    end as cds_pct_submitting_sat,
    case
        when coalesce(fs.ftft_enrolled_n, 0) > 0
            then round(100.0 * fs.act_submit_n / fs.ftft_enrolled_n, 2)
    end as cds_pct_submitting_act,
    case
        when coalesce(fs.ftft_enrolled_n, 0) > 0
            then round(100.0 * fs.ftft_housed_n / fs.ftft_enrolled_n, 2)
    end as cds_pct_ftft_living_on_campus,
    case
        when b.total_ug_headcount > 0
            then round(100.0 * coalesce(uh.ug_housed_n, 0) / b.total_ug_headcount, 2)
    end as cds_pct_ug_living_on_campus,
    '{{ invocation_id }}' as invocation_id
from census_b as b
left join admissions_c as c
    on b.reporting_term_code = c.reporting_term_code
left join term_census as tc
    on b.reporting_term_code = tc.reporting_term_code
left join ftft_scores_f1 as fs
    on b.reporting_term_code = fs.reporting_term_code
left join ug_housing as uh
    on b.reporting_term_code = uh.reporting_term_code
