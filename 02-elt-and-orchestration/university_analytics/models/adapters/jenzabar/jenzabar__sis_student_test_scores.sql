select
    true as is_official,
    true as is_considered_in_decision,
    true as is_superscore_eligible,
    cast(abs(hash(id_num || '-' || tst_cde || '-' || tst_dte)) as bigint) as test_score_id,
    cast(id_num as bigint) as person_id,
    cast(tst_cde as varchar) as test_type_code,
    cast(
        case when upper(coalesce(tst_cde, '')) like 'ACT%' then 'ACT_STD' else 'SAT_2016' end
        as varchar
    ) as test_scale_version,
    cast(tst_dte as date) as test_date,
    cast(try_cast(tst_score as smallint) as smallint) as composite_score,
    cast(null as smallint) as subscore_erw,
    cast(null as smallint) as subscore_english,
    cast(null as smallint) as subscore_math,
    cast(null as smallint) as subscore_reading,
    cast(null as smallint) as subscore_science
from {{ source('raw_jenzabar', 'test_scores') }}
