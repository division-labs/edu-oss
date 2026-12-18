with item_types as (
    select
        *,
        row_number() over (partition by setid, item_type order by effdt desc) as rn
    from {{ source('raw_peoplesoft', 'ps_item_type_tbl') }}
)

select
    'BILLED' as charge_status_code,
    true as is_frozen,
    cast(abs(hash(sf.emplid || '-' || sf.item_nbr)) as bigint) as charge_id,
    cast(coalesce(try_cast(sf.emplid as bigint), abs(hash(sf.emplid))) as bigint) as person_id,
    cast(abs(hash(sf.emplid || '-' || coalesce(sf.acad_career, 'UG'))) as bigint) as career_id,
    cast(sf.strm as varchar) as term_code,
    cast(coalesce(try_cast(left(sf.strm, 4) as smallint), 2025) + 1 as smallint) as fiscal_year,
    cast(sf.item_type as varchar) as charge_code,
    cast(sf.item_effective_dt as date) as charge_date,
    cast(sf.item_amt as numeric(10, 2)) as gross_amount,
    cast(0.00 as numeric(10, 2)) as waiver_amount,
    cast(0.00 as numeric(10, 2)) as refund_amount,
    cast(sf.item_amt as numeric(10, 2)) as net_billed_amount
from {{ source('raw_peoplesoft', 'ps_item_sf') }} as sf
left join item_types as it
    on sf.item_type = it.item_type and it.rn = 1
where coalesce(upper(it.item_type_cd), 'C') = 'C'
