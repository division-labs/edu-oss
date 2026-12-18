-- Council of Graduate Schools (CGS / GRE) Survey of Graduate Enrollment and Degrees
with gr_xwalk as (
    select distinct
        program_code,
        plan_code,
        cip_code_6,
        ipeds_award_level_code,
        case
            when ipeds_award_level_code in ('17', '18') then 'DOCTORAL'
            else 'MASTERS_CERT'
        end as cgs_degree_tier,
        case
            when left(cip_code_6, 2) in ('11', '14', '15', '27', '40') then 'ENG_MATH_CS'
            when left(cip_code_6, 2) in ('26', '30') then 'BIO_LIFE_SCI'
            when left(cip_code_6, 2) in ('42', '45') then 'SOCIAL_BEHAV'
            when left(cip_code_6, 2) = '51' then 'HEALTH_SCI'
            when left(cip_code_6, 2) = '52' then 'BUSINESS'
            when left(cip_code_6, 2) = '13' then 'EDUCATION'
            else 'ARTS_HUMANITIES'
        end as cgs_broad_field_code
    from {{ ref('seed_program_plan_crosswalk') }}
    where campus_code = '*'
),

apps as (
    select
        aa.admit_term_code as term_code,
        coalesce(gx.cgs_broad_field_code, 'ARTS_HUMANITIES') as cgs_broad_field_code,
        coalesce(gx.cgs_degree_tier, 'MASTERS_CERT') as cgs_degree_tier,
        'FT' as enrollment_load_code,
        case when st.citizenship_code <> 'US' then 'INTL_NRA' else 'US_PR' end
            as citizenship_group,
        st.ipeds_race_ethnicity_code,
        st.sex_code,
        count(distinct case when aa.is_applied then aa.person_id end) as apps_n,
        count(distinct case when aa.is_admitted then aa.person_id end) as admits_n,
        0 as first_time_enrolled_n,
        0 as total_enrolled_n,
        0 as degrees_conferred_n
    from {{ ref('stg_sis__admissions') }} as aa
    inner join {{ ref('stg_sis__students') }} as st
        on aa.person_id = st.person_id
    left join gr_xwalk as gx
        on
            aa.intended_program_code = gx.program_code
            and aa.intended_plan_code = gx.plan_code
    where aa.intended_career_code in ('GR', 'PB')
    group by 1, 2, 3, 4, 5, 6, 7
),

enr as (
    select
        tc.term_code,
        coalesce(gx.cgs_broad_field_code, 'ARTS_HUMANITIES') as cgs_broad_field_code,
        coalesce(gx.cgs_degree_tier, 'MASTERS_CERT') as cgs_degree_tier,
        tc.enrollment_load_code,
        case when st.citizenship_code <> 'US' then 'INTL_NRA' else 'US_PR' end
            as citizenship_group,
        tc.ipeds_race_ethnicity_code,
        tc.sex_code,
        0 as apps_n,
        0 as admits_n,
        count(
            distinct case
                when tc.term_code = tc.cohort_term_code then tc.canonical_person_id
            end
        ) as first_time_enrolled_n,
        count(distinct tc.canonical_person_id) as total_enrolled_n,
        0 as degrees_conferred_n
    from {{ ref('int_student_term_cohort') }} as tc
    inner join {{ ref('stg_sis__students') }} as st
        on tc.person_id = st.person_id
    left join gr_xwalk as gx
        on tc.program_code = gx.program_code and tc.plan_code = gx.plan_code
    where
        tc.career_code in ('GR', 'PB')
        and tc.term_code like '%3'
        and tc.counts_in_census is TRUE
    group by 1, 2, 3, 4, 5, 6, 7
),

degs as (
    select
        comp.award_term_code as term_code,
        coalesce(gx.cgs_broad_field_code, 'ARTS_HUMANITIES') as cgs_broad_field_code,
        coalesce(gx.cgs_degree_tier, 'MASTERS_CERT') as cgs_degree_tier,
        'FT' as enrollment_load_code,
        case when st.citizenship_code <> 'US' then 'INTL_NRA' else 'US_PR' end
            as citizenship_group,
        st.ipeds_race_ethnicity_code,
        st.sex_code,
        0 as apps_n,
        0 as admits_n,
        0 as first_time_enrolled_n,
        0 as total_enrolled_n,
        count(*) as degrees_conferred_n
    from {{ ref('stg_sis__completions') }} as comp
    inner join {{ ref('stg_sis__students') }} as st
        on comp.person_id = st.person_id
    inner join gr_xwalk as gx
        on comp.program_code = gx.program_code and comp.plan_code = gx.plan_code
    where gx.ipeds_award_level_code in ('6', '7', '17', '18')
    group by 1, 2, 3, 4, 5, 6, 7
),

combined as (
    select * from apps
    union all
    select * from enr
    union all
    select * from degs
),

agg as (
    select
        term_code,
        cgs_broad_field_code,
        cgs_degree_tier,
        enrollment_load_code,
        citizenship_group,
        ipeds_race_ethnicity_code,
        sex_code,
        sum(apps_n) as apps_n,
        sum(admits_n) as admits_n,
        sum(first_time_enrolled_n) as first_time_enrolled_n,
        sum(total_enrolled_n) as total_enrolled_n,
        sum(degrees_conferred_n) as degrees_conferred_n
    from combined
    group by 1, 2, 3, 4, 5, 6, 7
)

select
    term_code,
    cgs_broad_field_code,
    cgs_degree_tier,
    enrollment_load_code,
    citizenship_group,
    ipeds_race_ethnicity_code,
    sex_code,
    {{ ferpa_suppress_count('apps_n') }} as apps_n_suppressed,
    {{ ferpa_suppress_count('admits_n') }} as admits_n_suppressed,
    {{ ferpa_suppress_count('first_time_enrolled_n') }} as first_time_enrolled_n_suppressed,
    {{ ferpa_suppress_count('total_enrolled_n') }} as total_enrolled_n_suppressed,
    {{ ferpa_suppress_count('degrees_conferred_n') }} as degrees_conferred_n_suppressed,
    {{ ferpa_suppression_status('total_enrolled_n') }} as suppression_status,
    '{{ invocation_id }}' as invocation_id
from agg
