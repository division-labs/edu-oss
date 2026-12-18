select
    cast(payment_id as bigint) as payment_id,
    cast(person_id as bigint) as person_id,
    cast(term_code as varchar) as term_code,
    cast(payment_date as date) as payment_date,
    cast(payment_source_code as varchar) as payment_source_code,
    cast(amount_usd as numeric(10, 2)) as amount_usd,
    coalesce(cast(is_third_party_sponsor as boolean), false) as is_third_party_sponsor,
    coalesce(cast(is_bad_debt_writeoff as boolean), false) as is_bad_debt_writeoff
from {{ source('raw_csv', 'student_payments') }}
