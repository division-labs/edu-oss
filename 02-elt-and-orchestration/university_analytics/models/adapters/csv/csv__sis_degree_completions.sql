select
    cast(person_id as bigint) as person_id,
    cast(career_id as bigint) as career_id,
    cast(stack_id as bigint) as stack_id,
    cast(award_term_code as varchar) as award_term_code,
    cast(coalesce(degree_seq, 1) as smallint) as degree_seq,
    cast(award_campus_code as varchar) as award_campus_code,
    cast(program_code as varchar) as program_code,
    cast(plan_code as varchar) as plan_code,
    cast(subplan_code as varchar) as subplan_code,
    cast(coalesce(ipeds_major_num, 1) as smallint) as ipeds_major_num,
    cast(conferral_date as date) as conferral_date,
    cast(honors_code as varchar) as honors_code,
    coalesce(cast(is_primary_award as boolean), true) as is_primary_award
from {{ source('raw_csv', 'completions') }}
