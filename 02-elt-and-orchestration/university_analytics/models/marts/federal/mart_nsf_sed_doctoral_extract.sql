-- NSF / NCSES Survey of Earned Doctorates (SED) Unit-Record Protected Respondent Extract
-- L4_Restricted (T4_FERPA_Record): restricted to IR statutory submission; blocked from BI & EduAI
with aid_support as (
    select
        person_id,
        max(
            case
                when fund_code = 'INST-ENDW-0001' then 'FELLOWSHIP'
                when fund_code = 'WAIV-GRAD-0001' then 'ASSISTANTSHIP'
                when fund_type_code = 'LOAN' then 'LOAN'
                else 'INSTITUTIONAL_GRANT'
            end
        ) as primary_support_source
    from {{ ref('stg_sis__financial_aid') }}
    group by 1
),

prior_ug as (
    select
        person_id,
        max(institution_ceeb) as baccalaureate_institution_ceeb
    from {{ ref('stg_sis__prior_education') }}
    where institution_type_code in ('UNIV_4YR', 'HIGH_SCHOOL')
    group by 1
)

select
    st.person_id as canonical_person_id,
    comp.award_term_code,
    rt_awd.academic_year as award_academic_year,
    comp.conferral_date,
    comp.program_code,
    comp.plan_code,
    xw.cip_code_6,
    xw.cip_title as primary_field_title,
    year(st.birth_date) as birth_year,
    st.sex_code,
    st.citizenship_code,
    st.visa_type,
    st.ipeds_race_ethnicity_code,
    st.is_first_gen,
    pu.baccalaureate_institution_ceeb,
    round(
        greatest(1.0, (rt_awd.term_seq - rt_adm.term_seq) / 2.0),
        1
    ) as time_to_degree_years,
    coalesce(sup.primary_support_source, 'SELF_OR_OTHER') as primary_support_source,
    coalesce(ao.outcome_status_code, 'UNKNOWN') as postgrad_plan_status,
    ao.employer_industry_naics,
    ao.annual_starting_salary_usd as postgrad_salary_usd,
    '{{ invocation_id }}' as invocation_id
from {{ ref('stg_sis__completions') }} as comp
inner join {{ ref('seed_program_plan_crosswalk') }} as xw
    on
        comp.program_code = xw.program_code
        and comp.plan_code = xw.plan_code
        and coalesce(comp.subplan_code, '') = coalesce(xw.subplan_code, '')
        and xw.campus_code = '*'
inner join {{ ref('stg_sis__students') }} as st
    on comp.person_id = st.person_id
inner join {{ ref('stg_sis__careers') }} as sc
    on comp.career_id = sc.career_id
inner join {{ sis_source('ref_terms') }} as rt_awd
    on comp.award_term_code = rt_awd.term_code
inner join {{ sis_source('ref_terms') }} as rt_adm
    on sc.admit_term_code = rt_adm.term_code
left join aid_support as sup
    on comp.person_id = sup.person_id
left join prior_ug as pu
    on comp.person_id = pu.person_id
left join {{ ref('stg_outcomes__alumni') }} as ao
    on
        comp.person_id = ao.person_id
        and comp.career_id = ao.career_id
        and comp.award_term_code = ao.award_term_code
where
    xw.ipeds_award_level_code = '17'
    and comp.is_primary_award is TRUE
