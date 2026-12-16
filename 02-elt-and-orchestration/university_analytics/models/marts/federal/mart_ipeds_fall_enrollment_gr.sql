with fall_cohort as (
    select
        c.cohort_term_code,
        c.cohort_academic_year,
        c.canonical_person_id,
        c.person_id,
        c.career_id,
        c.ipeds_race_ethnicity_code,
        c.sex_code,
        c.is_entry_pell_eligible,
        t.term_seq as entry_term_seq,
        case when coalesce(t.attempted_credits, 0) >= 12.0 then 'FT' else 'PT' end as full_time_part_time
    from {{ ref('int_cohort_entry') }} as c
    inner join {{ ref('int_student_term_cohort') }} as t
        on
            c.canonical_person_id = t.canonical_person_id
            and c.cohort_term_code = t.term_code
    where
        c.cohort_admit_type_code = 'FTFT'
        and c.career_code = 'UG'
        and t.counts_in_census is TRUE
),

completions as (
    select
        comp.person_id,
        comp.career_id,
        min(rt.term_seq) as first_award_term_seq
    from {{ ref('stg_sis__completions') }} as comp
    inner join {{ source('raw_sis', 'ref_terms') }} as rt
        on comp.award_term_code = rt.term_code
    where comp.is_primary_award is TRUE
    group by 1, 2
),

joined as (
    select
        fc.cohort_term_code,
        fc.cohort_academic_year,
        fc.ipeds_race_ethnicity_code,
        fc.sex_code,
        fc.full_time_part_time,
        fc.is_entry_pell_eligible,
        count(distinct fc.canonical_person_id) as cohort_n,
        count(
            distinct case
                when
                    cmp.first_award_term_seq is not NULL
                    and (cmp.first_award_term_seq - fc.entry_term_seq) <= 18
                    then fc.canonical_person_id
            end
        ) as grad_150_n
    from fall_cohort as fc
    left join completions as cmp
        on
            fc.person_id = cmp.person_id
            and fc.career_id = cmp.career_id
    group by 1, 2, 3, 4, 5, 6
)

select
    cohort_term_code,
    cohort_academic_year,
    ipeds_race_ethnicity_code,
    sex_code,
    full_time_part_time,
    is_entry_pell_eligible,
    {{ ferpa_suppress_count('cohort_n') }} as cohort_n_suppressed,
    {{ ferpa_suppress_count('grad_150_n') }} as grad_150_n_suppressed,
    {{ ferpa_suppression_status('cohort_n') }} as suppression_status,
    case
        when cohort_n >= 10 then round(100.0 * grad_150_n / cohort_n, 2)
    end as grad_rate_150_pct,
    '{{ invocation_id }}' as invocation_id
from joined
