select
    cast(term_code as varchar) as term_code,
    cast(term_season_code as varchar) as term_season_code,
    cast(academic_year as smallint) as academic_year,
    cast(academic_year_label as varchar) as academic_year_label,
    cast(aid_year as smallint) as aid_year,
    cast(aid_year_label as varchar) as aid_year_label,
    cast(term_seq as integer) as term_seq,
    cast(major_term_seq as integer) as major_term_seq
from {{ source('raw_csv', 'terms') }}
