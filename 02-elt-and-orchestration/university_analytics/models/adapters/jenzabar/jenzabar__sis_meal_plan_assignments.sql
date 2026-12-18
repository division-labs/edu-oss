select
    cast(null as bigint) as person_id,
    cast(null as varchar) as term_code,
    cast(null as varchar) as meal_plan_code,
    cast(null as numeric(8, 2)) as billed_meal_rate,
    cast(null as varchar) as plan_status_code
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
