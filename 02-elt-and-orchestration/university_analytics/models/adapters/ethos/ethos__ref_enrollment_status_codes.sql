select
    cast(code as varchar) as enrollment_status_code,
    upper(coalesce(code, '')) not in ('WD', 'WDRL', 'DR', 'DROP', 'IN')
        as counts_as_enrolled,
    upper(coalesce(code, '')) not in ('WD', 'WDRL', 'DR', 'DROP', 'IN')
        as counts_in_census,
    (upper(coalesce(code, '')) in ('WD', 'WDRL')) as is_term_withdrawal
from {{ source('raw_ethos', 'academic_period_enrollment_statuses') }}
