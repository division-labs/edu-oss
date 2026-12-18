select
    gl_tx_id,
    fiscal_year,
    term_code,
    campus_code,
    fund_type_code,
    ipeds_functional_class,
    natural_account_code,
    amount_usd,
    posted_date,
    (ipeds_functional_class like 'REV_%') as is_revenue
from {{ sis_source('gl_finance_transactions') }}
