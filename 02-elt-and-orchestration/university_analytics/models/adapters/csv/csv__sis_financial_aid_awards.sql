select
    cast(person_id as bigint) as person_id,
    cast(aid_year as varchar) as aid_year,
    cast(fund_code as varchar) as fund_code,
    cast(sai_index as integer) as sai_index,
    cast(cost_of_attendance as numeric(10, 2)) as cost_of_attendance,
    cast(offered_amount as numeric(10, 2)) as offered_amount,
    cast(accepted_amount as numeric(10, 2)) as accepted_amount,
    cast(disbursed_amount as numeric(10, 2)) as disbursed_amount,
    cast(coalesce(cancelled_amount, 0.0) as numeric(10, 2)) as cancelled_amount,
    cast(offer_date as date) as offer_date,
    cast(disbursement_date as date) as disbursement_date,
    cast(aid_status_code as varchar) as aid_status_code,
    coalesce(cast(is_frozen as boolean), true) as is_frozen
from {{ source('raw_csv', 'financial_aid') }}
