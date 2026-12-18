select
    cast(null as bigint) as payment_id,
    cast(null as bigint) as person_id,
    cast(null as varchar) as term_code,
    cast(null as date) as payment_date,
    cast(null as varchar) as payment_source_code,
    cast(0.00 as numeric(10, 2)) as amount_usd,
    false as is_third_party_sponsor,
    false as is_bad_debt_writeoff
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
