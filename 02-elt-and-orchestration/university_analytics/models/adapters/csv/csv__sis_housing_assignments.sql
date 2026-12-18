select
    cast(person_id as bigint) as person_id,
    cast(career_id as bigint) as career_id,
    cast(term_code as varchar) as term_code,
    cast(hall_code as varchar) as hall_code,
    cast(room_occupancy_type as varchar) as room_occupancy_type,
    cast(housing_status_code as varchar) as housing_status_code,
    cast(billed_housing_rate as numeric(8, 2)) as billed_housing_rate,
    cast(coalesce(prorated_credit_usd, 0.00) as numeric(8, 2)) as prorated_credit_usd,
    cast(move_in_date as date) as move_in_date,
    cast(move_out_date as date) as move_out_date
from {{ source('raw_csv', 'housing_assignments') }}
