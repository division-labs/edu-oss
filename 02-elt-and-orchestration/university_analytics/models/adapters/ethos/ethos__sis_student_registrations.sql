with grades_latest as (
    select
        json_extract_string(stg.student, '$.id') as student_id,
        json_extract_string(stg.course, '$.id') as course_uuid,
        json_extract_string(stg.academic_period, '$.id') as period_id,
        json_extract_string(gd_fin.grade, '$.value') as final_grade,
        json_extract_string(gd_mid.grade, '$.value') as midterm_grade,
        row_number() over (
            partition by
                json_extract_string(stg.student, '$.id'),
                json_extract_string(stg.course, '$.id'),
                json_extract_string(stg.academic_period, '$.id')
            order by stg.recorded_on desc nulls last, stg.id desc
        ) as rn
    from {{ source('raw_ethos', 'student_transcript_grades') }} as stg
    left join {{ source('raw_ethos', 'grade_definitions') }} as gd_fin
        on json_extract_string(stg.grade, '$.id') = gd_fin.id
    left join {{ source('raw_ethos', 'grade_definitions') }} as gd_mid
        on json_extract_string(stg.unverified_grade, '$.id') = gd_mid.id
)

select
    gl.midterm_grade,
    gl.final_grade,
    true as is_frozen,
    cast((hash(json_extract_string(reg.registrant, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(
        (
            hash(
                json_extract_string(reg.registrant, '$.id')
                || '::'
                || coalesce(al.code, 'UG')
            ) & 9223372036854775807
        ) as bigint
    ) as career_id,
    cast(coalesce(ap.code, json_extract_string(sec.academic_period, '$.id')) as varchar)
        as term_code,
    cast(coalesce(sec.code, sec.number, sec.id) as varchar) as crn,
    cast(coalesce(srs.code, 'RE') as varchar) as reg_status_code,
    cast(
        coalesce(
            try_cast(json_extract_string(reg.credit, '$.registrationCredit') as numeric(5, 2)),
            0.00
        ) as numeric(5, 2)
    ) as credit_hours_billed,
    cast(
        coalesce(json_extract_string(reg.grading_option, '$.gradeMode'), 'GR') as varchar
    ) as grade_mode_code,
    cast(null as varchar) as amended_grade,
    cast(null as timestamp) as amended_grade_at,
    cast(null as varchar) as amended_grade_by,
    cast('N' as varchar) as repeat_status_code,
    cast(
        coalesce(
            try_cast(reg.originally_registered_on as timestamp),
            current_timestamp
        ) as timestamp
    ) as enrolled_at,
    cast(null as date) as last_attendance_date,
    case
        when upper(coalesce(srs.code, '')) in ('DD', 'DR', 'DROP')
            then try_cast(reg.status_date as timestamp)
    end as dropped_at,
    case
        when
            lower(coalesce(srs.status, '')) = 'withdrawn'
            or upper(coalesce(srs.code, '')) like 'W%'
            then try_cast(reg.status_date as timestamp)
    end as withdrawn_at
from {{ source('raw_ethos', 'section_registrations') }} as reg
inner join {{ source('raw_ethos', 'sections') }} as sec
    on json_extract_string(reg.section, '$.id') = sec.id
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(sec.academic_period, '$.id') = ap.id
left join {{ source('raw_ethos', 'academic_levels') }} as al
    on json_extract_string(reg.academic_level, '$.id') = al.id
left join {{ source('raw_ethos', 'section_registration_statuses') }} as srs
    on json_extract_string(reg.status, '$.detail.id') = srs.id
left join grades_latest as gl
    on
        json_extract_string(reg.registrant, '$.id') = gl.student_id
        and json_extract_string(sec.course, '$.id') = gl.course_uuid
        and json_extract_string(sec.academic_period, '$.id') = gl.period_id
        and gl.rn = 1
