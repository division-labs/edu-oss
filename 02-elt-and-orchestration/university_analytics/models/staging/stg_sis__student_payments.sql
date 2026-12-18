select
    payment_id,
    person_id,
    term_code,
    payment_date,
    payment_source_code,
    amount_usd,
    is_third_party_sponsor,
    is_bad_debt_writeoff
from {{ sis_source('sis_student_payments') }}
