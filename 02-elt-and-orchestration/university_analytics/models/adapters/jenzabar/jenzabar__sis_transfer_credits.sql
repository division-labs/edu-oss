select
    'TRNS' as credit_source_type_code,
    true as is_applied_to_degree,
    cast(appid as bigint) as transfer_credit_id,
    cast(id_num as bigint) as person_id,
    cast(yr_cde || trm_cde as varchar) as applied_term_code,
    cast(null as varchar) as source_institution_ceeb,
    cast(crs_cde as varchar) as source_course_code,
    cast(null as bigint) as equivalent_course_id,
    cast(coalesce(credit_hrs, 0.00) as numeric(5, 2)) as credits_attempted,
    cast(coalesce(credit_hrs, 0.00) as numeric(5, 2)) as credits_accepted,
    cast(grade_cde as varchar) as transfer_grade,
    cast(id_num as bigint) * 100 + 1 as career_id
from {{ source('raw_jenzabar', 'trans_hist') }}
