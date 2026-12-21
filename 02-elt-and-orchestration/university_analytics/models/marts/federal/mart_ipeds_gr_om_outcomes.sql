with entering_ug as (
    select
        c.cohort_term_code,
        c.cohort_academic_year,
        c.canonical_person_id,
        c.person_id,
        c.career_id,
        c.cohort_admit_type_code,
        c.is_entry_pell_eligible,
        st.university_id,
        t.term_seq as entry_term_seq,
        case
            when c.cohort_admit_type_code = 'FTFT' and t.enrollment_load_code = 'FT' then 'FTFT'
            when c.cohort_admit_type_code = 'FTFT' and t.enrollment_load_code = 'PT' then 'PTFT'
            when t.enrollment_load_code = 'FT' then 'FTNFT'
            else 'PTNFT'
        end as om_cohort_group
    from {{ ref('int_cohort_entry') }} as c
    inner join {{ ref('int_student_term_cohort') }} as t
        on
            c.canonical_person_id = t.canonical_person_id
            and c.cohort_term_code = t.term_code
    inner join {{ ref('stg_sis__students') }} as st
        on c.person_id = st.person_id
    where
        c.career_code = 'UG'
        and c.cohort_admit_type_code in ('FTFT', 'TRNS')
        and t.counts_in_census is TRUE
),

completions as (
    select
        comp.person_id,
        comp.career_id,
        min(rt.term_seq) as first_award_term_seq
    from {{ ref('stg_sis__completions') }} as comp
    inner join {{ sis_source('ref_terms') }} as rt
        on comp.award_term_code = rt.term_code
    where comp.is_primary_award is TRUE
    group by 1, 2
),

latest_enr as (
    select
        canonical_person_id,
        max(term_seq) as max_enrolled_term_seq
    from {{ ref('int_student_term_cohort') }}
    where counts_in_census is TRUE
    group by 1
),

nsc_ext as (
    select
        university_id,
        bool_or(is_external_graduate) as has_external_award,
        bool_or(is_record_found) as has_external_enrollment
    from {{ ref('stg_nsc__outcomes') }}
    group by 1
),

agg as (
    select
        eu.cohort_term_code,
        eu.cohort_academic_year,
        eu.om_cohort_group,
        eu.is_entry_pell_eligible,
        count(distinct eu.canonical_person_id) as cohort_n,
        count(
            distinct case
                when
                    cmp.first_award_term_seq is not NULL
                    and (cmp.first_award_term_seq - eu.entry_term_seq) <= 12
                    then eu.canonical_person_id
            end
        ) as awarded_4yr_100_n,
        count(
            distinct case
                when
                    cmp.first_award_term_seq is not NULL
                    and (cmp.first_award_term_seq - eu.entry_term_seq) <= 18
                    then eu.canonical_person_id
            end
        ) as awarded_6yr_150_n,
        count(
            distinct case
                when
                    cmp.first_award_term_seq is not NULL
                    and (cmp.first_award_term_seq - eu.entry_term_seq) <= 24
                    then eu.canonical_person_id
            end
        ) as awarded_8yr_200_n,
        count(
            distinct case
                when
                    cmp.first_award_term_seq is NULL
                    and le.max_enrolled_term_seq >= eu.entry_term_seq + 10
                    then eu.canonical_person_id
            end
        ) as still_enrolled_inst_n,
        count(
            distinct case
                when
                    cmp.first_award_term_seq is NULL
                    and coalesce(nsc.has_external_award, FALSE)
                    then eu.canonical_person_id
            end
        ) as external_award_n,
        count(
            distinct case
                when
                    cmp.first_award_term_seq is NULL
                    and coalesce(nsc.has_external_enrollment, FALSE)
                    then eu.canonical_person_id
            end
        ) as external_transfer_n
    from entering_ug as eu
    left join completions as cmp
        on eu.person_id = cmp.person_id and eu.career_id = cmp.career_id
    left join latest_enr as le
        on eu.canonical_person_id = le.canonical_person_id
    left join nsc_ext as nsc
        on eu.university_id = nsc.university_id
    group by 1, 2, 3, 4
)

select
    cohort_term_code,
    cohort_academic_year,
    om_cohort_group,
    is_entry_pell_eligible,
    {{ ferpa_suppress_count('cohort_n') }} as cohort_n_suppressed,
    {{ ferpa_suppress_count('awarded_4yr_100_n') }} as awarded_4yr_100_n_suppressed,
    {{ ferpa_suppress_count('awarded_6yr_150_n') }} as awarded_6yr_150_n_suppressed,
    {{ ferpa_suppress_count('awarded_8yr_200_n') }} as awarded_8yr_200_n_suppressed,
    {{ ferpa_suppress_count('still_enrolled_inst_n') }} as still_enrolled_inst_n_suppressed,
    {{ ferpa_suppress_count('external_award_n') }} as external_award_n_suppressed,
    {{ ferpa_suppress_count('external_transfer_n') }} as external_transfer_n_suppressed,
    {{ ferpa_suppression_status('cohort_n') }} as suppression_status,
    {{ ferpa_suppress_value('round(100.0 * awarded_4yr_100_n / cohort_n, 2)', 'cohort_n') }}
        as grad_rate_100_pct,
    {{ ferpa_suppress_value('round(100.0 * awarded_6yr_150_n / cohort_n, 2)', 'cohort_n') }}
        as grad_rate_150_pct,
    {{ ferpa_suppress_value('round(100.0 * awarded_8yr_200_n / cohort_n, 2)', 'cohort_n') }}
        as grad_rate_200_pct,
    '{{ invocation_id }}' as invocation_id
from agg
