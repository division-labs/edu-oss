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
),

enriched as (
    select
        cast(s.calendar_date as DATE) as calendar_date,
        s.career_code,
        s.term_code,
        coalesce(t.term_season_code, right(s.term_code, 1)) as term_season_code,
        {{ eduoss_term_season_name('s.term_code', 't.term_season_code', 's.start_date') }} as term_season_name,
        {{ eduoss_calendar_system() }} as calendar_system,
        coalesce(
            t.academic_year,
            cast(left(s.term_code, 4) as SMALLINT) - case when right(s.term_code, 1) = '1' then 1 else 0 end
        ) as academic_year,
        coalesce(
            t.academic_year_label,
            cast(cast(left(s.term_code, 4) as INTEGER) - case when right(s.term_code, 1) = '1' then 1 else 0 end as VARCHAR)
            || '-'
            || cast(cast(left(s.term_code, 4) as INTEGER) - case when right(s.term_code, 1) = '1' then 0 else -1 end as VARCHAR)
        ) as academic_year_label,
        coalesce(
            t.aid_year,
            cast(left(s.term_code, 4) as SMALLINT) - case when right(s.term_code, 1) = '1' then 1 else 0 end
        ) as aid_year,
        coalesce(
            t.aid_year_label,
            cast(cast(left(s.term_code, 4) as INTEGER) - case when right(s.term_code, 1) = '1' then 1 else 0 end as VARCHAR)
            || '-'
            || cast(cast(left(s.term_code, 4) as INTEGER) - case when right(s.term_code, 1) = '1' then 0 else -1 end as VARCHAR)
        ) as aid_year_label,
        coalesce(t.term_seq, dense_rank() over (order by s.term_code)) as term_seq,
        coalesce(t.major_term_seq, dense_rank() over (order by s.term_code)) as major_term_seq,
        cast(extract(year from s.calendar_date) as SMALLINT) as calendar_year,
        cast(extract(quarter from s.calendar_date) as SMALLINT) as calendar_quarter,
        cast(extract(year from s.calendar_date) as VARCHAR) || '-Q' || cast(extract(quarter from s.calendar_date) as VARCHAR) as calendar_quarter_label,
        {{ eduoss_fiscal_year('s.calendar_date') }} as fiscal_year,
        {{ eduoss_fiscal_year_label('s.calendar_date') }} as fiscal_year_label,
        {{ eduoss_fiscal_quarter('s.calendar_date') }} as fiscal_quarter,
        {{ eduoss_fiscal_quarter_label('s.calendar_date') }} as fiscal_quarter_label,
        {{ eduoss_planning_cycle_code('s.calendar_date') }} as planning_cycle_code,
        cast(s.calendar_date as DATE) - s.start_date + 1 as term_day_number,
        (s.end_date - s.start_date) + 1 as term_total_days,
        round(
            100.0 * least(greatest(cast(s.calendar_date as DATE) - s.start_date + 1, 0), (s.end_date - s.start_date) + 1)
            / nullif((s.end_date - s.start_date) + 1, 0),
            2
        ) as term_pct_elapsed,
        cast(s.calendar_date as DATE) - s.census_date as days_from_census,
        case
            when cast(s.calendar_date as DATE) < s.start_date then 'PRE_TERM'
            when cast(s.calendar_date as DATE) <= s.add_drop_deadline then 'ADD_DROP'
            when cast(s.calendar_date as DATE) <= s.end_date then 'IN_TERM'
            else 'BREAK'
        end as term_phase_code,
        coalesce(cast(s.calendar_date as DATE) <= s.add_drop_deadline, FALSE) as is_add_drop_window,
        coalesce(cast(s.calendar_date as DATE) = s.census_date, FALSE) as is_census_day,
        coalesce(cast(s.calendar_date as DATE) = s.midterm_date, FALSE) as is_midterm_day,
        coalesce(
            (cast(s.calendar_date as DATE) - s.start_date + 1)
            = cast(ceil(0.60 * ((s.end_date - s.start_date) + 1)) as INTEGER),
            FALSE
        ) as is_r2t4_60pct_day,
        coalesce(cast(s.calendar_date as DATE) = s.end_date, FALSE) as is_eot_day,
        coalesce(
            {{ eduoss_term_season_name('s.term_code', 't.term_season_code', 's.start_date') }} = 'SUMMER'
            and {{ eduoss_fiscal_year('s.start_date') }} <> {{ eduoss_fiscal_year('s.end_date') }},
            FALSE
        ) as is_summer_fy_crossover,
        {{ eduoss_is_leap_year('s.calendar_date') }} as is_leap_year,
        coalesce(extract(isodow from s.calendar_date) in (6, 7), FALSE) as is_weekend,
        coalesce(
            cast(s.calendar_date as DATE) < s.start_date or cast(s.calendar_date as DATE) > s.end_date,
            FALSE
        ) as is_holiday_or_break
    from spine as s
    left join {{ sis_source('ref_terms') }} as t
        on s.term_code = t.term_code
)

select
    *,
    coalesce(
        term_phase_code in ('ADD_DROP', 'IN_TERM')
        and is_weekend is FALSE
        and is_holiday_or_break is FALSE,
        FALSE
    ) as is_instructional_day
from enriched
