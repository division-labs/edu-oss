-- Singular integrity check:
-- 1) No duplicate (calendar_date, career_code) in dim_institutional_calendar
-- 2) Leap days (2024-02-29, 2028-02-29) present with is_leap_year = TRUE
-- 3) No inverted event date bounds (start_date > end_date)
-- 4) Ending-year fiscal_year alignment (2025-09-01 -> FY26 / fiscal_year = 2026)

with dup_cal as (
    select
        calendar_date,
        career_code,
        count(*) as n
    from {{ ref('dim_institutional_calendar') }}
    group by 1, 2
    having count(*) > 1
),

missing_leap as (
    select req.leap_date
    from (
        values
            (date '2024-02-29'),
            (date '2028-02-29')
    ) as req (leap_date)
    left join {{ ref('dim_institutional_calendar') }} as c
        on req.leap_date = c.calendar_date
        and c.is_leap_year is TRUE
    where c.calendar_date is null
),

bad_event_bounds as (
    select event_instance_id
    from {{ ref('fct_institutional_planning_events') }}
    where start_date > end_date
),

bad_fy_alignment as (
    select calendar_date
    from {{ ref('dim_institutional_calendar') }}
    where
        calendar_date = date '2025-09-01'
        and (fiscal_year <> 2026 or fiscal_year_label <> 'FY26')
)

select 'dup_cal' as failure_kind, cast(calendar_date as VARCHAR) as detail from dup_cal
union all
select 'missing_leap' as failure_kind, cast(leap_date as VARCHAR) as detail from missing_leap
union all
select 'bad_event_bounds' as failure_kind, event_instance_id as detail from bad_event_bounds
union all
select 'bad_fy_alignment' as failure_kind, cast(calendar_date as VARCHAR) as detail from bad_fy_alignment
