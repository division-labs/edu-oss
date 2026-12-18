select
    cast(strm as varchar) as term_code,
    cast(class_nbr as varchar) as crn,
    cast(coalesce(try_cast(crse_id as bigint), abs(hash(crse_id))) as bigint) as course_id,
    true as is_primary_component,
    cast(combined_section as varchar) as combined_section_id,
    true as is_combined_primary,
    coalesce(campus, 'CAMP_01') as class_campus_code,
    coalesce(instruction_mode, 'F2F') as instructional_method_code,
    coalesce(ssr_component, 'LEC') as component_code,
    coalesce(session_code, '1') as session_code
from {{ source('raw_peoplesoft', 'ps_class_tbl') }}
