select
    r.person_id,
    r.career_id,
    r.term_code,
    r.crn,
    cs.course_id,
    cc.subject_code,
    cc.course_number,
    cc.course_title,
    cc.college_code,
    cc.dept_code,
    cc.course_level_code,
    cc.cip_code_6,
    cc.is_gateway_course,
    cc.is_gen_ed,
    cc.is_developmental,
    cs.class_campus_code,
    cs.instructional_method_code,
    cs.component_code,
    cs.is_primary_component,
    cs.session_code,
    cs.combined_section_id,
    cs.is_combined_primary,
    r.reg_status_code,
    rs.counts_as_enrolled,
    rs.counts_in_census,
    rs.counts_as_withdrawal,
    r.credit_hours_billed,
    r.grade_mode_code,
    r.midterm_grade,
    r.final_grade,
    r.amended_grade,
    r.amended_grade_at,
    r.amended_grade_by,
    gc.grade_points as effective_grade_points,
    gc.counts_in_gpa,
    gc.counts_as_earned,
    r.repeat_status_code,
    r.enrolled_at,
    r.dropped_at,
    r.withdrawn_at,
    r.last_attendance_date,
    r.is_frozen,
    (r.grade_mode_code = 'PF') as is_pass_fail,
    coalesce(r.amended_grade, r.final_grade) as effective_final_grade,
    (r.amended_grade is not NULL) as is_grade_amended,
    (coalesce(gc.counts_as_dfw, FALSE) or rs.counts_as_withdrawal) as is_dfw
from {{ source('raw_sis', 'sis_student_registrations') }} as r
inner join {{ source('raw_sis', 'sis_class_sections') }} as cs
    on r.term_code = cs.term_code and r.crn = cs.crn
inner join {{ source('raw_sis', 'sis_course_catalog') }} as cc
    on cs.course_id = cc.course_id
left join {{ source('raw_sis', 'ref_reg_status_codes') }} as rs
    on r.reg_status_code = rs.reg_status_code
left join {{ source('raw_sis', 'ref_grade_codes') }} as gc
    on coalesce(r.amended_grade, r.final_grade) = gc.grade_code
