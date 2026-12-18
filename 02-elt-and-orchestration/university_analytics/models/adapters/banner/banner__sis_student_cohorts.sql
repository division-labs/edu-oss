select
    cast(sgrchrt_pidm as bigint) as person_id,
    cast(sgrchrt_chrt_code as varchar) as cohort_code,
    cast(sgrchrt_term_code_eff as varchar) as cohort_term_code,
    cast(null as varchar) as end_term_code,
    cast(sgrchrt_pidm as bigint) * 100 + 1 as career_id,
    (coalesce(sgrchrt_active_ind, 'Y') = 'Y') as is_active
from {{ source('raw_banner', 'sgrchrt') }}
