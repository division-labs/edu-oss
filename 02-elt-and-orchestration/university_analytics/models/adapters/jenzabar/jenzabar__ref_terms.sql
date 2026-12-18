select
    cast(yr_cde as smallint) as academic_year,
    cast(yr_cde as varchar) as academic_year_label,
    cast(yr_cde as smallint) as aid_year,
    cast(yr_cde as varchar) as aid_year_label,
    cast(yr_cde as varchar) || cast(trm_cde as varchar) as term_code,
    case upper(cast(trm_cde as varchar))
        when 'SP' then 'SP'
        when 'SU' then 'SU'
        else 'FA'
    end as term_season_code,
    cast(yr_cde as integer) * 100 + case upper(cast(trm_cde as varchar))
        when 'SP' then 10
        when 'SU' then 20
        else 30
    end as term_seq,
    cast(yr_cde as integer) * 100 + case upper(cast(trm_cde as varchar))
        when 'SP' then 10
        when 'SU' then 20
        else 30
    end as major_term_seq
from {{ source('raw_jenzabar', 'year_term_table') }}
