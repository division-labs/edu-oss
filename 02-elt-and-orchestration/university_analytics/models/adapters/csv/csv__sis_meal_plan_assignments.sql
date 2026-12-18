select
    cast(person_id as bigint) as person_id,
    cast(term_code as varchar) as term_code,
    cast(meal_plan_code as varchar) as meal_plan_code,
    cast(billed_meal_rate as numeric(8, 2)) as billed_meal_rate,
    cast(coalesce(plan_status_code, 'ACTIVE') as varchar) as plan_status_code
from {{ source('raw_csv', 'meal_plan_assignments') }}
