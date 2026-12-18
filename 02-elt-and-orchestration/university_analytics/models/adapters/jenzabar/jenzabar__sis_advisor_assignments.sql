select
    cast(id_num as bigint) as person_id,
    cast('202530' as varchar) as term_code,
    cast(advisor_id as bigint) as advisor_id,
    cast(coalesce(adv_req_cde, 'FAC_ADVISOR') as varchar) as advisor_role_code,
    cast(user_dttm as date) as effective_from_date,
    cast(null as date) as effective_to_date,
    cast(id_num as bigint) * 100 + 1 as career_id,
    (coalesce(primary_adv, 'Y') = 'Y') as is_primary
from {{ source('raw_jenzabar', 'advisor_stud_table') }}
