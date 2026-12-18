select
    true as is_considered_in_decision,
    true as is_superscore_eligible,
    cast(abs(hash(emplid || '-' || test_id || '-' || test_component || '-' || test_dt)) as bigint)
        as test_score_id,
    cast(coalesce(try_cast(emplid as bigint), abs(hash(emplid))) as bigint) as person_id,
    cast(test_id as varchar) as test_type_code,
    cast(
        case when upper(coalesce(test_id, '')) = 'ACT' then 'ACT_STD' else 'SAT_2016' end
        as varchar
    ) as test_scale_version,
    cast(test_dt as date) as test_date,
    cast(score as smallint) as composite_score,
    cast(null as smallint) as subscore_erw,
    cast(null as smallint) as subscore_english,
    cast(null as smallint) as subscore_math,
    cast(null as smallint) as subscore_reading,
    cast(null as smallint) as subscore_science,
    (coalesce(data_src, 'OFF') <> 'SELF') as is_official
from {{ source('raw_peoplesoft', 'ps_stdnt_test_comp') }}
