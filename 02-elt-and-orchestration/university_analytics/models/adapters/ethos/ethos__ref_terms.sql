with periods as (
    select
        code,
        start_on,
        json_extract_string(category, '$.type') as category_type,
        json_extract_string(category, '$.parent.id') as parent_id,
        json_extract_string(category, '$.parent.academicYear') as parent_year
    from {{ source('raw_ethos', 'academic_periods') }}
)

select
    cast(code as varchar) as term_code,
    cast(
        coalesce(
            try_cast(parent_year as smallint),
            try_cast(left(cast(code as varchar), 4) as smallint),
            year(try_cast(start_on as date))
        ) as smallint
    ) as academic_year,
    cast(
        coalesce(
            parent_year,
            left(cast(code as varchar), 4),
            cast(year(try_cast(start_on as date)) as varchar)
        ) as varchar
    ) as academic_year_label,
    cast(
        coalesce(
            try_cast(parent_year as smallint),
            try_cast(left(cast(code as varchar), 4) as smallint),
            year(try_cast(start_on as date))
        ) as smallint
    ) as aid_year,
    cast(
        coalesce(
            parent_year,
            left(cast(code as varchar), 4),
            cast(year(try_cast(start_on as date)) as varchar)
        ) as varchar
    ) as aid_year_label,
    cast(
        coalesce(
            try_cast(code as integer),
            cast(strftime(try_cast(start_on as date), '%Y%m') as integer),
            0
        ) as integer
    ) as term_seq,
    cast(
        coalesce(
            try_cast(code as integer),
            cast(strftime(try_cast(start_on as date), '%Y%m') as integer),
            0
        ) as integer
    ) as major_term_seq,
    case
        when
            upper(right(cast(code as varchar), 2)) in ('10', '01', 'SP')
            or month(try_cast(start_on as date)) between 1 and 4
            then 'SP'
        when
            upper(right(cast(code as varchar), 2)) in ('20', '02', 'SU')
            or month(try_cast(start_on as date)) between 5 and 7
            then 'SU'
        else 'FA'
    end as term_season_code
from periods
where coalesce(category_type, 'term') = 'term'
