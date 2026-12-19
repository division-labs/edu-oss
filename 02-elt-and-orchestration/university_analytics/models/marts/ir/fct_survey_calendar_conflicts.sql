with survey_windows as (
    select
        event_instance_id,
        event_id,
        event_name,
        instrument_code,
        campus_code,
        career_code,
        term_code,
        start_date,
        end_date,
        cooldown_days,
        cooldown_end_date,
        calendar_quarter_label,
        fiscal_year_label,
        fiscal_quarter_label,
        planning_cycle_code
    from {{ ref('fct_institutional_planning_events') }}
    where event_category = 'SURVEY_IRB'
),

frame_summary as (
    select
        instrument_code,
        max(term_code) as cohort_term_code,
        count(distinct canonical_person_id) as total_frame_n,
        count(distinct case when is_eligible_for_sample is TRUE then canonical_person_id end) as eligible_sample_n
    from {{ ref('fct_survey_frame') }}
    group by instrument_code
),

response_summary as (
    select
        instrument_code,
        count(distinct canonical_person_id) as respondent_n,
        count(distinct case when aapor_disposition_code = 'COMPLETE_1100' then canonical_person_id end) as complete_n
    from {{ ref('fct_survey_responses') }}
    group by instrument_code
),

survey_overlaps as (
    select
        s.event_instance_id,
        s.event_id,
        s.event_name,
        s.instrument_code,
        s.campus_code,
        s.career_code,
        s.term_code,
        s.start_date,
        s.end_date,
        s.cooldown_days,
        s.cooldown_end_date,
        s.calendar_quarter_label,
        s.fiscal_year_label,
        s.fiscal_quarter_label,
        s.planning_cycle_code,
        c.event_id as conflicting_event_id,
        c.event_category as conflicting_category,
        c.event_name as conflicting_event_name,
        c.start_date as conflict_start_date,
        c.end_date as conflict_end_date,
        coalesce(fs.total_frame_n, 0) as total_frame_n,
        coalesce(fs.eligible_sample_n, 0) as eligible_sample_n,
        coalesce(rs.respondent_n, 0) as respondent_n,
        coalesce(rs.complete_n, 0) as complete_n,
        case
            when c.event_category = 'SURVEY_IRB' and s.start_date <= coalesce(c.cooldown_end_date, c.end_date) and c.start_date <= coalesce(s.cooldown_end_date, s.end_date)
                then 'SURVEY_COOLDOWN_COLLISION'
            when c.event_category = 'BREAK_CLOSURE'
                then 'CAMPUS_BREAK_OVERLAP'
            when c.event_category = 'ACADEMIC'
                then 'ACADEMIC_MILESTONE_OVERLAP'
            else 'NONE'
        end as conflict_type
    from survey_windows as s
    left join frame_summary as fs
        on s.instrument_code = fs.instrument_code
    left join response_summary as rs
        on s.instrument_code = rs.instrument_code
    left join {{ ref('fct_institutional_planning_events') }} as c
        on
            s.event_instance_id <> c.event_instance_id
            and (c.career_code = '*' or s.career_code = '*' or s.career_code = c.career_code)
            and (
                (c.event_category = 'SURVEY_IRB' and s.start_date <= coalesce(c.cooldown_end_date, c.end_date) and c.start_date <= coalesce(s.cooldown_end_date, s.end_date))
                or (c.event_category = 'BREAK_CLOSURE' and s.start_date <= c.end_date and s.end_date >= c.start_date)
                or (c.event_category = 'ACADEMIC' and (c.event_id like 'ACAD_CENSUS%' or c.event_id like 'ACAD_EOT%') and s.start_date <= c.end_date and s.end_date >= c.start_date)
            )
)

select
    event_instance_id,
    event_id,
    event_name,
    instrument_code,
    campus_code,
    career_code,
    term_code,
    start_date,
    end_date,
    cooldown_days,
    cooldown_end_date,
    calendar_quarter_label,
    fiscal_year_label,
    fiscal_quarter_label,
    planning_cycle_code,
    total_frame_n,
    eligible_sample_n,
    respondent_n,
    complete_n,
    count(distinct case when conflict_type <> 'NONE' then conflicting_event_id end) as conflict_count,
    coalesce(bool_or(conflict_type = 'SURVEY_COOLDOWN_COLLISION'), FALSE) as has_survey_cooldown_collision,
    coalesce(bool_or(conflict_type = 'CAMPUS_BREAK_OVERLAP'), FALSE) as has_break_overlap,
    coalesce(bool_or(conflict_type = 'ACADEMIC_MILESTONE_OVERLAP'), FALSE) as has_academic_blackout_overlap,
    string_agg(distinct case when conflict_type <> 'NONE' then conflict_type || ': ' || conflicting_event_name end, ' | ') as conflict_details
from survey_overlaps
group by
    event_instance_id,
    event_id,
    event_name,
    instrument_code,
    campus_code,
    career_code,
    term_code,
    start_date,
    end_date,
    cooldown_days,
    cooldown_end_date,
    calendar_quarter_label,
    fiscal_year_label,
    fiscal_quarter_label,
    planning_cycle_code,
    total_frame_n,
    eligible_sample_n,
    respondent_n,
    complete_n
