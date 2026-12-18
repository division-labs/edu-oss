select
    false as is_gen_ed,
    cast(c.number as varchar) as course_number,
    cast((hash(c.id) & 9223372036854775807) as bigint) as course_id,
    cast(coalesce(s.abbreviation, 'GEN') as varchar) as subject_code,
    cast(
        coalesce(
            json_extract_string(c.titles, '$[0].value'),
            coalesce(s.abbreviation, 'GEN') || ' ' || coalesce(c.number, '')
        ) as varchar
    ) as course_title,
    cast(coalesce(u.code, s.abbreviation, 'GEN') as varchar) as college_code,
    cast(coalesce(u.code, s.abbreviation, 'GEN') as varchar) as dept_code,
    cast(coalesce(al.code, 'UG') as varchar) as course_level_code,
    cast('24.0101' as varchar) as cip_code_6,
    (
        cast(coalesce(try_cast(left(c.number, 3) as integer), 100) as integer) < 200
    ) as is_gateway_course,
    (
        cast(coalesce(try_cast(left(c.number, 3) as integer), 100) as integer) < 100
    ) as is_developmental
from {{ source('raw_ethos', 'courses') }} as c
left join {{ source('raw_ethos', 'subjects') }} as s
    on json_extract_string(c.subject, '$.id') = s.id
left join {{ source('raw_ethos', 'educational_institution_units') }} as u
    on json_extract_string(c.owning_institution_units, '$[0].institutionUnit.id') = u.id
left join {{ source('raw_ethos', 'academic_levels') }} as al
    on json_extract_string(c.academic_levels, '$[0].id') = al.id
