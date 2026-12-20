-- Singular integrity check for Data Refresh & Planned Downtime Calendar (#151):
-- 1) Zero duplicate (calendar_date, data_element_id) rows
-- 2) Every sla_max_latency_hours > 0 and expected_downtime_minutes >= 0
-- 3) Every calendar_date matches dim_institutional_calendar cleanly

with dup_refresh as (
    select
        calendar_date,
        data_element_id,
        count(*) as n
    from {{ ref('dim_data_refresh_calendar') }}
    group by 1, 2
    having count(*) > 1
),

bad_sla as (
    select data_element_id
    from {{ ref('fct_data_refresh_schedule') }}
    where sla_max_latency_hours <= 0 or expected_downtime_minutes < 0
),

refresh_dates as (
    select distinct calendar_date
    from {{ ref('dim_data_refresh_calendar') }}
),

inst_dates as (
    select distinct calendar_date
    from {{ ref('dim_institutional_calendar') }}
    where career_code in ('UG', 'ALL')
),

orphan_dates as (
    select r.calendar_date
    from refresh_dates as r
    left join inst_dates as c
        on r.calendar_date = c.calendar_date
    where c.calendar_date is null
)

select
    'dup_refresh' as failure_kind,
    cast(calendar_date as VARCHAR) || ':' || data_element_id as detail
from dup_refresh
union all
select
    'bad_sla' as failure_kind,
    data_element_id as detail
from bad_sla
union all
select
    'orphan_dates' as failure_kind,
    cast(calendar_date as VARCHAR) as detail
from orphan_dates
