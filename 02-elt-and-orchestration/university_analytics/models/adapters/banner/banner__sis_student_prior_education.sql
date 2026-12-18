select
    'HIGH_SCHOOL' as institution_type_code,
    false as is_weighted_gpa,
    cast(abs(hash(sorhsch_pidm || '-' || sorhsch_sbgi_code)) as bigint) as prior_ed_id,
    cast(sorhsch_pidm as bigint) as person_id,
    cast(sorhsch_sbgi_code as varchar) as institution_ceeb,
    cast('High School' as varchar) as institution_name,
    cast(null as varchar) as institution_state_code,
    cast(sorhsch_graduation_date as date) as graduation_date,
    cast(sorhsch_gpa as numeric(5, 3)) as prior_gpa,
    cast(4.00 as numeric(5, 2)) as gpa_scale,
    cast(sorhsch_gpa as numeric(4, 3)) as normalized_gpa_4pt,
    cast(sorhsch_class_rank as integer) as class_rank,
    cast(sorhsch_class_size as integer) as class_size,
    cast('HS_DIP' as varchar) as degree_earned_code
from {{ source('raw_banner', 'sorhsch') }}
