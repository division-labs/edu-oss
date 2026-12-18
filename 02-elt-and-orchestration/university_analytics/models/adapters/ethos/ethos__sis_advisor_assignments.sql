select
    'FAC_ADVISOR' as advisor_role_code,
    cast((hash(json_extract_string(sar.student, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast((hash(json_extract_string(sar.student, '$.id') || '::UG') & 9223372036854775807) as bigint)
        as career_id,
    cast(coalesce(ap.code, '202530') as varchar) as term_code,
    cast((hash(json_extract_string(sar.advisor, '$.id')) & 9223372036854775807) as bigint)
        as advisor_id,
    cast(try_cast(sar.start_on as date) as date) as effective_from_date,
    cast(try_cast(sar.end_on as date) as date) as effective_to_date,
    (lower(coalesce(sar.assigned_priority, 'primary')) = 'primary') as is_primary
from {{ source('raw_ethos', 'student_advisor_relationships') }} as sar
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(sar.start_academic_period, '$.id') = ap.id
