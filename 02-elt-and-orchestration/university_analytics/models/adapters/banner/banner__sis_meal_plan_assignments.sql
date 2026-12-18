select
    cast(slrmasg_pidm as bigint) as person_id,
    cast(slrmasg_term_code as varchar) as term_code,
    cast(slrmasg_mrcd_code as varchar) as meal_plan_code,
    cast(2450.00 as numeric(8, 2)) as billed_meal_rate,
    cast(coalesce(slrmasg_mscd_code, 'ACTIVE') as varchar) as plan_status_code
from {{ source('raw_banner', 'slrmasg') }}
