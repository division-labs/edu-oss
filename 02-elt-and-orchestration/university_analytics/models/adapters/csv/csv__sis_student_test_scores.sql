select
    cast(test_score_id as bigint) as test_score_id,
    cast(person_id as bigint) as person_id,
    cast(test_type_code as varchar) as test_type_code,
    cast(coalesce(test_scale_version, 'SAT_2016') as varchar) as test_scale_version,
    cast(test_date as date) as test_date,
    cast(composite_score as smallint) as composite_score,
    cast(subscore_erw as smallint) as subscore_erw,
    cast(subscore_english as smallint) as subscore_english,
    cast(subscore_math as smallint) as subscore_math,
    cast(subscore_reading as smallint) as subscore_reading,
    cast(subscore_science as smallint) as subscore_science,
    coalesce(cast(is_official as boolean), true) as is_official,
    coalesce(cast(is_considered_in_decision as boolean), true) as is_considered_in_decision,
    coalesce(cast(is_superscore_eligible as boolean), true) as is_superscore_eligible
from {{ source('raw_csv', 'student_test_scores') }}
