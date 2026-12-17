select
    cast(course_id as bigint) as course_id,
    cast(subject_code as varchar) as subject_code,
    cast(course_number as varchar) as course_number,
    cast(course_title as varchar) as course_title,
    cast(college_code as varchar) as college_code,
    cast(dept_code as varchar) as dept_code,
    cast(course_level_code as varchar) as course_level_code,
    cast(cip_code_6 as varchar) as cip_code_6,
    coalesce(cast(is_gateway_course as boolean), false) as is_gateway_course,
    coalesce(cast(is_gen_ed as boolean), false) as is_gen_ed,
    coalesce(cast(is_developmental as boolean), false) as is_developmental
from {{ source('raw_csv', 'courses') }}
