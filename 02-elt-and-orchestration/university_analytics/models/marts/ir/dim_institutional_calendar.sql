{% set horizon_years = var('planning_horizon_years', 3) %}

with academic_rows as (
    select
        calendar_date,
        career_code,
        term_code,
        term_season_code,
        term_season_name,
        calendar_system,
        academic_year,
        academic_year_label,
        aid_year,
        aid_year_label,
        term_seq,
        major_term_seq,
        calendar_year,
        calendar_quarter,
        calendar_quarter_label,
        fiscal_year,
        fiscal_year_label,
        fiscal_quarter,
        fiscal_quarter_label,
        planning_cycle_code,
        term_day_number,
        term_total_days,
        term_pct_elapsed,
        days_from_census,
        term_phase_code,
        is_add_drop_window,
        is_census_day,
        is_midterm_day,
        is_r2t4_60pct_day,
        is_eot_day,
        is_summer_fy_crossover,
        is_leap_year,
        is_weekend,
        is_holiday_or_break,
        is_instructional_day
    from {{ ref('dim_academic_calendar') }}
),

horizon_bounds as (
    select
        coalesce((select max(calendar_date) from academic_rows), current_date) as last_acad_date,
        greatest(
            make_date(cast(extract(year from current_date) as INTEGER) + {{ horizon_years }}, 12, 31),
            coalesce((select max(end_date) from {{ ref('fct_institutional_planning_events') }}), current_date)
        ) as max_horizon_date
),

future_dates as (
    select cast(gs.dt as DATE) as calendar_date
    from horizon_bounds as hb
    cross join
        generate_series(
            cast(hb.last_acad_date + INTERVAL '1 day' as TIMESTAMP),
            cast(hb.max_horizon_date as TIMESTAMP),
            INTERVAL '1 day'
        ) as gs (dt)
    where hb.max_horizon_date > hb.last_acad_date
),

future_rows as (
    select
        fd.calendar_date,
        'ALL' as career_code,
        cast(null as VARCHAR) as term_code,
        cast(null as VARCHAR) as term_season_code,
        cast(null as VARCHAR) as term_season_name,
        {{ eduoss_calendar_system() }} as calendar_system,
        cast(null as SMALLINT) as academic_year,
        cast(null as VARCHAR) as academic_year_label,
        cast(null as SMALLINT) as aid_year,
        cast(null as VARCHAR) as aid_year_label,
        cast(null as INTEGER) as term_seq,
        cast(null as INTEGER) as major_term_seq,
        cast(extract(year from fd.calendar_date) as SMALLINT) as calendar_year,
        cast(extract(quarter from fd.calendar_date) as SMALLINT) as calendar_quarter,
        cast(extract(year from fd.calendar_date) as VARCHAR) || '-Q' || cast(extract(quarter from fd.calendar_date) as VARCHAR) as calendar_quarter_label,
        {{ eduoss_fiscal_year('fd.calendar_date') }} as fiscal_year,
        {{ eduoss_fiscal_year_label('fd.calendar_date') }} as fiscal_year_label,
        {{ eduoss_fiscal_quarter('fd.calendar_date') }} as fiscal_quarter,
        {{ eduoss_fiscal_quarter_label('fd.calendar_date') }} as fiscal_quarter_label,
        {{ eduoss_planning_cycle_code('fd.calendar_date') }} as planning_cycle_code,
        cast(null as INTEGER) as term_day_number,
        cast(null as INTEGER) as term_total_days,
        cast(null as DECIMAL(5, 2)) as term_pct_elapsed,
        cast(null as INTEGER) as days_from_census,
        'PLANNED_HORIZON' as term_phase_code,
        false as is_add_drop_window,
        false as is_census_day,
        false as is_midterm_day,
        false as is_r2t4_60pct_day,
        false as is_eot_day,
        false as is_summer_fy_crossover,
        {{ eduoss_is_leap_year('fd.calendar_date') }} as is_leap_year,
        coalesce(extract(isodow from fd.calendar_date) in (6, 7), false) as is_weekend,
        false as is_holiday_or_break,
        false as is_instructional_day
    from future_dates as fd
),

combined_spine as (
    select * from academic_rows
    union all
    select * from future_rows
),

events as (
    select *
    from {{ ref('fct_institutional_planning_events') }}
),

joined as (
    select
        s.*,
        e.event_id,
        e.event_category,
        e.event_name,
        e.instrument_code,
        e.end_date as event_end_date,
        case
            when e.event_id is not null and s.calendar_date between e.start_date and e.end_date then 'ACTIVE'
            when e.event_id is not null and e.cooldown_end_date is not null and s.calendar_date > e.end_date and s.calendar_date <= e.cooldown_end_date then 'COOLDOWN'
        end as match_type
    from combined_spine as s
    left join events as e
        on
            (e.career_code = '*' or s.career_code = e.career_code or s.career_code = 'ALL')
            and (
                s.calendar_date between e.start_date and e.end_date
                or (
                    e.cooldown_end_date is not null
                    and s.calendar_date > e.end_date
                    and s.calendar_date <= e.cooldown_end_date
                )
            )
)

select
    calendar_date,
    career_code,
    term_code,
    term_season_code,
    term_season_name,
    calendar_system,
    academic_year,
    academic_year_label,
    aid_year,
    aid_year_label,
    term_seq,
    major_term_seq,
    calendar_year,
    calendar_quarter,
    calendar_quarter_label,
    fiscal_year,
    fiscal_year_label,
    fiscal_quarter,
    fiscal_quarter_label,
    planning_cycle_code,
    term_day_number,
    term_total_days,
    term_pct_elapsed,
    days_from_census,
    term_phase_code,
    is_add_drop_window,
    is_census_day,
    is_midterm_day,
    is_r2t4_60pct_day,
    is_eot_day,
    is_summer_fy_crossover,
    is_leap_year,
    is_weekend,
    case
        when max(case when match_type = 'ACTIVE' and event_id like 'FIN_TUITION_REFUND_%' then try_cast(replace(event_id, 'FIN_TUITION_REFUND_', '') as INTEGER) end) is not null
            then cast(max(case when match_type = 'ACTIVE' and event_id like 'FIN_TUITION_REFUND_%' then try_cast(replace(event_id, 'FIN_TUITION_REFUND_', '') as INTEGER) end) as VARCHAR) || '_PCT'
        when term_phase_code in ('ADD_DROP', 'IN_TERM') then '0_PCT'
    end as tuition_refund_tier,
    coalesce(bool_or(match_type = 'ACTIVE' and event_id = 'ACAD_WITHDRAWAL_WINDOW' and calendar_date = event_end_date), false) as is_withdrawal_deadline,
    coalesce(
        term_phase_code in ('ADD_DROP', 'IN_TERM')
        and is_weekend is false
        and not coalesce(
            bool_or(match_type = 'ACTIVE' and event_category = 'BREAK_CLOSURE')
            or max(cast(is_holiday_or_break as INTEGER)) = 1,
            false
        ),
        false
    ) as is_instructional_day,
    coalesce(
        bool_or(match_type = 'ACTIVE' and event_category = 'BREAK_CLOSURE')
        or max(cast(is_holiday_or_break as INTEGER)) = 1,
        false
    ) as is_campus_break_or_closure,
    coalesce(bool_or(match_type = 'ACTIVE' and event_category = 'ACADEMIC'), false) as has_academic_milestone,
    string_agg(distinct case when match_type = 'ACTIVE' and event_category = 'ACADEMIC' then event_name end, ' | ') as academic_milestone_names,
    string_agg(distinct case when match_type = 'ACTIVE' and event_category = 'BREAK_CLOSURE' then event_name end, ' | ') as break_closure_names,
    coalesce(bool_or(match_type = 'ACTIVE' and event_category = 'BUDGET_BOARD'), false) as has_budget_board_event,
    string_agg(distinct case when match_type = 'ACTIVE' and event_category = 'BUDGET_BOARD' then event_name end, ' | ') as budget_board_events,
    coalesce(bool_or(match_type = 'ACTIVE' and event_category = 'STRATEGY_ACCRED'), false) as has_strategy_accred_event,
    string_agg(distinct case when match_type = 'ACTIVE' and event_category = 'STRATEGY_ACCRED' then event_name end, ' | ') as strategy_accred_events,
    coalesce(bool_or(match_type = 'ACTIVE' and event_category = 'STATUTORY_FILING'), false) as has_statutory_filing_window,
    string_agg(distinct case when match_type = 'ACTIVE' and event_category = 'STATUTORY_FILING' then event_name end, ' | ') as statutory_filing_windows,
    coalesce(bool_or(match_type = 'ACTIVE' and event_category = 'SURVEY_IRB'), false) as has_survey_admin_window,
    string_agg(distinct case when match_type = 'ACTIVE' and event_category = 'SURVEY_IRB' then coalesce(instrument_code, event_name) end, ' | ') as survey_admin_instruments,
    coalesce(bool_or(match_type = 'COOLDOWN' and event_category = 'SURVEY_IRB'), false) as has_survey_cooldown_window,
    string_agg(distinct case when match_type = 'COOLDOWN' and event_category = 'SURVEY_IRB' then coalesce(instrument_code, event_name) end, ' | ') as survey_cooldown_instruments,
    count(distinct case when match_type = 'ACTIVE' then event_category || ':' || event_name end) as active_planning_event_count,
    string_agg(distinct case when match_type = 'ACTIVE' then event_category || ': ' || event_name end, ' ; ') as active_planning_events_summary
from joined
group by
    calendar_date,
    career_code,
    term_code,
    term_season_code,
    term_season_name,
    calendar_system,
    academic_year,
    academic_year_label,
    aid_year,
    aid_year_label,
    term_seq,
    major_term_seq,
    calendar_year,
    calendar_quarter,
    calendar_quarter_label,
    fiscal_year,
    fiscal_year_label,
    fiscal_quarter,
    fiscal_quarter_label,
    planning_cycle_code,
    term_day_number,
    term_total_days,
    term_pct_elapsed,
    days_from_census,
    term_phase_code,
    is_add_drop_window,
    is_census_day,
    is_midterm_day,
    is_r2t4_60pct_day,
    is_eot_day,
    is_summer_fy_crossover,
    is_leap_year,
    is_weekend,
    is_instructional_day
