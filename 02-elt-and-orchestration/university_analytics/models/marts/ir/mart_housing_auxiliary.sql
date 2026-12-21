with census_ug as (
    select
        tc.person_id,
        tc.canonical_person_id,
        tc.career_id,
        tc.term_code,
        tc.major_term_seq,
        tc.student_campus_code,
        tc.cohort_admit_type_code,
        tc.is_pell_eligible,
        ha.hall_code,
        ha.hall_name,
        ha.hall_tier,
        ha.operational_bed_capacity,
        ha.housing_status_code,
        coalesce(ha.net_housing_billed, 0.00) as net_housing_billed,
        coalesce(ha.billed_meal_rate, 0.00) as billed_meal_rate,
        (ha.housing_status_code in ('CHECKED_IN', 'ASSIGNED')) as is_on_campus_resident,
        (nxt.canonical_person_id is not NULL) as persisted_next_major_term
    from {{ ref('int_student_term_cohort') }} as tc
    left join {{ ref('stg_housing__assignments') }} as ha
        on
            tc.person_id = ha.person_id
            and tc.career_id = ha.career_id
            and tc.term_code = ha.term_code
    left join {{ ref('int_student_term_cohort') }} as nxt
        on
            tc.canonical_person_id = nxt.canonical_person_id
            and nxt.major_term_seq = tc.major_term_seq + 1
            and nxt.counts_in_census is TRUE
    where
        tc.career_code = 'UG'
        and tc.counts_in_census is TRUE
),

agg as (
    select
        term_code,
        student_campus_code,
        is_on_campus_resident,
        is_pell_eligible,
        coalesce(hall_code, 'COMMUTER') as hall_code,
        coalesce(hall_tier, 'COMMUTER') as hall_tier,
        max(operational_bed_capacity) as operational_bed_capacity,
        count(distinct canonical_person_id) as student_n,
        count(
            distinct case when persisted_next_major_term then canonical_person_id end
        ) as persisted_n,
        round(sum(net_housing_billed), 2) as net_housing_revenue_usd,
        round(sum(billed_meal_rate), 2) as net_meal_revenue_usd
    from census_ug
    group by 1, 2, 3, 4, 5, 6
)

select
    term_code,
    student_campus_code,
    hall_code,
    hall_tier,
    operational_bed_capacity,
    is_on_campus_resident,
    is_pell_eligible,
    net_housing_revenue_usd,
    net_meal_revenue_usd,
    {{ ferpa_suppress_count('student_n') }} as student_n_suppressed,
    {{ ferpa_suppress_count('persisted_n') }} as persisted_n_suppressed,
    {{ ferpa_suppression_status('student_n') }} as suppression_status,
    case
        when is_on_campus_resident and operational_bed_capacity > 0
            then round(100.0 * student_n / operational_bed_capacity, 2)
    end as occupancy_pct,
    {{ ferpa_suppress_value('round(100.0 * persisted_n / student_n, 2)', 'student_n') }}
        as next_term_persistence_pct
from agg
