with parsed as (
    select
        json_extract_string(grade, '$.value') as grade_code,
        try_cast(json_extract_string(credit, '$.qualityPoint.gpa') as numeric(4, 2))
            as grade_points,
        coalesce(
            try_cast(json_extract_string(credit, '$.qualityPoint.includeInGpa') as boolean),
            try_cast(json_extract_string(credit, '$.qualityPoint.gpa') as numeric(4, 2)) is not null
        ) as counts_in_gpa
    from {{ source('raw_ethos', 'grade_definitions') }}
)

select
    cast(grade_code as varchar) as grade_code,
    max(coalesce(grade_points, 0.00)) as grade_points,
    bool_or(counts_in_gpa) as counts_in_gpa,
    bool_or(
        upper(coalesce(grade_code, '')) not in ('F', 'W', 'WF', 'I', 'NP', 'U', 'AU')
    ) as counts_as_earned,
    bool_or(
        upper(coalesce(grade_code, '')) in ('D', 'D+', 'D-', 'F', 'W', 'WF', 'NP', 'U')
    ) as counts_as_dfw
from parsed
where grade_code is not null
group by 1
