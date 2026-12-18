select
    true as blocks_registration,
    false as blocks_transcript,
    cast(abs(hash(emplid || '-' || srvc_ind_cd || '-' || srvc_ind_dttm)) as bigint) as hold_id,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(coalesce(srvc_ind_act_term, '202530') as varchar) as term_code,
    cast(srvc_ind_cd as varchar) as hold_type_code,
    cast(
        case
            when amount is not null and amount > 0 then 'FINANCIAL'
            else 'ADVISING'
        end as varchar
    ) as hold_category,
    cast(amount as numeric(10, 2)) as amount_owed_usd,
    cast(srvc_ind_dttm as timestamp) as placed_at,
    cast(null as timestamp) as released_at,
    cast(srvc_ind_reason as varchar) as release_reason_code
from {{ source('raw_peoplesoft', 'ps_srvc_ind_data') }}
