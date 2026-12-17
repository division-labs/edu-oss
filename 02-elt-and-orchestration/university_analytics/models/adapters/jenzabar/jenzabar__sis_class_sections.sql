select
    cast(crs_cde as varchar) as crn,
    cast(abs(hash(crs_cde)) as bigint) as course_id,
    'LEC' as component_code,
    true as is_primary_component,
    '1' as session_code,
    cast(null as varchar) as combined_section_id,
    true as is_combined_primary,
    cast(yr_cde as varchar) || cast(trm_cde as varchar) as term_code,
    coalesce(loc_cde, 'CAMP_01') as class_campus_code,
    coalesce(instruction_method, 'F2F') as instructional_method_code
from {{ source('raw_jenzabar', 'section_master') }}
