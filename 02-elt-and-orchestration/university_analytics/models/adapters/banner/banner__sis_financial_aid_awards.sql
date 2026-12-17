select
    cast(rprawrd_pidm as bigint) as person_id,
    cast(rprawrd_aidy_code as varchar) as aid_year,
    cast(rprawrd_fund_code as varchar) as fund_code,
    cast(null as integer) as sai_index,
    cast(null as numeric(10, 2)) as cost_of_attendance,
    cast(coalesce(rprawrd_offer_amt, 0.0) as numeric(10, 2)) as offered_amount,
    cast(coalesce(rprawrd_accept_amt, 0.0) as numeric(10, 2)) as accepted_amount,
    cast(coalesce(rprawrd_paid_amt, 0.0) as numeric(10, 2)) as disbursed_amount,
    cast(0.0 as numeric(10, 2)) as cancelled_amount,
    cast(rprawrd_offer_date as date) as offer_date,
    cast(rprawrd_paid_date as date) as disbursement_date,
    true as is_frozen,
    coalesce(rprawrd_awst_code, 'ACPT') as aid_status_code
from {{ source('raw_banner', 'rprawrd') }}
