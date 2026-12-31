with agg as (
    select
        last_enrolled_term_code,
        college_code,
        dept_code,
        program_code,
        bursar_blocker_band,
        is_contact_eligible,
        count(distinct canonical_person_id) as near_completer_n,
        round(avg(total_earned_credits), 2) as avg_earned_credits,
        round(avg(cum_gpa), 3) as avg_cum_gpa,
        round(avg(terms_stopped_out), 2) as avg_terms_stopped_out,
        round(sum(active_bursar_balance_usd), 2) as total_bursar_balance_usd,
        round(
            sum(case when is_small_balance_blocker is TRUE then active_bursar_balance_usd else 0.0 end),
            2
        ) as small_balance_microgrant_cost_usd
    from {{ ref('fct_scnc_outreach_queue') }}
    group by 1, 2, 3, 4, 5, 6
)

select
    last_enrolled_term_code,
    college_code,
    dept_code,
    program_code,
    bursar_blocker_band,
    is_contact_eligible,
    {{ ferpa_suppress_count('near_completer_n') }} as near_completer_n_suppressed,
    {{ ferpa_suppression_status('near_completer_n') }} as suppression_status,
    {{ ferpa_suppress_value('avg_earned_credits', 'near_completer_n') }} as avg_earned_credits,
    {{ ferpa_suppress_value('avg_cum_gpa', 'near_completer_n') }} as avg_cum_gpa,
    {{ ferpa_suppress_value('avg_terms_stopped_out', 'near_completer_n') }} as avg_terms_stopped_out,
    {{ ferpa_suppress_value('total_bursar_balance_usd', 'near_completer_n') }} as total_bursar_balance_usd,
    {{ ferpa_suppress_value('small_balance_microgrant_cost_usd', 'near_completer_n') }}
        as small_balance_microgrant_cost_usd
from agg
