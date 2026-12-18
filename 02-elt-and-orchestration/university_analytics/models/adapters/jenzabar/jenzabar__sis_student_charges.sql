select
    cast(null as bigint) as charge_id,
    cast(null as bigint) as person_id,
    cast(null as bigint) as career_id,
    cast(null as varchar) as term_code,
    cast(null as smallint) as fiscal_year,
    cast(null as varchar) as charge_code,
    cast('BILLED' as varchar) as charge_status_code,
    cast(null as date) as charge_date,
    cast(0.00 as numeric(10, 2)) as gross_amount,
    cast(0.00 as numeric(10, 2)) as waiver_amount,
    cast(0.00 as numeric(10, 2)) as refund_amount,
    cast(0.00 as numeric(10, 2)) as net_billed_amount,
    true as is_frozen
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
