select
    cast(fund_cde as varchar) as fund_code,
    'INST_AID' as cost_center_code,
    'GENERAL' as funding_pool_code,
    coalesce(fund_type, 'INST') as fund_group_code,
    coalesce(fund_source, 'INST') as parent_fund_group_code,
    coalesce(fund_type, 'UNRESTRICTED_OP') as gl_fund_type_code,
    coalesce(fund_source, 'INST') as fund_source_code,
    coalesce(fund_type, 'GRANT') as fund_type_code,
    case when coalesce(pell_flag, 'N') = 'Y' then 'PELL' else 'INST_GRANT' end
        as ipeds_aid_category,
    (coalesce(title_iv_flag, 'N') = 'Y') as is_title_iv,
    (coalesce(need_based_flag, 'N') = 'Y') as is_need_based,
    (coalesce(need_based_flag, 'N') = 'N' and coalesce(fund_source, '') = 'I') as is_merit_based,
    (coalesce(pell_flag, 'N') = 'Y') as is_pell_grant
from {{ source('raw_jenzabar', 'pf_fund_def') }}
