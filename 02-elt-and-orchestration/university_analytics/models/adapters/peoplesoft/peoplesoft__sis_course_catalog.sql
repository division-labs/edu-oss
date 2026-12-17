with latest as (
    select
        *,
        row_number() over (partition by crse_id order by effdt desc) as rn
    from {{ source('raw_peoplesoft', 'ps_crse_catalog') }}
)

select
    cast(coalesce(try_cast(crse_id as bigint), abs(hash(crse_id))) as bigint) as course_id,
    cast(subject as varchar) as subject_code,
    cast(catalog_nbr as varchar) as course_number,
    cast(descr as varchar) as course_title,
    'UG' as course_level_code,
    false as is_gen_ed,
    coalesce(acad_group, 'ARTS') as college_code,
    coalesce(acad_org, subject) as dept_code,
    coalesce(cip_code, '24.0101') as cip_code_6,
    (cast(coalesce(try_cast(left(trim(catalog_nbr), 3) as integer), 100) as integer) < 200)
        as is_gateway_course,
    (cast(coalesce(try_cast(left(trim(catalog_nbr), 3) as integer), 100) as integer) < 100)
        as is_developmental
from latest
where rn = 1
