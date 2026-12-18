select
    cast(rfrbase_fund_code as varchar) as fund_code,
    'INST_AID' as cost_center_code,
    'GENERAL' as funding_pool_code,
    coalesce(rfrbase_ftyp_code, 'INST') as fund_group_code,
    coalesce(rfrbase_fsrc_code, 'INST') as parent_fund_group_code,
    coalesce(rfrbase_ftyp_code, 'UNRESTRICTED_OP') as gl_fund_type_code,
    coalesce(rfrbase_fsrc_code, 'INST') as fund_source_code,
    coalesce(rfrbase_ftyp_code, 'GRANT') as fund_type_code,
    coalesce(rfrbase_fed_fund_id, 'INST_GRANT') as ipeds_aid_category,
    (rfrbase_fed_fund_id is not null) as is_title_iv,
    (coalesce(rfrbase_ftyp_code, '') in ('NEED', 'PELL')) as is_need_based,
    (coalesce(rfrbase_ftyp_code, '') = 'MERIT') as is_merit_based,
    (coalesce(rfrbase_fed_fund_id, '') = 'PELL') as is_pell_grant
from {{ source('raw_banner', 'rfrbase') }}
