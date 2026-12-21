with next_major_term as (
    select
        tc.person_id,
        tc.career_id,
        tc.term_code,
        tc.major_term_seq,
        tc.college_code,
        tc.is_pell_eligible,
        tc.term_gpa,
        (nxt.canonical_person_id is not NULL) as persisted_next_major_term
    from {{ ref('int_student_term_cohort') }} as tc
    left join {{ ref('int_student_term_cohort') }} as nxt
        on
            tc.canonical_person_id = nxt.canonical_person_id
            and nxt.major_term_seq = tc.major_term_seq + 1
            and nxt.counts_in_census is TRUE
    where tc.counts_in_census is TRUE
),

active_holds as (
    select
        person_id,
        term_code,
        hold_type_code,
        hold_category,
        max(amount_owed_usd) as max_owed_usd,
        bool_or(blocks_registration) as has_reg_block_hold
    from {{ ref('stg_sis__student_holds') }}
    where blocks_registration is TRUE
    group by 1, 2, 3, 4
),

agg as (
    select
        nmt.term_code,
        nmt.college_code,
        nmt.is_pell_eligible,
        coalesce(ah.hold_type_code, 'NONE') as hold_type_code,
        coalesce(ah.hold_category, 'NONE') as hold_category,
        count(distinct nmt.person_id) as student_n,
        count(
            distinct case when nmt.persisted_next_major_term then nmt.person_id end
        ) as persisted_n,
        round(avg(ah.max_owed_usd), 2) as avg_hold_balance_owed_usd,
        round(avg(nmt.term_gpa), 3) as avg_term_gpa
    from next_major_term as nmt
    left join active_holds as ah
        on nmt.person_id = ah.person_id and nmt.term_code = ah.term_code
    group by 1, 2, 3, 4, 5
)

select
    term_code,
    college_code,
    hold_type_code,
    hold_category,
    is_pell_eligible,
    avg_hold_balance_owed_usd,
    avg_term_gpa,
    {{ ferpa_suppress_count('student_n') }} as student_n_suppressed,
    {{ ferpa_suppress_count('persisted_n') }} as persisted_n_suppressed,
    {{ ferpa_suppression_status('student_n') }} as suppression_status,
    {{ ferpa_suppress_value('round(100.0 * persisted_n / student_n, 2)', 'student_n') }}
        as next_term_persistence_pct
from agg
