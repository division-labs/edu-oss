select
    cast(enrollment_status_code as varchar) as enrollment_status_code,
    cast(counts_as_enrolled as boolean) as counts_as_enrolled,
    cast(counts_in_census as boolean) as counts_in_census,
    cast(is_term_withdrawal as boolean) as is_term_withdrawal
from {{ source('raw_csv', 'enrollment_status_codes') }}
