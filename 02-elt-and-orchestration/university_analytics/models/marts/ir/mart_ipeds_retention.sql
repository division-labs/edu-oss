with fall_cohorts as (
    select
        cohort_term_code,
        cohort_academic_year,
        entry_college_code,
        is_entry_pell_eligible,
        is_entry_first_gen,
        canonical_person_id,
        term_seq,
        major_term_seq
    from {{ ref('int_student_term_cohort') }}
    where
        term_code = cohort_term_code
        and cohort_term_code like '%3'
        and cohort_admit_type_code = 'FTFT'
        and career_code = 'UG'
        and counts_in_census is TRUE
),

next_fall as (
    select distinct
        canonical_person_id,
        major_term_seq
    from {{ ref('int_student_term_cohort') }}
    where
        counts_in_census is TRUE
        and career_code = 'UG'
),

mature_fall_seqs as (
    select
        major_term_seq,
        max(term_code) as retention_term_code,
        max(academic_year) as retention_academic_year
    from {{ ref('int_student_term_cohort') }}
    where
        counts_in_census is TRUE
        and career_code = 'UG'
    group by 1
),

agg as (
    select
        fc.cohort_term_code,
        fc.cohort_academic_year,
        mfs.retention_term_code,
        mfs.retention_academic_year,
        fc.entry_college_code,
        fc.is_entry_pell_eligible,
        count(distinct fc.canonical_person_id) as cohort_n,
        count(distinct case when nf.canonical_person_id is not NULL then fc.canonical_person_id end) as retained_n
    from fall_cohorts as fc
    inner join mature_fall_seqs as mfs
        on fc.major_term_seq + 2 = mfs.major_term_seq
    left join next_fall as nf
        on
            fc.canonical_person_id = nf.canonical_person_id
            and nf.major_term_seq = fc.major_term_seq + 2
    group by 1, 2, 3, 4, 5, 6
)

select
    cohort_term_code,
    cohort_academic_year,
    retention_term_code,
    retention_academic_year,
    entry_college_code,
    is_entry_pell_eligible,
    {{ ferpa_suppress_count('cohort_n') }} as cohort_n_suppressed,
    {{ ferpa_suppress_count('retained_n') }} as retained_n_suppressed,
    {{ ferpa_suppression_status('cohort_n') }} as suppression_status,
    {{ ferpa_suppress_value('round(100.0 * retained_n / cohort_n, 2)', 'cohort_n') }}
        as retention_rate_pct
from agg
