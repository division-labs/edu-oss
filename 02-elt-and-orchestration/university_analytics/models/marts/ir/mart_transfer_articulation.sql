with agg as (
    select
        applied_term_code,
        credit_source_type_code,
        coalesce(source_institution_ceeb, 'UNKN') as source_institution_ceeb,
        count(distinct person_id) as student_n,
        sum(credits_attempted) as total_credits_attempted,
        sum(credits_accepted) as total_credits_accepted,
        sum(
            case when is_applied_to_degree then credits_accepted else 0.00 end
        ) as credits_applied_to_degree
    from {{ ref('stg_sis__transfer_credits') }}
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
    round(100.0 * total_credits_accepted / nullif(total_credits_attempted, 0), 2)
        as articulation_efficiency_pct,
    round(100.0 * credits_applied_to_degree / nullif(total_credits_accepted, 0), 2)
        as degree_applicability_pct
from agg
