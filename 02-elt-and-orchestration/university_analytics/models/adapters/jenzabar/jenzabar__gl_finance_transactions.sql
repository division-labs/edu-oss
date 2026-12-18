select
    cast(null as bigint) as gl_tx_id,
    cast(null as smallint) as fiscal_year,
    cast(null as varchar) as term_code,
    cast(null as varchar) as campus_code,
    cast(null as varchar) as fund_type_code,
    cast(null as varchar) as ipeds_functional_class,
    cast(null as varchar) as natural_account_code,
    cast(null as numeric(14, 2)) as amount_usd,
    cast(null as date) as posted_date
from {{ source('raw_jenzabar', 'year_term_table') }}
where 1 = 0
