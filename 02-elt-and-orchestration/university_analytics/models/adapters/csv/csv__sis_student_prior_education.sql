select
    cast(prior_ed_id as bigint) as prior_ed_id,
    cast(person_id as bigint) as person_id,
    cast(institution_ceeb as varchar) as institution_ceeb,
    cast(institution_name as varchar) as institution_name,
    cast(institution_type_code as varchar) as institution_type_code,
    cast(institution_state_code as varchar) as institution_state_code,
    cast(graduation_date as date) as graduation_date,
    cast(prior_gpa as numeric(5, 3)) as prior_gpa,
    cast(coalesce(gpa_scale, 4.00) as numeric(5, 2)) as gpa_scale,
    cast(normalized_gpa_4pt as numeric(4, 3)) as normalized_gpa_4pt,
    cast(class_rank as integer) as class_rank,
    cast(class_size as integer) as class_size,
    cast(degree_earned_code as varchar) as degree_earned_code,
    coalesce(cast(is_weighted_gpa as boolean), false) as is_weighted_gpa
from {{ source('raw_csv', 'student_prior_education') }}
