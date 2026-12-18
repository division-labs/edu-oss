select
    cast(code as varchar) as reg_status_code,
    (
        lower(coalesce(status, '')) = 'registered'
        or lower(coalesce(headcount_status, '')) = 'include'
    ) as counts_as_enrolled,
    (
        lower(coalesce(headcount_status, '')) = 'include'
        or lower(coalesce(status, '')) = 'registered'
    ) as counts_in_census,
    (
        lower(coalesce(status, '')) = 'withdrawn'
        or upper(coalesce(code, '')) like 'W%'
    ) as counts_as_withdrawal
from {{ source('raw_ethos', 'section_registration_statuses') }}
