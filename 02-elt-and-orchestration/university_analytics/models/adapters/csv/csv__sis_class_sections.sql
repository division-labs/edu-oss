select
    cast(term_code as varchar) as term_code,
    cast(crn as varchar) as crn,
    cast(course_id as bigint) as course_id,
    cast(class_campus_code as varchar) as class_campus_code,
    cast(instructional_method_code as varchar) as instructional_method_code,
    cast(component_code as varchar) as component_code,
    cast(session_code as varchar) as session_code,
    cast(combined_section_id as varchar) as combined_section_id,
    coalesce(cast(is_primary_component as boolean), true) as is_primary_component,
    coalesce(cast(is_combined_primary as boolean), true) as is_combined_primary
from {{ source('raw_csv', 'sections') }}
