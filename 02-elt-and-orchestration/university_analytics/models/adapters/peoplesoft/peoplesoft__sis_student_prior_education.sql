select
    false as is_weighted_gpa,
    cast(abs(hash(emplid || '-' || ext_org_id || '-' || ext_data_nbr)) as bigint) as prior_ed_id,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(ext_org_id as varchar) as institution_ceeb,
    cast('External Institution' as varchar) as institution_name,
    cast(
        case when upper(coalesce(ext_acad_level, '')) = 'HS' then 'HIGH_SCHOOL' else 'CC_2YR' end
        as varchar
    ) as institution_type_code,
    cast(null as varchar) as institution_state_code,
    cast(null as date) as graduation_date,
    cast(ext_gpa as numeric(5, 3)) as prior_gpa,
    cast(4.00 as numeric(5, 2)) as gpa_scale,
    cast(ext_gpa as numeric(4, 3)) as normalized_gpa_4pt,
    cast(class_rank as integer) as class_rank,
    cast(class_size as integer) as class_size,
    cast(null as varchar) as degree_earned_code
from {{ source('raw_peoplesoft', 'ps_ext_acad_data') }}
