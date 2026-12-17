select
    cast(fund_code as varchar) as fund_code,
    cast(fund_group_code as varchar) as fund_group_code,
    cast(parent_fund_group_code as varchar) as parent_fund_group_code,
    cast(gl_fund_type_code as varchar) as gl_fund_type_code,
    cast(cost_center_code as varchar) as cost_center_code,
    cast(funding_pool_code as varchar) as funding_pool_code,
    cast(fund_source_code as varchar) as fund_source_code,
    cast(fund_type_code as varchar) as fund_type_code,
    cast(ipeds_aid_category as varchar) as ipeds_aid_category,
    cast(is_title_iv as boolean) as is_title_iv,
    cast(is_need_based as boolean) as is_need_based,
    cast(is_merit_based as boolean) as is_merit_based,
    cast(is_pell_grant as boolean) as is_pell_grant
from {{ source('raw_csv', 'aid_fund_codes') }}
