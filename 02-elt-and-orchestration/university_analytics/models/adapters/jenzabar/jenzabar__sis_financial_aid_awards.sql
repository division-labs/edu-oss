select
    cast(id_num as bigint) as person_id,
    cast(award_yr as varchar) as aid_year,
    cast(fund_cde as varchar) as fund_code,
    cast(null as integer) as sai_index,
    cast(null as numeric(10, 2)) as cost_of_attendance,
    cast(coalesce(offer_amt, 0.0) as numeric(10, 2)) as offered_amount,
    cast(coalesce(accept_amt, 0.0) as numeric(10, 2)) as accepted_amount,
    cast(coalesce(disb_amt, 0.0) as numeric(10, 2)) as disbursed_amount,
    cast(0.0 as numeric(10, 2)) as cancelled_amount,
    cast(user_dttm as date) as offer_date,
    cast(user_dttm as date) as disbursement_date,
    true as is_frozen,
    coalesce(award_status, 'ACPT') as aid_status_code
from {{ source('raw_jenzabar', 'pf_award_mast') }}
