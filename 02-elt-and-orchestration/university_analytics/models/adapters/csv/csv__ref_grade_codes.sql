select
    cast(grade_code as varchar) as grade_code,
    cast(grade_points as numeric(4, 2)) as grade_points,
    cast(counts_in_gpa as boolean) as counts_in_gpa,
    cast(counts_as_earned as boolean) as counts_as_earned,
    cast(counts_as_dfw as boolean) as counts_as_dfw
from {{ source('raw_csv', 'grade_codes') }}
