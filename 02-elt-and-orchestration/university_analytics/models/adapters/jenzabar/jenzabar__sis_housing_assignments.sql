select
    cast(null as bigint) as person_id,
    cast(null as bigint) as career_id,
    cast(null as varchar) as term_code,
    cast(null as varchar) as hall_code,
    cast(null as varchar) as room_occupancy_type,
    cast(null as varchar) as housing_status_code,
    cast(null as numeric(8, 2)) as billed_housing_rate,
    cast(0.00 as numeric(8, 2)) as prorated_credit_usd,
    cast(null as date) as move_in_date,
    cast(null as date) as move_out_date
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
