select
    cast(reg_status_code as varchar) as reg_status_code,
    cast(counts_as_enrolled as boolean) as counts_as_enrolled,
    cast(counts_in_census as boolean) as counts_in_census,
    cast(counts_as_withdrawal as boolean) as counts_as_withdrawal
from {{ source('raw_csv', 'reg_status_codes') }}
