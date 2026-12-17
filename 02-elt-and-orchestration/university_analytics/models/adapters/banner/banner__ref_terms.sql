select
    cast(stvterm_code as varchar) as term_code,
    cast(coalesce(stvterm_acyr_code, left(cast(stvterm_code as varchar), 4)) as smallint)
        as academic_year,
    cast(coalesce(stvterm_acyr_code, left(cast(stvterm_code as varchar), 4)) as smallint)
        as aid_year,
    cast(stvterm_code as integer) as term_seq,
    cast(stvterm_code as integer) as major_term_seq,
    case
        when right(cast(stvterm_code as varchar), 2) in ('10', '01') then 'SP'
        when right(cast(stvterm_code as varchar), 2) in ('20', '02') then 'SU'
        else 'FA'
    end as term_season_code,
    coalesce(stvterm_acyr_code, left(cast(stvterm_code as varchar), 4)) as academic_year_label,
    coalesce(stvterm_acyr_code, left(cast(stvterm_code as varchar), 4)) as aid_year_label
from {{ source('raw_banner', 'stvterm') }}
