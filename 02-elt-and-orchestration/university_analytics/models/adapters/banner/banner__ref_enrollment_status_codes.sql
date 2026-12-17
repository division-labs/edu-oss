select
    cast(stvests_code as varchar) as enrollment_status_code,
    (cast(stvests_code as varchar) in ('EL', 'ENRL')) as counts_as_enrolled,
    (cast(stvests_code as varchar) in ('EL', 'ENRL')) as counts_in_census,
    (coalesce(stvests_wd_ind, 'N') = 'Y') as is_term_withdrawal
from {{ source('raw_banner', 'stvests') }}
