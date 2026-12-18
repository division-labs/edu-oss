select
    cast(null as bigint) as person_id,
    cast(null as bigint) as career_id,
    cast(null as varchar) as cohort_code,
    cast(null as varchar) as cohort_term_code,
    cast(null as varchar) as end_term_code,
    true as is_active
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
