select
    cast(abs(hash(crs_cde)) as bigint) as course_id,
    cast(split_part(trim(crs_cde), ' ', 1) as varchar) as subject_code,
    cast(coalesce(nullif(split_part(trim(crs_cde), ' ', 2), ''), crs_cde) as varchar)
        as course_number,
    cast(crs_title as varchar) as course_title,
    false as is_gateway_course,
    false as is_gen_ed,
    false as is_developmental,
    coalesce(school_cde, 'ARTS') as college_code,
    coalesce(div_cde, 'UG') as dept_code,
    coalesce(div_cde, 'UG') as course_level_code,
    coalesce(cip_cde, '24.0101') as cip_code_6
from {{ source('raw_jenzabar', 'catalog_master') }}
