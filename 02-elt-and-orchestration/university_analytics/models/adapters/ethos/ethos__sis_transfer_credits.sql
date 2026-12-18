select
    'ETHOS' as source_system_code,
    'ETHOS' as source_user_id,
    'ETHOS' as created_by,
    'ETHOS' as updated_by,
    cast((hash(t.id) & 9223372036854775807) as bigint) as transfer_credit_id,
    cast((hash(json_extract_string(t.student, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(
        (
            hash(
                json_extract_string(t.student, '$.id')
                || '::'
                || coalesce(al.code, 'UG')
            ) & 9223372036854775807
        ) as bigint
    ) as career_id,
    cast(coalesce(ap.code, '202530') as varchar) as applied_term_code,
    cast('TRNS' as varchar) as credit_source_type_code,
    cast(json_extract_string(t.transferred_from, '$.institution.id') as varchar)
        as source_institution_ceeb,
    cast(json_extract_string(t.transferred_from, '$.course.number') as varchar)
        as source_course_code,
    cast(
        (hash(json_extract_string(t.equivalent_course, '$.id')) & 9223372036854775807) as bigint
    ) as equivalent_course_id,
    cast(
        coalesce(
            try_cast(json_extract_string(t.credit, '$.creditValue') as numeric(5, 2)),
            0.00
        ) as numeric(5, 2)
    ) as credits_attempted,
    cast(
        coalesce(
            try_cast(json_extract_string(t.credit, '$.creditValue') as numeric(5, 2)),
            0.00
        ) as numeric(5, 2)
    ) as credits_accepted,
    cast(json_extract_string(gd.grade, '$.value') as varchar) as transfer_grade,
    current_timestamp as created_at,
    current_timestamp as updated_at,
    (lower(coalesce(json_extract_string(t.status, '$.category'), 'approved')) = 'approved')
        as is_applied_to_degree
from {{ source('raw_ethos', 'student_course_transfers') }} as t
left join {{ source('raw_ethos', 'academic_levels') }} as al
    on json_extract_string(t.academic_level, '$.id') = al.id
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(t.academic_period, '$.id') = ap.id
left join {{ source('raw_ethos', 'grade_definitions') }} as gd
    on json_extract_string(t.grade, '$.id') = gd.id
