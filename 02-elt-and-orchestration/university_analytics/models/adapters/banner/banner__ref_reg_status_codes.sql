select
    cast(stvrsts_code as varchar) as reg_status_code,
    (coalesce(stvrsts_incl_sect_enrl, 'N') = 'Y') as counts_as_enrolled,
    (coalesce(stvrsts_incl_sect_enrl, 'N') = 'Y') as counts_in_census,
    (coalesce(stvrsts_withdraw_ind, 'N') = 'Y') as counts_as_withdrawal
from {{ source('raw_banner', 'stvrsts') }}
