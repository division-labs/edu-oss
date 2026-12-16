with cohort_base as (
    select
        c.canonical_person_id,
        c.person_id,
        c.career_id,
        c.cohort_term_code,
        c.cohort_academic_year,
        c.cohort_admit_type_code,
        c.entry_campus_code,
        c.entry_college_code,
        c.entry_cip_code_6,
        c.ipeds_race_ethnicity_code,
        c.sex_code,
        c.is_entry_pell_eligible,
        c.is_entry_first_gen,
        rt.term_seq as entry_term_seq
    from {{ ref('int_cohort_entry') }} as c
    inner join {{ source('raw_sis', 'ref_terms') }} as rt
        on c.cohort_term_code = rt.term_code
    where c.career_code = 'UG'
),

admit_profile as (
    select
        person_id,
        admit_term_code,
        max(test_score_quintile) as test_score_quintile,
        max(hs_gpa) as hs_gpa
    from {{ ref('stg_sis__admissions') }}
    where is_admitted is TRUE
    group by 1, 2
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
)

select
    cb.canonical_person_id,
    cb.cohort_term_code,
    cb.cohort_academic_year,
    cb.cohort_admit_type_code,
    cb.entry_campus_code,
    cb.entry_college_code,
    cb.entry_cip_code_6,
    cb.ipeds_race_ethnicity_code,
    cb.sex_code,
    cb.is_entry_pell_eligible,
    cb.is_entry_first_gen,
    coalesce(ap.test_score_quintile, 0) as test_score_quintile,
    ap.hs_gpa,
    coalesce(cmp.first_award_term_seq is not NULL and (cmp.first_award_term_seq - cb.entry_term_seq) <= 12, FALSE) as completed_within_4yr,
    coalesce(cmp.first_award_term_seq is not NULL and (cmp.first_award_term_seq - cb.entry_term_seq) <= 18, FALSE) as completed_within_6yr,
    '{{ invocation_id }}' as invocation_id
from cohort_base as cb
left join admit_profile as ap
    on
        cb.person_id = ap.person_id
        and cb.cohort_term_code = ap.admit_term_code
left join completions as cmp
    on
        cb.person_id = cmp.person_id
        and cb.career_id = cmp.career_id
