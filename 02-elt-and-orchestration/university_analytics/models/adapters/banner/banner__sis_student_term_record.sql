select
    cast(s.sgbstdn_pidm as bigint) as person_id,
    cast(s.sgbstdn_term_code_eff as varchar) as term_code,
    cast(null as timestamp) as term_withdrawn_at,
    cast(null as varchar) as term_withdrawn_by,
    cast(null as varchar) as term_withdrawal_reason_code,
    cast(null as date) as last_attendance_date,
    cast(0.0 as numeric(6, 2)) as attempted_credits,
    cast(0.0 as numeric(6, 2)) as earned_credits,
    cast(null as numeric(4, 3)) as term_gpa,
    cast(null as numeric(4, 3)) as cum_gpa,
    false as is_pell_eligible,
    cast(null as bigint) as advisor_id,
    true as is_frozen,
    cast(s.sgbstdn_activity_date as timestamp) as frozen_at,
    cast(s.sgbstdn_activity_date as timestamp) as updated_at,
    cast(s.sgbstdn_pidm as bigint) * 100 + case coalesce(s.sgbstdn_levl_code, 'UG')
        when 'UG' then 1
        when 'GR' then 2
        when 'PB' then 3
        when 'LAW' then 4
        when 'MED' then 5
        else 9
    end as career_id,
    coalesce(s.sgbstdn_camp_code, 'CAMP_01') as student_campus_code,
    coalesce(s.sgbstdn_styp_code, 'CONT') as student_type_code,
    coalesce(s.sgbstdn_stst_code, 'EL') as enrollment_status_code,
    coalesce(s.sgbstdn_resd_code, 'IN') as residency_code,
    coalesce(s.sgbstdn_astd_code, 'GOOD') as academic_standing_code,
    coalesce(s.sgbstdn_full_part_ind, 'FT') as enrollment_load_code,
    coalesce(s.sgbstdn_user_id, 'BANNER') as frozen_by
from {{ source('raw_banner', 'sgbstdn') }} as s
