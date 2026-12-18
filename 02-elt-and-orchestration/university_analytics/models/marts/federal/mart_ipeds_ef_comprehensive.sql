with fall_students as (
    select
        tc.term_code,
        tc.academic_year,
        tc.person_id,
        tc.canonical_person_id,
        tc.career_code,
        tc.student_type_code,
        tc.enrollment_load_code,
        tc.ipeds_race_ethnicity_code,
        tc.sex_code,
        st.birth_date,
        st.home_state_code,
        st.origin_country_code
    from {{ ref('int_student_term_cohort') }} as tc
    inner join {{ ref('stg_sis__students') }} as st
        on tc.person_id = st.person_id
    where
        tc.term_code like '%3'
        and tc.counts_in_census is TRUE
),

de_status as (
    select
        term_code,
        person_id,
        bool_and(instructional_method_code = 'ONLN') as is_exclusively_de,
        bool_or(instructional_method_code in ('ONLN', 'HYBR')) as has_any_de
    from {{ ref('stg_sis__enrollments') }}
    where counts_in_census is TRUE
    group by 1, 2
),

part_a as (
    select
        term_code,
        'PART_A_LEVEL' as ef_part,
        case
            when career_code = 'ND' then 'ND'
            when career_code in ('GR', 'PB', 'LAW', 'MED') then 'GR'
            when student_type_code = 'FTFT' then 'UG_FTFT'
            else 'UG_CONT_TRNS'
        end as ef_segment,
        enrollment_load_code as full_time_part_time,
        cast(ipeds_race_ethnicity_code as varchar) || '_' || sex_code as demographic_slice,
        count(distinct canonical_person_id) as headcount_n
    from fall_students
    group by 1, 2, 3, 4, 5
),

part_b_age as (
    select
        fs.term_code,
        'PART_B_AGE' as ef_part,
        case when fs.career_code in ('GR', 'PB', 'LAW', 'MED') then 'GR' else 'UG' end
            as ef_segment,
        fs.enrollment_load_code as full_time_part_time,
        case
            when (fs.academic_year - year(fs.birth_date)) < 18 then 'UNDER_18'
            when (fs.academic_year - year(fs.birth_date)) between 18 and 19 then '18_19'
            when (fs.academic_year - year(fs.birth_date)) between 20 and 21 then '20_21'
            when (fs.academic_year - year(fs.birth_date)) between 22 and 24 then '22_24'
            when (fs.academic_year - year(fs.birth_date)) between 25 and 29 then '25_29'
            when (fs.academic_year - year(fs.birth_date)) between 30 and 34 then '30_34'
            when (fs.academic_year - year(fs.birth_date)) between 35 and 39 then '35_39'
            when (fs.academic_year - year(fs.birth_date)) between 40 and 49 then '40_49'
            when (fs.academic_year - year(fs.birth_date)) between 50 and 64 then '50_64'
            else '65_PLUS'
        end as demographic_slice,
        count(distinct fs.canonical_person_id) as headcount_n
    from fall_students as fs
    group by 1, 2, 3, 4, 5
),

part_c_res as (
    select
        term_code,
        'PART_C_RESIDENCE' as ef_part,
        'UG_FIRST_TIME' as ef_segment,
        enrollment_load_code as full_time_part_time,
        coalesce(
            case when origin_country_code <> 'USA' then 'INTL' else home_state_code end,
            'UNKN'
        ) as demographic_slice,
        count(distinct canonical_person_id) as headcount_n
    from fall_students
    where career_code = 'UG' and student_type_code = 'FTFT'
    group by 1, 2, 3, 4, 5
),

part_g_de as (
    select
        fs.term_code,
        'PART_G_DISTANCE_ED' as ef_part,
        case
            when fs.career_code = 'ND' then 'UG_NON_DEGREE'
            when fs.career_code in ('GR', 'PB', 'LAW', 'MED') then 'GR'
            else 'UG_DEGREE_SEEKING'
        end as ef_segment,
        fs.enrollment_load_code as full_time_part_time,
        case
            when ds.is_exclusively_de then 'EXCLUSIVELY_DE'
            when ds.has_any_de then 'SOME_DE'
            else 'NO_DE'
        end as demographic_slice,
        count(distinct fs.canonical_person_id) as headcount_n
    from fall_students as fs
    left join de_status as ds
        on fs.term_code = ds.term_code and fs.person_id = ds.person_id
    group by 1, 2, 3, 4, 5
),

unioned as (
    select * from part_a
    union all
    select * from part_b_age
    union all
    select * from part_c_res
    union all
    select * from part_g_de
)

select
    term_code,
    ef_part,
    ef_segment,
    full_time_part_time,
    demographic_slice,
    {{ ferpa_suppress_count('headcount_n') }} as headcount_n_suppressed,
    {{ ferpa_suppression_status('headcount_n') }} as suppression_status,
    '{{ invocation_id }}' as invocation_id
from unioned
