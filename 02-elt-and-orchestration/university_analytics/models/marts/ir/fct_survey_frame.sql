select
    t.canonical_person_id,
    t.term_code,
    t.career_code,
    t.student_campus_code,
    t.entry_college_code,
    'NSSE_SPRING' as instrument_code,
    30 as cooldown_window_days,
    t.career_code || '_' || t.student_campus_code as stratum_code,
    case
        when s.has_ferpa_directory_opt_out is TRUE then 'FERPA_DIR_OPT_OUT'
        when t.counts_in_census is FALSE then 'NOT_CENSUS_ENROLLED'
    end as exclusion_reason_code,
    coalesce(s.has_ferpa_directory_opt_out is FALSE and t.counts_in_census is TRUE, FALSE) as is_eligible_for_sample
from {{ ref('int_student_term_cohort') }} as t
left join {{ ref('stg_sis__students') }} as s
    on t.canonical_person_id = s.person_id
where
    t.term_code = '{{ var("active_term_code", "20253") }}'
    and t.career_code = 'UG'
