select
    false as is_third_party_sponsor,
    false as is_bad_debt_writeoff,
    cast((hash(sp.id) & 9223372036854775807) as bigint) as payment_id,
    cast((hash(json_extract_string(sp.student, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(coalesce(ap.code, '202530') as varchar) as term_code,
    cast(try_cast(sp.paid_on as date) as date) as payment_date,
    cast(coalesce(upper(sp.payment_type), 'OUT_OF_POCKET') as varchar) as payment_source_code,
    cast(coalesce(try_cast(json_extract_string(sp.amount, '$.value') as numeric(10, 2)), 0.00) as numeric(10, 2))
        as amount_usd
from {{ source('raw_ethos', 'student_payments') }} as sp
left join {{ source('raw_ethos', 'academic_periods') }} as ap
    on json_extract_string(sp.academic_period, '$.id') = ap.id
