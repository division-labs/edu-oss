select
    fiscal_year,
    campus_code,
    fund_type_code,
    ipeds_functional_class,
    is_revenue,
    round(sum(amount_usd), 2) as total_amount_usd
from {{ ref('stg_finance__gl_transactions') }}
group by 1, 2, 3, 4, 5
