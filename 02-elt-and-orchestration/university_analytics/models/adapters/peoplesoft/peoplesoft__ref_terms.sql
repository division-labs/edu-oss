select distinct
    cast(strm as varchar) as term_code,
    cast(coalesce(try_cast(acad_year as smallint), 2000 + cast(left(cast(strm as varchar), 2) as smallint)) as smallint)
        as academic_year,
    cast(coalesce(try_cast(acad_year as smallint), 2000 + cast(left(cast(strm as varchar), 2) as smallint)) as smallint)
        as aid_year,
    cast(strm as integer) as term_seq,
    cast(strm as integer) as major_term_seq,
    case
        when right(cast(strm as varchar), 1) in ('1', '2') then 'SP'
        when right(cast(strm as varchar), 1) in ('5', '6') then 'SU'
        else 'FA'
    end as term_season_code,
    coalesce(cast(acad_year as varchar), cast(2000 + cast(left(cast(strm as varchar), 2) as integer) as varchar))
        as academic_year_label,
    coalesce(cast(acad_year as varchar), cast(2000 + cast(left(cast(strm as varchar), 2) as integer) as varchar))
        as aid_year_label
from {{ source('raw_peoplesoft', 'ps_term_tbl') }}
