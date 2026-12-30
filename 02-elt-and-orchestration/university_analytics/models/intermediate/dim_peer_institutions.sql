{{ config(materialized='table', schema='silver') }}

select
    unitid,
    opeid,
    institution_name,
    state_code,
    carnegie_class,
    control_type,
    retention_rate_ft,
    grad_rate_6yr,
    pell_share,
    median_debt,
    median_earnings_10yr,
    avg_net_price,
    in_state_tuition,
    is_carnegie_peer,
    data_vintage
from {{ source('raw_public', 'scorecard_ipeds_peers') }}
