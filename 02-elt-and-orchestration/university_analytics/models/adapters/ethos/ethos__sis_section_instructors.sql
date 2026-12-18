select
    'PRIMARY' as instructional_role_code,
    true as is_primary_instructor,
    cast(coalesce(ap.code, json_extract_string(sec.academic_period, '$.id')) as varchar)
        as term_code,
    cast(coalesce(sec.code, sec.number, sec.id) as varchar) as crn,
    cast((hash(json_extract_string(si.instructor, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(coalesce(si.responsibility_percentage, 100.00) as numeric(5, 2))
        as responsibility_pct,
    cast(least(greatest(coalesce(si.work_load, 0.25), 0.01), 1.00) as numeric(4, 2))
        as workload_fte
from {{ source('raw_ethos', 'section_instructors') }} as si
inner join {{ source('raw_ethos', 'sections') }} as sec
    on json_extract_string(si.section, '$.id') = sec.id
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(sec.academic_period, '$.id') = ap.id
