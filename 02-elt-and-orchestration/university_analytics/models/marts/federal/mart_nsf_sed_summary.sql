-- De-identified L2_Internal aggregate summary for NSF Survey of Earned Doctorates (SED)
with agg as (
    select
        award_academic_year,
        cip_code_6,
        primary_field_title,
        primary_support_source,
        case when citizenship_code <> 'US' then 'INTL_NRA' else 'US_PR' end
            as citizenship_group,
        count(distinct canonical_person_id) as doctorates_n,
        round(avg(time_to_degree_years), 2) as median_time_to_degree_years,
        count(
            distinct case
                when postgrad_plan_status in ('EMPLOYED_FT', 'GRAD_SCHOOL') then canonical_person_id
            end
        ) as definite_commitment_n
    from {{ ref('mart_nsf_sed_doctoral_extract') }}
    group by 1, 2, 3, 4, 5
)

select
    award_academic_year,
    cip_code_6,
    primary_field_title,
    primary_support_source,
    citizenship_group,
    median_time_to_degree_years,
    {{ ferpa_suppress_count('doctorates_n') }} as doctorates_n_suppressed,
    {{ ferpa_suppress_count('definite_commitment_n') }} as definite_commitment_n_suppressed,
    {{ ferpa_suppression_status('doctorates_n') }} as suppression_status,
    case
        when doctorates_n >= 10
            then round(100.0 * definite_commitment_n / doctorates_n, 2)
    end as definite_commitment_pct,
    '{{ invocation_id }}' as invocation_id
from agg
