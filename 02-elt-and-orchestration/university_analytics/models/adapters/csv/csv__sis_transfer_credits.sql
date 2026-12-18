select
    cast(transfer_credit_id as bigint) as transfer_credit_id,
    cast(person_id as bigint) as person_id,
    cast(career_id as bigint) as career_id,
    cast(applied_term_code as varchar) as applied_term_code,
    cast(coalesce(credit_source_type_code, 'TRNS') as varchar) as credit_source_type_code,
    cast(source_institution_ceeb as varchar) as source_institution_ceeb,
    cast(source_course_code as varchar) as source_course_code,
    cast(equivalent_course_id as bigint) as equivalent_course_id,
    cast(coalesce(credits_attempted, 0.00) as numeric(5, 2)) as credits_attempted,
    cast(coalesce(credits_accepted, 0.00) as numeric(5, 2)) as credits_accepted,
    cast(transfer_grade as varchar) as transfer_grade,
    coalesce(cast(is_applied_to_degree as boolean), true) as is_applied_to_degree
from {{ source('raw_csv', 'transfer_credits') }}
