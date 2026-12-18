select
    cast(sgradvr_pidm as bigint) as person_id,
    cast(sgradvr_term_code_eff as varchar) as term_code,
    cast(sgradvr_advr_pidm as bigint) as advisor_id,
    cast(coalesce(sgradvr_advr_code, 'FAC_ADVISOR') as varchar) as advisor_role_code,
    cast(sgradvr_activity_date as date) as effective_from_date,
    cast(null as date) as effective_to_date,
    cast(sgradvr_pidm as bigint) * 100 + 1 as career_id,
    (coalesce(sgradvr_prim_ind, 'Y') = 'Y') as is_primary
from {{ source('raw_banner', 'sgradvr') }}
