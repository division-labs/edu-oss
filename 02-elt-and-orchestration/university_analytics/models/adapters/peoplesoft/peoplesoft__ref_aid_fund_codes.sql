with latest as (
    select
        *,
        row_number() over (partition by item_type, aid_year order by effdt desc) as rn
    from {{ source('raw_peoplesoft', 'ps_item_type_fa') }}
)

select
    cast(item_type as varchar) as fund_code,
    'INST_AID' as cost_center_code,
    'GENERAL' as funding_pool_code,
    coalesce(fin_aid_type, 'INST') as fund_group_code,
    coalesce(fa_source, 'INST') as parent_fund_group_code,
    coalesce(fin_aid_type, 'UNRESTRICTED_OP') as gl_fund_type_code,
    coalesce(fa_source, 'INST') as fund_source_code,
    coalesce(fin_aid_type, 'G') as fund_type_code,
    coalesce(federal_id, 'INST_GRANT') as ipeds_aid_category,
    (coalesce(title_iv, 'N') = 'Y') as is_title_iv,
    (coalesce(need_based, 'N') = 'Y') as is_need_based,
    (coalesce(need_based, 'N') = 'N' and coalesce(fa_source, '') = 'I') as is_merit_based,
    (coalesce(federal_id, '') = 'PELL') as is_pell_grant
from latest
where rn = 1
