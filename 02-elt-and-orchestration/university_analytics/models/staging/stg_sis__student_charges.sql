select
    c.charge_id,
    c.person_id,
    c.career_id,
    c.term_code,
    c.fiscal_year,
    c.charge_code,
    cc.charge_category,
    cc.gl_account_code,
    cc.is_tuition_revenue,
    cc.is_auxiliary_revenue,
    cc.is_mandatory_fee,
    c.charge_status_code,
    c.charge_date,
    c.gross_amount,
    c.waiver_amount,
    c.refund_amount,
    c.net_billed_amount,
    c.is_frozen
from {{ sis_source('sis_student_charges') }} as c
left join {{ ref('seed_charge_codes') }} as cc
    on c.charge_code = cc.charge_code
