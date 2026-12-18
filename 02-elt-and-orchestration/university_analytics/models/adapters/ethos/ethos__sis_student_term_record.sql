with period_gpas_flat as (
    select
        json_extract_string(g.student, '$.id') as student_id,
        unnest(try_cast(g.period_based as json[])) as p
    from {{ source('raw_ethos', 'student_grade_point_averages') }} as g
),

period_gpas as (
    select
        pgf.student_id,
        json_extract_string(pgf.p, '$.academicPeriod.id') as period_id,
        json_extract_string(pgf.p, '$.academicLevel.id') as level_id,
        max(try_cast(json_extract_string(pgf.p, '$.value') as double)) as term_gpa,
        max(try_cast(json_extract_string(pgf.p, '$.attemptedCredits') as double))
            as attempted_credits,
        max(try_cast(json_extract_string(pgf.p, '$.earnedCredits') as double))
            as earned_credits
    from period_gpas_flat as pgf
    group by 1, 2, 3
),

cum_gpas_flat as (
    select
        json_extract_string(g.student, '$.id') as student_id,
        unnest(try_cast(g.cumulative as json[])) as c
    from {{ source('raw_ethos', 'student_grade_point_averages') }} as g
),

cum_gpas as (
    select
        cgf.student_id,
        json_extract_string(cgf.c, '$.academicLevel.id') as level_id,
        max(try_cast(json_extract_string(cgf.c, '$.value') as double)) as cum_gpa
    from cum_gpas_flat as cgf
    group by 1, 2
),

primary_program as (
    select
        json_extract_string(sap.student, '$.id') as student_id,
        json_extract_string(sap.academic_level, '$.id') as level_id,
        coalesce(al.code, 'UG') as career_code,
        coalesce(st.code, 'CAMP_01') as student_campus_code,
        row_number() over (
            partition by json_extract_string(sap.student, '$.id')
            order by
                case when lower(coalesce(sap.preference, '')) = 'primary' then 0 else 1 end,
                sap.start_on desc
        ) as rn
    from {{ source('raw_ethos', 'student_academic_programs') }} as sap
    left join {{ source('raw_ethos', 'academic_levels') }} as al
        on json_extract_string(sap.academic_level, '$.id') = al.id
    left join {{ source('raw_ethos', 'sites') }} as st
        on json_extract_string(sap.site, '$.id') = st.id
),

standing_dedup as (
    select
        json_extract_string(sas.student, '$.id') as student_id,
        json_extract_string(sas.academic_period, '$.id') as period_id,
        coalesce(ast_ovr.code, ast.code, 'GOOD') as academic_standing_code,
        row_number() over (
            partition by
                json_extract_string(sas.student, '$.id'),
                json_extract_string(sas.academic_period, '$.id')
            order by sas.id
        ) as rn
    from {{ source('raw_ethos', 'student_academic_standings') }} as sas
    left join {{ source('raw_ethos', 'academic_standings') }} as ast
        on json_extract_string(sas.standing, '$.id') = ast.id
    left join {{ source('raw_ethos', 'academic_standings') }} as ast_ovr
        on json_extract_string(sas.override_standing, '$.id') = ast_ovr.id
)

select
    false as is_pell_eligible,
    true as is_frozen,
    'ETHOS' as frozen_by,
    cast((hash(json_extract_string(prof.person, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(
        (
            hash(
                json_extract_string(prof.person, '$.id')
                || '::'
                || coalesce(pp.career_code, 'UG')
            ) & 9223372036854775807
        ) as bigint
    ) as career_id,
    cast(coalesce(ap.code, json_extract_string(prof.academic_period, '$.id')) as varchar)
        as term_code,
    cast(coalesce(pp.student_campus_code, 'CAMP_01') as varchar) as student_campus_code,
    cast(coalesce(styp.code, 'CONT') as varchar) as student_type_code,
    cast(coalesce(apes.code, 'EL') as varchar) as enrollment_status_code,
    cast(null as timestamp) as term_withdrawn_at,
    cast(null as varchar) as term_withdrawn_by,
    cast(null as varchar) as term_withdrawal_reason_code,
    cast(null as date) as last_attendance_date,
    cast(coalesce(res.code, 'IN') as varchar) as residency_code,
    cast(coalesce(sd.academic_standing_code, 'GOOD') as varchar) as academic_standing_code,
    cast(coalesce(pg.attempted_credits, 0.00) as numeric(6, 2)) as attempted_credits,
    cast(coalesce(pg.earned_credits, 0.00) as numeric(6, 2)) as earned_credits,
    cast(pg.term_gpa as numeric(4, 3)) as term_gpa,
    cast(cg.cum_gpa as numeric(4, 3)) as cum_gpa,
    cast(null as bigint) as advisor_id,
    current_timestamp as frozen_at,
    current_timestamp as updated_at,
    case lower(coalesce(prof.academic_load, ''))
        when 'parttime' then 'PT'
        when 'pt' then 'PT'
        else 'FT'
    end as enrollment_load_code
from {{ source('raw_ethos', 'student_academic_period_profiles') }} as prof
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(prof.academic_period, '$.id') = ap.id
left join primary_program as pp
    on json_extract_string(prof.person, '$.id') = pp.student_id and pp.rn = 1
left join {{ source('raw_ethos', 'student_types') }} as styp
    on json_extract_string(prof.type, '$.id') = styp.id
left join {{ source('raw_ethos', 'academic_period_enrollment_statuses') }} as apes
    on json_extract_string(prof.academic_period_enrollment_status, '$.id') = apes.id
left join {{ source('raw_ethos', 'residency_types') }} as res
    on json_extract_string(prof.residency, '$.id') = res.id
left join standing_dedup as sd
    on
        json_extract_string(prof.person, '$.id') = sd.student_id
        and json_extract_string(prof.academic_period, '$.id') = sd.period_id
        and sd.rn = 1
left join period_gpas as pg
    on
        json_extract_string(prof.person, '$.id') = pg.student_id
        and json_extract_string(prof.academic_period, '$.id') = pg.period_id
        and coalesce(pp.level_id, '') = coalesce(pg.level_id, '')
left join cum_gpas as cg
    on
        json_extract_string(prof.person, '$.id') = cg.student_id
        and coalesce(pp.level_id, '') = coalesce(cg.level_id, '')
