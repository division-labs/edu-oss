select
    person_id,
    career_id,
    stack_id,
    award_term_code,
    degree_seq,
    award_campus_code,
    program_code,
    plan_code,
    ipeds_major_num,
    conferral_date,
    honors_code,
    is_primary_award,
    coalesce(subplan_code, '') as subplan_code
from {{ source('raw_sis', 'sis_degree_completions') }}
