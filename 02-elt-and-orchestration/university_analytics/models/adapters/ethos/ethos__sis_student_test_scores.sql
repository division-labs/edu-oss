select
    true as is_official,
    true as is_considered_in_decision,
    true as is_superscore_eligible,
    cast((hash(saa.id) & 9223372036854775807) as bigint) as test_score_id,
    cast((hash(json_extract_string(saa.student, '$.id')) & 9223372036854775807) as bigint)
        as person_id,
    cast(coalesce(aa.code, 'SAT') as varchar) as test_type_code,
    cast(
        case
            when upper(coalesce(aa.code, '')) = 'ACT' then 'ACT_STD'
            else 'SAT_2016'
        end as varchar
    ) as test_scale_version,
    cast(try_cast(saa.assessed_on as date) as date) as test_date,
    cast(coalesce(saa.score, 0) as smallint) as composite_score,
    cast(null as smallint) as subscore_erw,
    cast(null as smallint) as subscore_english,
    cast(null as smallint) as subscore_math,
    cast(null as smallint) as subscore_reading,
    cast(null as smallint) as subscore_science
from {{ source('raw_ethos', 'student_aptitude_assessments') }} as saa
left join {{ source('raw_ethos', 'aptitude_assessments') }} as aa
    on json_extract_string(saa.assessment, '$.id') = aa.id
