select
    cast((hash(json_extract_string(sca.person, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(
        (
            hash(
                json_extract_string(sca.person, '$.id')
                || '::'
                || coalesce(al.code, 'UG')
            ) & 9223372036854775807
        ) as bigint
    ) as career_id,
    cast(coalesce(sc.code, json_extract_string(sca.cohort, '$.id')) as varchar) as cohort_code,
    cast(
        coalesce(
            json_extract_string(sca.start_administrative_period, '$.id'),
            '202530'
        ) as varchar
    ) as cohort_term_code,
    cast(json_extract_string(sca.end_administrative_period, '$.id') as varchar) as end_term_code,
    (lower(coalesce(sca.participation_status, 'active')) = 'active') as is_active
from {{ source('raw_ethos', 'student_cohort_assignments') }} as sca
left join {{ source('raw_ethos', 'student_cohorts') }} as sc
    on json_extract_string(sca.cohort, '$.id') = sc.id
left join {{ source('raw_ethos', 'academic_levels') }} as al
    on json_extract_string(sca.academic_level, '$.id') = al.id
