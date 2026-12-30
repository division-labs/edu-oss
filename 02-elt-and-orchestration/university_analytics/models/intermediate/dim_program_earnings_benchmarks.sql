{{ config(materialized='table', schema='silver') }}

select
    unitid,
    cip_code_6,
    credential_level,
    credential_desc,
    median_earnings_4yr,
    median_debt,
    completions_count,
    data_vintage,
    round(
        case
            when median_earnings_4yr > 0
                then cast(median_debt as double) / cast(median_earnings_4yr as double)
        end,
        4
    ) as debt_to_earnings_ratio
from {{ source('raw_public', 'scorecard_program_outcomes') }}
