select
    false as is_third_party_sponsor,
    false as is_bad_debt_writeoff,
    cast(abs(hash(emplid || '-' || payment_id_nbr)) as bigint) as payment_id,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(strm as varchar) as term_code,
    cast(payment_dt as date) as payment_date,
    cast(coalesce(payment_method, 'OUT_OF_POCKET') as varchar) as payment_source_code,
    cast(payment_amt as numeric(10, 2)) as amount_usd
from {{ source('raw_peoplesoft', 'ps_payment_tbl') }}
