with person_canonical as (
    select
        person_id,
        coalesce(merged_into_person_id, person_id) as canonical_person_id
    from {{ ref('stg_sis__students') }}
),

next_term_persistence as (
    select
        tc.canonical_person_id,
        tc.term_code,
        bool_or(nxt.canonical_person_id is not NULL) as persisted_next_major_term
    from {{ ref('int_student_term_cohort') }} as tc
    left join {{ ref('int_student_term_cohort') }} as nxt
        on
            tc.canonical_person_id = nxt.canonical_person_id
            and nxt.major_term_seq = tc.major_term_seq + 1
            and nxt.counts_in_census is TRUE
    where tc.counts_in_census is TRUE
    group by 1, 2
),

student_feeder as (
    select
        tr.applied_term_code,
        tr.credit_source_type_code,
        coalesce(tr.source_institution_ceeb, 'UNKN') as source_institution_ceeb,
        coalesce(pc.canonical_person_id, tr.person_id) as canonical_person_id,
        sum(coalesce(tr.credits_attempted, 0.0)) as credits_attempted,
        sum(coalesce(tr.credits_accepted, 0.0)) as credits_accepted,
        sum(
            case when tr.is_applied_to_degree is TRUE then coalesce(tr.credits_accepted, 0.0) else 0.0 end
        ) as credits_applied_to_degree
    from {{ ref('stg_sis__transfer_credits') }} as tr
    left join person_canonical as pc
        on tr.person_id = pc.person_id
    group by 1, 2, 3, 4
),

agg as (
    select
        sf.applied_term_code,
        sf.credit_source_type_code,
        sf.source_institution_ceeb,
        count(distinct sf.canonical_person_id) as student_n,
        count(distinct case when ntp.canonical_person_id is not NULL then sf.canonical_person_id end)
            as tracked_cohort_n,
        count(distinct case when ntp.persisted_next_major_term is TRUE then sf.canonical_person_id end)
            as persisted_n,
        sum(sf.credits_attempted) as total_credits_attempted,
        sum(sf.credits_accepted) as total_credits_accepted,
        sum(sf.credits_applied_to_degree) as credits_applied_to_degree
    from student_feeder as sf
    left join next_term_persistence as ntp
        on
            sf.canonical_person_id = ntp.canonical_person_id
            and sf.applied_term_code = ntp.term_code
    group by 1, 2, 3
)

select
    applied_term_code,
    credit_source_type_code,
    source_institution_ceeb,
    {{ ferpa_suppress_count('student_n') }} as student_n_suppressed,
    {{ ferpa_suppression_status('student_n') }} as suppression_status,
    round(total_credits_attempted, 2) as total_credits_attempted,
    round(total_credits_accepted, 2) as total_credits_accepted,
    round(credits_applied_to_degree, 2) as credits_applied_to_degree,
    round(greatest(0.0, total_credits_attempted - total_credits_accepted), 2) as credits_lost_unaccepted,
    round(greatest(0.0, total_credits_accepted - credits_applied_to_degree), 2) as credits_lost_excess_elective,
    round(greatest(0.0, total_credits_attempted - credits_applied_to_degree), 2) as total_credits_lost,
    round(
        greatest(0.0, total_credits_attempted - credits_applied_to_degree) / nullif(student_n, 0),
        2
    ) as avg_credits_lost_per_student,
    round(100.0 * total_credits_accepted / nullif(total_credits_attempted, 0), 2)
        as articulation_efficiency_pct,
    round(100.0 * credits_applied_to_degree / nullif(total_credits_accepted, 0), 2)
        as degree_applicability_pct,
    round(100.0 * credits_applied_to_degree / nullif(total_credits_attempted, 0), 2)
        as net_degree_credit_yield_pct,
    {{ ferpa_suppress_count('persisted_n') }} as transfer_persisted_n_suppressed,
    {{ ferpa_suppress_value('round(100.0 * persisted_n / nullif(tracked_cohort_n, 0), 2)', 'tracked_cohort_n') }}
        as transfer_next_term_persistence_pct
from agg
