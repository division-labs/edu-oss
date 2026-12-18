with comp_base as (
    select
        rt.academic_year as award_year,
        xw.cip_code_6,
        xw.ipeds_award_level_code,
        comp.ipeds_major_num,
        st.ipeds_race_ethnicity_code,
        st.sex_code,
        comp.person_id,
        (comp.award_campus_code = 'CAMP_ONL') as is_distance_ed_program
    from {{ ref('stg_sis__completions') }} as comp
    inner join {{ sis_source('ref_terms') }} as rt
        on comp.award_term_code = rt.term_code
    inner join {{ ref('stg_sis__students') }} as st
        on comp.person_id = st.person_id
    left join {{ ref('seed_program_plan_crosswalk') }} as xw
        on
            comp.program_code = xw.program_code
            and comp.plan_code = xw.plan_code
            and coalesce(comp.subplan_code, '') = coalesce(xw.subplan_code, '')
            and xw.campus_code = '*'
),

agg as (
    select
        award_year,
        cip_code_6,
        ipeds_award_level_code,
        ipeds_major_num,
        ipeds_race_ethnicity_code,
        sex_code,
        is_distance_ed_program,
        count(*) as awards_n
    from comp_base
    group by 1, 2, 3, 4, 5, 6, 7
)

select
    award_year,
    cip_code_6,
    ipeds_award_level_code,
    ipeds_major_num,
    ipeds_race_ethnicity_code,
    sex_code,
    is_distance_ed_program,
    {{ ferpa_suppress_count('awards_n') }} as awards_n_suppressed,
    {{ ferpa_suppression_status('awards_n') }} as suppression_status,
    '{{ invocation_id }}' as invocation_id
from agg
