with gpa_cum as (
    select
        json_extract_string(g.student, '$.id') as student_id,
        unnest(try_cast(g.cumulative as json[])) as c
    from {{ source('raw_ethos', 'student_grade_point_averages') }} as g
),

gpa_by_level as (
    select
        gc.student_id,
        json_extract_string(gc.c, '$.academicLevel.id') as level_id,
        max(try_cast(json_extract_string(gc.c, '$.value') as double)) as cum_gpa,
        max(try_cast(json_extract_string(gc.c, '$.earnedCredits') as double))
            as cum_earned_credits
    from gpa_cum as gc
    group by 1, 2
),

sap_ranked as (
    select
        sap.id,
        json_extract_string(sap.student, '$.id') as student_id,
        json_extract_string(sap.academic_level, '$.id') as level_id,
        coalesce(al.code, 'UG') as career_code,
        coalesce(st.code, 'CAMP_01') as student_campus_code,
        coalesce(
            ap_start.code,
            strftime(try_cast(sap.start_on as date), '%Y%m'),
            '202530'
        ) as admit_term_code,
        case
            when
                lower(coalesce(json_extract_string(sap.enrollment_status, '$.status'), ''))
                = 'complete'
                then 'COMP'
            when
                lower(coalesce(json_extract_string(sap.enrollment_status, '$.status'), ''))
                = 'inactive'
                then 'DISC'
            else 'ACTV'
        end as career_status_code,
        row_number() over (
            partition by
                json_extract_string(sap.student, '$.id'),
                coalesce(al.code, 'UG')
            order by
                case when lower(coalesce(sap.preference, '')) = 'primary' then 0 else 1 end,
                sap.start_on asc
        ) as rn
    from {{ source('raw_ethos', 'student_academic_programs') }} as sap
    left join {{ source('raw_ethos', 'academic_levels') }} as al
        on json_extract_string(sap.academic_level, '$.id') = al.id
    left join {{ source('raw_ethos', 'sites') }} as st
        on json_extract_string(sap.site, '$.id') = st.id
    left join {{ source('raw_ethos', 'academic_periods') }} as ap_start
        on json_extract_string(sap.academic_periods, '$.starting.id') = ap_start.id
)

select
    cast((hash(r.student_id || '::' || r.career_code) & 9223372036854775807) as bigint)
        as career_id,
    cast((hash(r.student_id) & 9223372036854775807) as bigint) as person_id,
    cast(r.career_code as varchar) as career_code,
    cast(1 as smallint) as career_seq,
    cast(r.student_campus_code as varchar) as student_campus_code,
    cast(r.admit_term_code as varchar) as admit_term_code,
    cast('FTFT' as varchar) as admit_type_code,
    cast(r.career_status_code as varchar) as career_status_code,
    cast(null as varchar) as completed_term_code,
    cast(g.cum_gpa as numeric(4, 3)) as cum_gpa,
    cast(coalesce(g.cum_earned_credits, 0.00) as numeric(6, 2)) as cum_earned_credits,
    'ETHOS' as source_system_code,
    'ETHOS' as source_user_id,
    'ETHOS' as created_by,
    'ETHOS' as updated_by,
    current_timestamp as created_at,
    current_timestamp as updated_at
from sap_ranked as r
left join gpa_by_level as g
    on r.student_id = g.student_id and r.level_id = g.level_id
where r.rn = 1
