select
    cast(gl_tx_id as bigint) as gl_tx_id,
    cast(fiscal_year as smallint) as fiscal_year,
    cast(term_code as varchar) as term_code,
    cast(campus_code as varchar) as campus_code,
    cast(fund_type_code as varchar) as fund_type_code,
    cast(ipeds_functional_class as varchar) as ipeds_functional_class,
    cast(natural_account_code as varchar) as natural_account_code,
    cast(amount_usd as numeric(14, 2)) as amount_usd,
    cast(posted_date as date) as posted_date
from {{ source('raw_csv', 'gl_finance_transactions') }}
