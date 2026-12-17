select
    cast(career_id as bigint) as career_id,
    cast(person_id as bigint) as person_id,
    cast(career_code as varchar) as career_code,
    cast(coalesce(career_seq, 1) as smallint) as career_seq,
    cast(student_campus_code as varchar) as student_campus_code,
    cast(admit_term_code as varchar) as admit_term_code,
    cast(admit_type_code as varchar) as admit_type_code,
    cast(completed_term_code as varchar) as completed_term_code,
    cast(cum_gpa as numeric(4, 3)) as cum_gpa,
    cast(coalesce(cum_earned_credits, 0.0) as numeric(6, 2)) as cum_earned_credits,
    'CSV' as source_system_code,
    'CSV' as source_user_id,
    'CSV' as created_by,
    'CSV' as updated_by,
    coalesce(cast(career_status_code as varchar), 'ACTV') as career_status_code,
    current_timestamp as created_at,
    current_timestamp as updated_at
from {{ source('raw_csv', 'careers') }}
