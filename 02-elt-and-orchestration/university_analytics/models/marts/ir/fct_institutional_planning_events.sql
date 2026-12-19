{% set horizon_years = var('planning_horizon_years', 3) %}

with term_bounds as (
    select
        tc.term_code,
        tc.career_code,
        tc.coverage_start_date,
        tc.coverage_end_date,
        tc.start_date,
        tc.add_drop_deadline,
        tc.census_date,
        tc.midterm_date,
        tc.end_date,
        coalesce(t.term_season_code, right(tc.term_code, 1)) as term_season_code,
        {{ eduoss_term_season_name('tc.term_code', 't.term_season_code', 'tc.start_date') }} as term_season_name
    from {{ sis_source('ref_term_calendar') }} as tc
    left join {{ sis_source('ref_terms') }} as t
        on tc.term_code = t.term_code
),

year_bounds as (
    select
        coalesce(
            cast(extract(year from min(coverage_start_date)) - 1 as INTEGER),
            cast(extract(year from current_date) as INTEGER) - 1
        ) as min_yr,
        greatest(
            coalesce(cast(extract(year from max(coverage_end_date)) as INTEGER), cast(extract(year from current_date) as INTEGER)),
            cast(extract(year from current_date) as INTEGER) + {{ horizon_years }}
        ) as max_yr
    from term_bounds
),

cal_years as (
    select cast(gs.yr as INTEGER) as cal_year
    from year_bounds as yb
    cross join generate_series(yb.min_yr, yb.max_yr) as gs (yr)
),

active_rules as (
    select *
    from {{ ref('seed_institutional_planning_events') }}
    where
        is_active is TRUE
        and (
            coalesce(upper(trim(calendar_system)), '*') = '*'
            or upper(trim(calendar_system)) = {{ eduoss_calendar_system() }}
        )
),

expanded as (
    select
        r.event_id,
        r.event_category,
        r.event_name,
        r.event_owner,
        nullif(trim(r.instrument_code), '') as instrument_code,
        {{ eduoss_calendar_system() }} as calendar_system,
        r.campus_code,
        r.career_code,
        r.rule_type,
        r.planning_horizon_code,
        r.fixed_start_date as start_date,
        r.fixed_end_date as end_date,
        cast(NULL as VARCHAR) as anchored_term_code,
        coalesce(r.cooldown_days, 0) as cooldown_days,
        r.accreditation_ref,
        r.notes
    from active_rules as r
    where r.rule_type = 'FIXED_DATE'

    union all

    select
        r.event_id,
        r.event_category,
        r.event_name,
        r.event_owner,
        nullif(trim(r.instrument_code), '') as instrument_code,
        {{ eduoss_calendar_system() }} as calendar_system,
        r.campus_code,
        r.career_code,
        r.rule_type,
        r.planning_horizon_code,
        cast(
            least(
                make_date(y.cal_year, r.start_month, 1) + interval (r.start_day - 1) day,
                cast((make_date(y.cal_year, r.start_month, 1) + INTERVAL '1 month' - INTERVAL '1 day') as DATE)
            ) as DATE
        ) as start_date,
        cast(
            least(
                make_date(
                    case when r.year_crosses is TRUE then y.cal_year + 1 else y.cal_year end,
                    r.end_month,
                    1
                ) + interval (r.end_day - 1) day,
                cast((
                    make_date(
                        case when r.year_crosses is TRUE then y.cal_year + 1 else y.cal_year end,
                        r.end_month,
                        1
                    ) + INTERVAL '1 month' - INTERVAL '1 day'
                ) as DATE)
            ) as DATE
        ) as end_date,
        cast(NULL as VARCHAR) as anchored_term_code,
        coalesce(r.cooldown_days, 0) as cooldown_days,
        r.accreditation_ref,
        r.notes
    from active_rules as r
    cross join cal_years as y
    where
        r.rule_type = 'ANNUAL_MONTH_DAY'
        and (r.effective_from_year is NULL or y.cal_year >= r.effective_from_year)
        and (r.effective_to_year is NULL or y.cal_year <= r.effective_to_year)

    union all

    select
        r.event_id,
        r.event_category,
        r.event_name,
        r.event_owner,
        nullif(trim(r.instrument_code), '') as instrument_code,
        {{ eduoss_calendar_system() }} as calendar_system,
        r.campus_code,
        r.career_code,
        r.rule_type,
        r.planning_horizon_code,
        cast(
            case
                when r.nth_occurrence > 0
                    then
                        make_date(y.cal_year, r.start_month, 1)
                        + interval (
                            ((r.weekday_iso - extract(isodow from make_date(y.cal_year, r.start_month, 1)) + 7) % 7)
                            + ((r.nth_occurrence - 1) * 7)
                        ) day
                else
                    cast((make_date(y.cal_year, r.start_month, 1) + INTERVAL '1 month' - INTERVAL '1 day') as DATE)
                    - interval (
                        (extract(isodow from cast((make_date(y.cal_year, r.start_month, 1) + INTERVAL '1 month' - INTERVAL '1 day') as DATE)) - r.weekday_iso + 7) % 7
                    ) day
            end as DATE
        ) as start_date,
        cast(
            (
                case
                    when r.nth_occurrence > 0
                        then
                            make_date(y.cal_year, r.start_month, 1)
                            + interval (
                                ((r.weekday_iso - extract(isodow from make_date(y.cal_year, r.start_month, 1)) + 7) % 7)
                                + ((r.nth_occurrence - 1) * 7)
                            ) day
                    else
                        cast((make_date(y.cal_year, r.start_month, 1) + INTERVAL '1 month' - INTERVAL '1 day') as DATE)
                        - interval (
                            (extract(isodow from cast((make_date(y.cal_year, r.start_month, 1) + INTERVAL '1 month' - INTERVAL '1 day') as DATE)) - r.weekday_iso + 7) % 7
                        ) day
                end
            ) + interval (coalesce(r.duration_days, 1) - 1) day as DATE
        ) as end_date,
        cast(NULL as VARCHAR) as anchored_term_code,
        coalesce(r.cooldown_days, 0) as cooldown_days,
        r.accreditation_ref,
        r.notes
    from active_rules as r
    cross join cal_years as y
    where
        r.rule_type = 'NTH_WEEKDAY'
        and (r.effective_from_year is NULL or y.cal_year >= r.effective_from_year)
        and (r.effective_to_year is NULL or y.cal_year <= r.effective_to_year)

    union all

    select
        r.event_id,
        r.event_category,
        r.event_name,
        r.event_owner,
        nullif(trim(r.instrument_code), '') as instrument_code,
        {{ eduoss_calendar_system() }} as calendar_system,
        r.campus_code,
        case when r.career_code = '*' then 'UG' else r.career_code end as career_code,
        r.rule_type,
        r.planning_horizon_code,
        cast(
            (
                case r.anchor_milestone
                    when 'START' then tb.start_date
                    when 'ADD_DROP' then tb.add_drop_deadline
                    when 'CENSUS' then tb.census_date
                    when 'MIDTERM' then tb.midterm_date
                    else tb.end_date
                end
            ) + interval (r.offset_start_days) day as DATE
        ) as start_date,
        cast(
            (
                case r.anchor_milestone
                    when 'START' then tb.start_date
                    when 'ADD_DROP' then tb.add_drop_deadline
                    when 'CENSUS' then tb.census_date
                    when 'MIDTERM' then tb.midterm_date
                    else tb.end_date
                end
            ) + interval (r.offset_end_days) day as DATE
        ) as end_date,
        tb.term_code as anchored_term_code,
        coalesce(r.cooldown_days, 0) as cooldown_days,
        r.accreditation_ref,
        r.notes
    from active_rules as r
    inner join term_bounds as tb
        on
            (
                upper(trim(r.anchor_term_season)) = '*'
                or upper(trim(r.anchor_term_season)) = tb.term_season_name
                or (upper(trim(r.anchor_term_season)) = 'MAJOR' and tb.term_season_name <> 'SUMMER')
                or upper(trim(r.anchor_term_season)) = tb.term_season_code
            )
            and (
                (r.career_code = '*' and tb.career_code = 'UG')
                or r.career_code = tb.career_code
            )
    where
        r.rule_type = 'TERM_RELATIVE'
        and (r.effective_from_year is NULL or extract(year from tb.start_date) >= r.effective_from_year)
        and (r.effective_to_year is NULL or extract(year from tb.start_date) <= r.effective_to_year)

    union all

    select
        'ACAD_' || upper(m.milestone_type) || '_' || tb.term_code || '_' || tb.career_code as event_id,
        'ACADEMIC' as event_category,
        tb.career_code || ' ' || tb.term_code || ' ' || m.milestone_label as event_name,
        'University_Registrar' as event_owner,
        cast(NULL as VARCHAR) as instrument_code,
        {{ eduoss_calendar_system() }} as calendar_system,
        '*' as campus_code,
        tb.career_code,
        'TERM_MILESTONE' as rule_type,
        'ACADEMIC' as planning_horizon_code,
        m.milestone_date as start_date,
        m.milestone_date as end_date,
        tb.term_code as anchored_term_code,
        0 as cooldown_days,
        'IPEDS_EF' as accreditation_ref,
        'Official career-specific academic term milestone.' as notes
    from term_bounds as tb
    cross join lateral (
        values
            ('START', 'Term Start', tb.start_date),
            ('ADD_DROP', 'Add/Drop Deadline', tb.add_drop_deadline),
            ('CENSUS', '10th-Day Census Freeze', tb.census_date),
            ('MIDTERM', 'Midterm Milestone', tb.midterm_date),
            ('EOT', 'End-of-Term Freeze', tb.end_date)
    ) as m (milestone_type, milestone_label, milestone_date)
),

with_calendar as (
    select
        e.event_id || '_' || strftime(e.start_date, '%Y%m%d') || '_' || e.career_code as event_instance_id,
        e.event_id,
        e.event_category,
        e.event_name,
        e.event_owner,
        e.instrument_code,
        e.calendar_system,
        e.campus_code,
        e.career_code,
        e.rule_type,
        e.planning_horizon_code,
        e.start_date,
        e.end_date,
        e.cooldown_days,
        case
            when e.cooldown_days > 0
                then cast(e.end_date + interval (e.cooldown_days) day as DATE)
            else cast(NULL as DATE)
        end as cooldown_end_date,
        coalesce(
            e.anchored_term_code,
            (
                select max(tb.term_code)
                from term_bounds as tb
                where
                    tb.career_code = 'UG'
                    and e.start_date between tb.coverage_start_date and tb.coverage_end_date
            )
        ) as term_code,
        cast(extract(year from e.start_date) as SMALLINT) as calendar_year,
        cast(extract(quarter from e.start_date) as SMALLINT) as calendar_quarter,
        cast(extract(year from e.start_date) as VARCHAR) || '-Q' || cast(extract(quarter from e.start_date) as VARCHAR) as calendar_quarter_label,
        {{ eduoss_fiscal_year('e.start_date') }} as fiscal_year,
        {{ eduoss_fiscal_year_label('e.start_date') }} as fiscal_year_label,
        {{ eduoss_fiscal_quarter('e.start_date') }} as fiscal_quarter,
        {{ eduoss_fiscal_quarter_label('e.start_date') }} as fiscal_quarter_label,
        {{ eduoss_planning_cycle_code('e.start_date') }} as planning_cycle_code,
        e.accreditation_ref,
        e.notes
    from expanded as e
)

select *
from with_calendar
