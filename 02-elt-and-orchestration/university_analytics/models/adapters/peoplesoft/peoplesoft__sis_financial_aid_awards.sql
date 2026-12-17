select
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(aid_year as varchar) as aid_year,
    cast(item_type as varchar) as fund_code,
    cast(null as integer) as sai_index,
    cast(null as numeric(10, 2)) as cost_of_attendance,
    cast(coalesce(offer_amount, 0.0) as numeric(10, 2)) as offered_amount,
    cast(coalesce(accept_amount, 0.0) as numeric(10, 2)) as accepted_amount,
    cast(coalesce(disbursed_amount, 0.0) as numeric(10, 2)) as disbursed_amount,
    cast(0.0 as numeric(10, 2)) as cancelled_amount,
    cast(lastupddttm as date) as offer_date,
    cast(lastupddttm as date) as disbursement_date,
    true as is_frozen,
    coalesce(award_status, 'ACPT') as aid_status_code
from {{ source('raw_peoplesoft', 'ps_stdnt_awards') }}
