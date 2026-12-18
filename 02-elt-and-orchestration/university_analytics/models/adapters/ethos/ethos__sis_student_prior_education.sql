select
    false as is_weighted_gpa,
    cast((hash(pee.id) & 9223372036854775807) as bigint) as prior_ed_id,
    cast((hash(json_extract_string(pee.person, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(
        coalesce(
            json_extract_string(ei.standardized_codes, '$[0].code'),
            ei.id
        ) as varchar
    ) as institution_ceeb,
    cast(coalesce(ei.title, 'External Institution') as varchar) as institution_name,
    cast(
        case lower(coalesce(ei.type, ''))
            when 'secondaryschool' then 'HIGH_SCHOOL'
            else 'CC_2YR'
        end as varchar
    ) as institution_type_code,
    cast(json_extract_string(ei.addresses, '$[0].region.code') as varchar)
        as institution_state_code,
    cast(try_cast(json_extract_string(pee.graduation_details, '$.graduatedOn') as date) as date)
        as graduation_date,
    cast(try_cast(pee.performance_measure as numeric(5, 3)) as numeric(5, 3)) as prior_gpa,
    cast(4.00 as numeric(5, 2)) as gpa_scale,
    cast(try_cast(pee.performance_measure as numeric(4, 3)) as numeric(4, 3)) as normalized_gpa_4pt,
    cast(pee.class_rank as integer) as class_rank,
    cast(pee.class_size as integer) as class_size,
    cast(null as varchar) as degree_earned_code
from {{ source('raw_ethos', 'person_external_education') }} as pee
left join {{ source('raw_ethos', 'educational_institutions') }} as ei
    on json_extract_string(pee.institution, '$.id') = ei.id
