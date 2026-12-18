select
    'PRIMARY' as instructional_role_code,
    cast(sirasgn_term_code as varchar) as term_code,
    cast(sirasgn_crn as varchar) as crn,
    cast(sirasgn_pidm as bigint) as person_id,
    cast(coalesce(sirasgn_percent_response, 100.00) as numeric(5, 2)) as responsibility_pct,
    cast(least(greatest(coalesce(sirasgn_workload_incr, 0.25), 0.01), 1.00) as numeric(4, 2))
        as workload_fte,
    (coalesce(sirasgn_primary_ind, 'Y') = 'Y') as is_primary_instructor
from {{ source('raw_banner', 'sirasgn') }}
