-- Student Achievement Measure (SAM) 4- & 6-Year Multi-Institutional Outcomes
with cohort_base as (
    select
        c.cohort_term_code,
        c.cohort_academic_year,
        c.cohort_admit_type_code,
        c.canonical_person_id,
        c.person_id,
        c.career_id,
        st.university_id,
        rt.term_seq as entry_term_seq
    from {{ ref('int_cohort_entry') }} as c
    inner join {{ ref('stg_sis__students') }} as st
        on c.person_id = st.person_id
    inner join {{ sis_source('ref_terms') }} as rt
        on c.cohort_term_code = rt.term_code
    where
        c.career_code = 'UG'
        and c.cohort_admit_type_code in ('FTFT', 'TRNS')
),

comp_inst as (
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

latest_inst_enr as (
    select
        canonical_person_id,
        max(term_seq) as max_term_seq
    from {{ ref('int_student_term_cohort') }}
    where counts_in_census is TRUE
    group by 1
),

nsc_ext as (
    select
        university_id,
        bool_or(is_external_graduate) as ext_graduated,
        bool_or(is_record_found) as ext_enrolled
    from {{ ref('stg_nsc__outcomes') }}
    group by 1
),

agg as (
    select
        cb.cohort_term_code,
        cb.cohort_academic_year,
        cb.cohort_admit_type_code,
        count(distinct cb.canonical_person_id) as cohort_n,
        count(
            distinct case
                when
                    ci.first_award_term_seq is not NULL
                    and (ci.first_award_term_seq - cb.entry_term_seq) <= 18
                    then cb.canonical_person_id
            end
        ) as graduated_this_inst_6yr_n,
        count(
            distinct case
                when
                    ci.first_award_term_seq is NULL
                    and coalesce(nsc.ext_graduated, FALSE)
                    then cb.canonical_person_id
            end
        ) as graduated_elsewhere_n,
        count(
            distinct case
                when
                    ci.first_award_term_seq is NULL
                    and not coalesce(nsc.ext_graduated, FALSE)
                    and (
                        le.max_term_seq >= cb.entry_term_seq + 10
                        or coalesce(nsc.ext_enrolled, FALSE)
                    )
                    then cb.canonical_person_id
            end
        ) as still_enrolled_any_inst_n
    from cohort_base as cb
    left join comp_inst as ci
        on cb.person_id = ci.person_id and cb.career_id = ci.career_id
    left join latest_inst_enr as le
        on cb.canonical_person_id = le.canonical_person_id
    left join nsc_ext as nsc
        on cb.university_id = nsc.university_id
    group by 1, 2, 3
)

select
    cohort_term_code,
    cohort_academic_year,
    cohort_admit_type_code,
    {{ ferpa_suppress_count('cohort_n') }} as cohort_n_suppressed,
    {{ ferpa_suppress_count('graduated_this_inst_6yr_n') }} as graduated_this_inst_n_suppressed,
    {{ ferpa_suppress_count('graduated_elsewhere_n') }} as graduated_elsewhere_n_suppressed,
    {{ ferpa_suppress_count('still_enrolled_any_inst_n') }} as still_enrolled_any_inst_n_suppressed,
    {{ ferpa_suppression_status('cohort_n') }} as suppression_status,
    {{ ferpa_suppress_value('round(100.0 * graduated_this_inst_6yr_n / cohort_n, 2)', 'cohort_n') }}
        as graduated_this_institution_pct,
    {{ ferpa_suppress_value('round(100.0 * graduated_elsewhere_n / cohort_n, 2)', 'cohort_n') }}
        as graduated_elsewhere_pct,
    {{ ferpa_suppress_value('round(100.0 * still_enrolled_any_inst_n / cohort_n, 2)', 'cohort_n') }}
        as still_enrolled_this_or_other_pct,
    '{{ invocation_id }}' as invocation_id
from agg
