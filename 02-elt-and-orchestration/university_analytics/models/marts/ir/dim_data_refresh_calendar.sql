with calendar_spine as (
    select
        calendar_date,
        career_code,
        term_code,
        term_season_name,
        calendar_year,
        calendar_quarter,
        calendar_quarter_label,
        fiscal_year,
        fiscal_year_label,
        fiscal_quarter,
        fiscal_quarter_label,
        planning_cycle_code,
        is_add_drop_window,
        days_from_census,
        is_census_day,
        is_eot_day,
        is_weekend,
        is_campus_break_or_closure,
        is_instructional_day,
        has_statutory_filing_window,
        statutory_filing_windows,
        has_survey_admin_window,
        survey_admin_instruments
    from {{ ref('dim_institutional_calendar') }}
    where career_code in ('UG', 'ALL')
),

survey_conflicts_by_term as (
    select
        term_code,
        sum(conflict_count) as survey_conflict_count
    from {{ ref('fct_survey_calendar_conflicts') }}
    where term_code is not null
    group by term_code
),

schedule as (
    select *
    from {{ ref('fct_data_refresh_schedule') }}
),

joined as (
    select
        c.calendar_date,
        c.term_code,
        c.term_season_name,
        c.calendar_year,
        c.calendar_quarter,
        c.calendar_quarter_label,
        c.fiscal_year,
        c.fiscal_year_label,
        c.fiscal_quarter,
        c.fiscal_quarter_label,
        c.planning_cycle_code,
        s.data_element_id,
        s.window_kind,
        s.data_domain,
        s.source_system,
        s.target_schema,
        s.target_asset_name,
        s.medallion_layer,
        s.sensitivity_level,
        s.owner_steward,
        s.visible_roles,
        s.dagster_job_name,
        s.refresh_cadence,
        s.scheduled_time_local,
        s.expected_ready_time_local,
        s.expected_downtime_minutes,
        s.timezone_name,
        s.sla_max_latency_hours,
        s.peak_blackout_windows,
        s.holiday_deferral_policy,
        c.is_campus_break_or_closure,
        c.is_add_drop_window,
        c.days_from_census,
        c.is_census_day,
        c.is_eot_day,
        c.has_statutory_filing_window,
        c.statutory_filing_windows,
        c.has_survey_admin_window,
        c.survey_admin_instruments,
        coalesce(sc.survey_conflict_count, 0) as survey_conflict_count,
        case
            when s.window_kind = 'PLANNED_SHUTDOWN' then false
            when s.refresh_cadence = 'DAILY'
                then not (s.holiday_deferral_policy = 'DEFER_ON_BREAK' and c.is_campus_break_or_closure)
            when s.refresh_cadence = 'DAILY_WINDOWED' and s.day_of_month_or_rule = 'ADD_DROP_CENSUS'
                then
                    (c.is_add_drop_window or abs(coalesce(c.days_from_census, 999)) <= 3)
                    and not c.is_campus_break_or_closure
                    and not c.is_weekend
            when s.refresh_cadence = 'DAILY_WINDOWED' and s.day_of_month_or_rule = 'SURVEY_ACTIVE'
                then c.has_survey_admin_window and not c.is_campus_break_or_closure
            when s.refresh_cadence = 'MONTHLY'
                then extract(day from c.calendar_date) = 1
            when s.refresh_cadence = 'QUARTERLY'
                then extract(day from c.calendar_date) = 1 and extract(month from c.calendar_date) in (1, 4, 7, 10)
            when s.refresh_cadence = 'TERM_CENSUS'
                then c.is_census_day
            when s.refresh_cadence = 'TERM_EOT'
                then c.is_eot_day
            else false
        end as is_scheduled_refresh_day,
        case
            when s.window_kind = 'PLANNED_SHUTDOWN' and s.refresh_cadence = 'DAILY' then true
            when s.window_kind = 'PLANNED_SHUTDOWN' and s.day_of_month_or_rule = 'CAMPUS_BREAK'
                then c.is_campus_break_or_closure
            else false
        end as is_planned_shutdown_day
    from calendar_spine as c
    cross join schedule as s
    left join survey_conflicts_by_term as sc
        on c.term_code = sc.term_code
)

select
    *,
    case
        when is_planned_shutdown_day then 'PLANNED_SHUTDOWN'
        when is_census_day then 'CENSUS_PRIORITY_LOCK'
        when is_eot_day then 'EOT_LOCK'
        when is_campus_break_or_closure and holiday_deferral_policy = 'DEFER_ON_BREAK' then 'BREAK_DEFERRED'
        when has_survey_admin_window and data_element_id = 'SRC_IRB_SURVEYS' then 'SURVEY_WINDOW_ACTIVE'
        when is_scheduled_refresh_day then 'SCHEDULED'
        else 'OFF_CYCLE'
    end as refresh_window_status
from joined
