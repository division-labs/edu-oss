with recursive bounds as (
    select
        term_code,
        career_code,
        coverage_start_date,
        coverage_end_date,
        start_date,
        add_drop_deadline,
        census_date,
        midterm_date,
        end_date
    from {{ sis_source('ref_term_calendar') }}
),

spine as (
    select
        coverage_start_date as calendar_date,
        term_code,
        career_code,
        coverage_end_date,
        start_date,
        add_drop_deadline,
        census_date,
        midterm_date,
        end_date
    from bounds
    union all
    select
        calendar_date + INTERVAL '1 day' as calendar_date,
        term_code,
        career_code,
        coverage_end_date,
        start_date,
        add_drop_deadline,
        census_date,
        midterm_date,
        end_date
    from spine
    where calendar_date < coverage_end_date
)

select
    cast(s.calendar_date as DATE) as calendar_date,
    s.career_code,
    s.term_code,
    t.term_season_code,
    t.academic_year,
    t.academic_year_label,
    t.aid_year,
    t.aid_year_label,
    t.term_seq,
    t.major_term_seq,
    case
        when extract(month from s.calendar_date) >= 7 then cast(extract(year from s.calendar_date) as SMALLINT)
        else cast(extract(year from s.calendar_date) - 1 as SMALLINT)
    end as fiscal_year,
    case
        when extract(month from s.calendar_date) >= 7
            then cast(extract(year from s.calendar_date) as VARCHAR) || '-' || cast(extract(year from s.calendar_date) + 1 as VARCHAR)
        else cast(extract(year from s.calendar_date) - 1 as VARCHAR) || '-' || cast(extract(year from s.calendar_date) as VARCHAR)
    end as fiscal_year_label,
    'IP-' || t.academic_year_label as planning_cycle_code,
    cast(s.calendar_date as DATE) - s.start_date + 1 as term_day_number,
    cast(s.calendar_date as DATE) - s.census_date as days_from_census,
    case
        when cast(s.calendar_date as DATE) < s.start_date then 'PRE_TERM'
        when cast(s.calendar_date as DATE) <= s.add_drop_deadline then 'ADD_DROP'
        when cast(s.calendar_date as DATE) <= s.end_date then 'IN_TERM'
        else 'BREAK'
    end as term_phase_code,
    coalesce(cast(s.calendar_date as DATE) = s.census_date, FALSE) as is_census_day,
    coalesce(cast(s.calendar_date as DATE) = s.midterm_date, FALSE) as is_midterm_day,
    coalesce(cast(s.calendar_date as DATE) = s.end_date, FALSE) as is_eot_day
from spine as s
inner join {{ sis_source('ref_terms') }} as t
    on s.term_code = t.term_code
