select
    cast(null as bigint) as prior_ed_id,
    cast(null as bigint) as person_id,
    cast(null as varchar) as institution_ceeb,
    cast(null as varchar) as institution_name,
    cast(null as varchar) as institution_type_code,
    cast(null as varchar) as institution_state_code,
    cast(null as date) as graduation_date,
    cast(null as numeric(5, 3)) as prior_gpa,
    cast(4.00 as numeric(5, 2)) as gpa_scale,
    false as is_weighted_gpa,
    cast(null as numeric(4, 3)) as normalized_gpa_4pt,
    cast(null as integer) as class_rank,
    cast(null as integer) as class_size,
    cast(null as varchar) as degree_earned_code
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
