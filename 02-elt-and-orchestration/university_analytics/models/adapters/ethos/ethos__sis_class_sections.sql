select
    cast(coalesce(ap.code, json_extract_string(sec.academic_period, '$.id')) as varchar)
        as term_code,
    cast(coalesce(sec.code, sec.number, sec.id) as varchar) as crn,
    cast(
        (hash(json_extract_string(sec.course, '$.id')) & 9223372036854775807) as bigint
    ) as course_id,
    cast(coalesce(st.code, 'CAMP_01') as varchar) as class_campus_code,
    cast(coalesce(im.abbreviation, 'F2F') as varchar) as instructional_method_code,
    cast('LEC' as varchar) as component_code,
    cast('1' as varchar) as session_code,
    cast(null as varchar) as combined_section_id,
    true as is_primary_component,
    true as is_combined_primary
from {{ source('raw_ethos', 'sections') }} as sec
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(sec.academic_period, '$.id') = ap.id
left join {{ source('raw_ethos', 'sites') }} as st
    on json_extract_string(sec.site, '$.id') = st.id
left join {{ source('raw_ethos', 'instructional_methods') }} as im
    on
        json_extract_string(sec.instructional_method_details, '$[0].instructionalMethod.id')
        = im.id
