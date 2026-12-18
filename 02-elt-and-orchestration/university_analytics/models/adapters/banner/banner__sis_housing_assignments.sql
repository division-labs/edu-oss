select
    cast(slrrasg_pidm as bigint) as person_id,
    cast(slrrasg_term_code as varchar) as term_code,
    cast(slrrasg_bldg_code as varchar) as hall_code,
    cast('DOUBLE' as varchar) as room_occupancy_type,
    cast(coalesce(slrrasg_ascd_code, 'CHECKED_IN') as varchar) as housing_status_code,
    cast(3800.00 as numeric(8, 2)) as billed_housing_rate,
    cast(0.00 as numeric(8, 2)) as prorated_credit_usd,
    cast(slrrasg_begin_date as date) as move_in_date,
    cast(slrrasg_end_date as date) as move_out_date,
    cast(slrrasg_pidm as bigint) * 100 + 1 as career_id
from {{ source('raw_banner', 'slrrasg') }}
