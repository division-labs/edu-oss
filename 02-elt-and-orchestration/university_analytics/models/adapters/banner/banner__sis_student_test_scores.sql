select
    true as is_official,
    true as is_considered_in_decision,
    true as is_superscore_eligible,
    cast(abs(hash(sortest_pidm || '-' || sortest_tesc_code || '-' || sortest_test_date)) as bigint)
        as test_score_id,
    cast(sortest_pidm as bigint) as person_id,
    cast(sortest_tesc_code as varchar) as test_type_code,
    cast(
        case
            when upper(coalesce(sortest_tesc_code, '')) like 'ACT%' then 'ACT_STD'
            else 'SAT_2016'
        end as varchar
    ) as test_scale_version,
    cast(sortest_test_date as date) as test_date,
    cast(try_cast(sortest_test_score as smallint) as smallint) as composite_score,
    cast(null as smallint) as subscore_erw,
    cast(null as smallint) as subscore_english,
    cast(null as smallint) as subscore_math,
    cast(null as smallint) as subscore_reading,
    cast(null as smallint) as subscore_science
from {{ source('raw_banner', 'sortest') }}
