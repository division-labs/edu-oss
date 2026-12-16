select
    fa.person_id,
    fa.aid_year,
    fa.fund_code,
    fc.fund_group_code,
    fc.parent_fund_group_code,
    fc.gl_fund_type_code,
    fc.cost_center_code,
    fc.funding_pool_code,
    fc.fund_source_code,
    fc.fund_type_code,
    fc.ipeds_aid_category,
    fc.is_title_iv,
    fc.is_need_based,
    fc.is_merit_based,
    fc.is_pell_grant,
    fa.sai_index,
    fa.cost_of_attendance,
    fa.offered_amount,
    fa.accepted_amount,
    fa.disbursed_amount,
    fa.cancelled_amount,
    fa.offer_date,
    fa.disbursement_date,
    fa.aid_status_code,
    fa.is_frozen
from {{ source('raw_sis', 'sis_financial_aid_awards') }} as fa
inner join {{ source('raw_sis', 'ref_aid_fund_codes') }} as fc
    on fa.fund_code = fc.fund_code
