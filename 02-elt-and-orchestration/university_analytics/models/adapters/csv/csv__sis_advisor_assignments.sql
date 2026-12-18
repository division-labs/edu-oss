select
    cast(person_id as bigint) as person_id,
    cast(career_id as bigint) as career_id,
    cast(term_code as varchar) as term_code,
    cast(advisor_id as bigint) as advisor_id,
    cast(coalesce(advisor_role_code, 'FAC_ADVISOR') as varchar) as advisor_role_code,
    cast(effective_from_date as date) as effective_from_date,
    cast(effective_to_date as date) as effective_to_date,
    coalesce(cast(is_primary as boolean), true) as is_primary
from {{ source('raw_csv', 'advisor_assignments') }}
