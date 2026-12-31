{% set min_credits = var('scnc_min_credits_earned', 90) %}
{% set min_gpa = var('scnc_min_gpa', 2.0) %}
{% set microgrant_cap = var('scnc_microgrant_cap_usd', 1500.0) %}
{% set nsc_lookback_days = var('scnc_nsc_active_lookback_days', 180) %}
{% set eligible_careers = var('scnc_eligible_career_codes', ['UG']) %}

with latest_major_term as (
    select max(major_term_seq) as max_major_term_seq
    from {{ ref('int_student_term_cohort') }}
    where
        counts_in_census is TRUE
        and major_term_seq is not NULL
),

person_canonical as (
    select
        person_id,
        coalesce(merged_into_person_id, person_id) as canonical_person_id,
        coalesce(has_ferpa_directory_opt_out, FALSE) as has_ferpa_directory_opt_out
    from {{ ref('stg_sis__students') }}
),

canonical_flags as (
    select
        canonical_person_id,
        bool_or(has_ferpa_directory_opt_out) as has_ferpa_directory_opt_out
    from person_canonical
    group by 1
),

active_enrolled_students as (
    select distinct tc.canonical_person_id
    from {{ ref('int_student_term_cohort') }} as tc
    cross join latest_major_term as lmt
    where
        tc.counts_in_census is TRUE
        and tc.major_term_seq = lmt.max_major_term_seq
),

local_completers as (
    select distinct coalesce(pc.canonical_person_id, c.person_id) as canonical_person_id
    from {{ ref('stg_sis__completions') }} as c
    left join person_canonical as pc
        on c.person_id = pc.person_id
),

nsc_excluded_students as (
    select distinct coalesce(pc.canonical_person_id, n.person_id) as canonical_person_id
    from {{ ref('stg_nsc__outcomes') }} as n
    left join person_canonical as pc
        on n.person_id = pc.person_id
    where
        n.is_external_graduate is TRUE
        or (
            n.is_record_found is TRUE
            and n.enrollment_end_date >= current_date - interval '{{ nsc_lookback_days }} days'
        )
),

transfer_applied as (
    select
        coalesce(pc.canonical_person_id, tr.person_id) as canonical_person_id,
        sum(case when tr.is_applied_to_degree is TRUE then coalesce(tr.credits_accepted, 0.0) else 0.0 end)
            as transfer_applied_credits
    from {{ ref('stg_sis__transfer_credits') }} as tr
    left join person_canonical as pc
        on tr.person_id = pc.person_id
    group by 1
),

last_term_snapshot as (
    select
        tc.canonical_person_id,
        tc.career_code,
        tc.term_code as last_enrolled_term_code,
        tc.major_term_seq as last_major_term_seq,
        tc.student_campus_code,
        tc.cum_gpa,
        coalesce(tc.college_code, tc.entry_college_code, 'UNKN') as college_code,
        coalesce(tc.dept_code, 'UNKN') as dept_code,
        coalesce(tc.program_code, 'UNKN') as program_code,
        coalesce(tc.plan_code, 'UNKN') as plan_code,
        coalesce(tc.cum_inst_earned_credits, 0.0) as cum_inst_earned_credits
    from {{ ref('int_student_term_cohort') }} as tc
    where
        tc.counts_in_census is TRUE
        and tc.career_code in (
            {% for career in eligible_careers %}
                '{{ career }}'{% if not loop.last %}, {% endif %}
            {% endfor %}
        )
    qualify row_number() over (
        partition by tc.canonical_person_id
        order by tc.term_seq desc nulls last, tc.major_term_seq desc nulls last
    ) = 1
),

active_holds as (
    select
        coalesce(pc.canonical_person_id, h.person_id) as canonical_person_id,
        sum(
            case
                when h.hold_category = 'FINANCIAL' then coalesce(h.amount_owed_usd, 0.0)
                else 0.0
            end
        ) as active_bursar_balance_usd,
        bool_or(coalesce(h.blocks_registration, FALSE)) as has_registration_block_hold,
        bool_or(h.hold_category <> 'FINANCIAL' and coalesce(h.blocks_registration, FALSE))
            as has_non_financial_block_hold
    from {{ ref('stg_sis__student_holds') }} as h
    left join person_canonical as pc
        on h.person_id = pc.person_id
    where h.is_currently_active is TRUE
    group by 1
),

recent_contact_cooldown as (
    select distinct sr.canonical_person_id
    from {{ ref('fct_survey_responses') }} as sr
    inner join {{ ref('fct_survey_frame') }} as sf
        on
            sr.canonical_person_id = sf.canonical_person_id
            and sr.term_code = sf.term_code
            and sr.instrument_code = sf.instrument_code
    where sf.cooldown_window_days >= {{ var('scnc_contact_cooldown_days', 30) }}
),

candidates as (
    select
        lt.canonical_person_id,
        px.person_research_hash,
        lt.last_enrolled_term_code,
        lt.career_code,
        lt.student_campus_code,
        lt.college_code,
        lt.dept_code,
        lt.program_code,
        lt.plan_code,
        lt.cum_gpa,
        greatest(1, coalesce(lmt.max_major_term_seq - lt.last_major_term_seq, 1)) as terms_stopped_out,
        round(lt.cum_inst_earned_credits, 2) as cum_inst_earned_credits,
        round(coalesce(ta.transfer_applied_credits, 0.0), 2) as transfer_applied_credits,
        round(lt.cum_inst_earned_credits + coalesce(ta.transfer_applied_credits, 0.0), 2) as total_earned_credits,
        round(coalesce(ah.active_bursar_balance_usd, 0.0), 2) as active_bursar_balance_usd,
        coalesce(ah.has_registration_block_hold, FALSE) as has_registration_block_hold,
        coalesce(ah.has_non_financial_block_hold, FALSE) as has_non_financial_block_hold,
        coalesce(cf.has_ferpa_directory_opt_out, FALSE) as has_ferpa_directory_opt_out,
        (rc.canonical_person_id is not NULL) as in_contact_cooldown_30d
    from last_term_snapshot as lt
    cross join latest_major_term as lmt
    left join active_enrolled_students as ae
        on lt.canonical_person_id = ae.canonical_person_id
    left join local_completers as lc
        on lt.canonical_person_id = lc.canonical_person_id
    left join nsc_excluded_students as ne
        on lt.canonical_person_id = ne.canonical_person_id
    left join transfer_applied as ta
        on lt.canonical_person_id = ta.canonical_person_id
    left join active_holds as ah
        on lt.canonical_person_id = ah.canonical_person_id
    left join canonical_flags as cf
        on lt.canonical_person_id = cf.canonical_person_id
    left join recent_contact_cooldown as rc
        on lt.canonical_person_id = rc.canonical_person_id
    left join {{ ref('int_person_pseudonym_crosswalk') }} as px
        on lt.canonical_person_id = px.canonical_person_id
    where
        ae.canonical_person_id is NULL
        and lc.canonical_person_id is NULL
        and ne.canonical_person_id is NULL
        and (lt.cum_inst_earned_credits + coalesce(ta.transfer_applied_credits, 0.0)) >= {{ min_credits }}
        and lt.cum_gpa >= {{ min_gpa }}
)

select
    canonical_person_id,
    person_research_hash,
    last_enrolled_term_code,
    terms_stopped_out,
    career_code,
    student_campus_code,
    college_code,
    dept_code,
    program_code,
    plan_code,
    cum_inst_earned_credits,
    transfer_applied_credits,
    total_earned_credits,
    cum_gpa,
    active_bursar_balance_usd,
    has_registration_block_hold,
    has_ferpa_directory_opt_out,
    in_contact_cooldown_30d,
    (
        active_bursar_balance_usd > 0.0
        and active_bursar_balance_usd < {{ microgrant_cap }}
    ) as is_small_balance_blocker,
    case
        when active_bursar_balance_usd > 0.0 and active_bursar_balance_usd < {{ microgrant_cap }}
            then 'SMALL_BALANCE_UNDER_CAP'
        when active_bursar_balance_usd >= {{ microgrant_cap }}
            then 'LARGE_BALANCE_AT_OR_ABOVE_CAP'
        when has_non_financial_block_hold is TRUE
            then 'NON_FINANCIAL_HOLD'
        else 'NO_HOLD'
    end as bursar_blocker_band,
    case
        when has_ferpa_directory_opt_out is TRUE then 'FERPA_DIR_OPT_OUT'
        when in_contact_cooldown_30d is TRUE then 'CONTACT_COOLDOWN_30D'
        else 'ELIGIBLE'
    end as outreach_exclusion_reason,
    (
        has_ferpa_directory_opt_out is FALSE
        and in_contact_cooldown_30d is FALSE
    ) as is_contact_eligible
from candidates
