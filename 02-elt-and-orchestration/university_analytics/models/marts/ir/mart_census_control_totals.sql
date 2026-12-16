select
    term_code,
    'census' as snapshot_type,
    1 as snapshot_version,
    TRUE as is_official_filing,
    FALSE as is_restated,
    '{{ invocation_id }}' as invocation_id,
    student_campus_code,
    count(distinct canonical_person_id) as unduplicated_headcount,
    cast(sum(attempted_credits) as DECIMAL(18, 2)) as total_attempted_credits,
    cast(sum(case when is_pell_eligible then 1 else 0 end) as BIGINT) as pell_career_records
from {{ ref('int_student_term_cohort') }}
where counts_in_census is TRUE
group by 1, 2, 3, 4, 5, 6, 7
