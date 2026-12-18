select
    cast(code as varchar) as fund_code,
    cast(coalesce(aid_type, 'OTHER') as varchar) as fund_group_code,
    cast(coalesce(source, 'OTHER') as varchar) as parent_fund_group_code,
    cast(coalesce(aid_type, 'GRANT') as varchar) as gl_fund_type_code,
    cast('FA_OFFICE' as varchar) as cost_center_code,
    cast(coalesce(source, 'OTHER') as varchar) as funding_pool_code,
    cast(
        case lower(coalesce(source, ''))
            when 'federal' then 'FED'
            when 'state' then 'STATE'
            when 'institutional' then 'INST'
            else 'EXT'
        end as varchar
    ) as fund_source_code,
    cast(
        case lower(coalesce(aid_type, ''))
            when 'grant' then 'GRANT'
            when 'scholarship' then 'SCHOL'
            when 'loan' then 'LOAN'
            when 'work' then 'WORK'
            else 'OTHER'
        end as varchar
    ) as fund_type_code,
    cast(
        case
            when upper(coalesce(code, '')) like '%PELL%' then 'PELL'
            when
                lower(coalesce(source, '')) = 'federal'
                and lower(coalesce(aid_type, '')) = 'grant'
                then 'FED_GRANT'
            when lower(coalesce(source, '')) = 'state' then 'STATE_GRANT'
            when lower(coalesce(source, '')) = 'institutional' then 'INST_GRANT'
            when lower(coalesce(aid_type, '')) = 'loan' then 'LOAN'
            else 'OTHER'
        end as varchar
    ) as ipeds_aid_category,
    (lower(coalesce(source, '')) = 'federal') as is_title_iv,
    (
        lower(coalesce(aid_type, '')) = 'grant'
        or upper(coalesce(code, '')) like '%PELL%'
        or upper(coalesce(code, '')) like '%NEED%'
    ) as is_need_based,
    (
        lower(coalesce(aid_type, '')) = 'scholarship'
        and upper(coalesce(code, '')) not like '%NEED%'
    ) as is_merit_based,
    (upper(coalesce(code, '')) like '%PELL%') as is_pell_grant
from {{ source('raw_ethos', 'financial_aid_funds') }}
