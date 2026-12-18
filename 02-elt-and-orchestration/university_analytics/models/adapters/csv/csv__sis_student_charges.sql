select
    cast(charge_id as bigint) as charge_id,
    cast(person_id as bigint) as person_id,
    cast(career_id as bigint) as career_id,
    cast(term_code as varchar) as term_code,
    cast(fiscal_year as smallint) as fiscal_year,
    cast(charge_code as varchar) as charge_code,
    cast(coalesce(charge_status_code, 'BILLED') as varchar) as charge_status_code,
    cast(charge_date as date) as charge_date,
    cast(gross_amount as numeric(10, 2)) as gross_amount,
    cast(coalesce(waiver_amount, 0.00) as numeric(10, 2)) as waiver_amount,
    cast(coalesce(refund_amount, 0.00) as numeric(10, 2)) as refund_amount,
    cast(net_billed_amount as numeric(10, 2)) as net_billed_amount,
    coalesce(cast(is_frozen as boolean), true) as is_frozen
from {{ source('raw_csv', 'student_charges') }}
