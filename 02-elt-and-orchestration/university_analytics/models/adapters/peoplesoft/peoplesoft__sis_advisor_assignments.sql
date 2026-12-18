select
    true as is_primary,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(abs(hash(emplid || '-' || coalesce(acad_career, 'UG'))) as bigint) as career_id,
    cast(coalesce(strm, '202530') as varchar) as term_code,
    cast(coalesce(try_cast(advisor_id as bigint), abs(hash(advisor_id))) as bigint) as advisor_id,
    cast(coalesce(advisor_role, 'FAC_ADVISOR') as varchar) as advisor_role_code,
    cast(effdt as date) as effective_from_date,
    cast(null as date) as effective_to_date
from {{ source('raw_peoplesoft', 'ps_stdnt_advr_hist') }}
