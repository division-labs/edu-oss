-- =============================================================================
-- edu-oss — Per-Analyst Non-Superuser PostgreSQL RBAC Provisioning (Issue #62)
-- Run as PostgreSQL DBA (sis_admin) after rls_policies.sql to provision
-- individual analyst logins without SUPERUSER or BYPASSRLS privileges.
-- Usage example (psql -v analyst_user=jdoe -v analyst_pw='...' -f analyst_rbac_roles.sql):
--   Or inspect/adapt the template block below for named campus IR analysts.
-- =============================================================================

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'role_ir_analyst') THEN
        CREATE ROLE role_ir_analyst NOLOGIN NOBYPASSRLS;
    END IF;
END
$$;

ALTER ROLE role_ir_analyst SET statement_timeout = '30s';

GRANT USAGE ON SCHEMA public TO role_ir_analyst;
GRANT SELECT ON
    ref_terms, xw_term_year, ref_term_calendar, ref_academic_calendar_vw,
    ref_ipeds_race_ethnicity, ref_residency_codes, ref_reg_status_codes,
    ref_enrollment_status_codes, ref_grade_codes, ref_campuses, xw_program_plan,
    ref_act_sat_concordance, ref_fte_rules, ref_buildings, ref_rooms, ref_residence_halls,
    sis_person_identity, sis_student_career, sis_student_term_record,
    sis_student_program_plan_stack, sis_course_catalog, sis_class_sections,
    sis_section_instructors, sis_section_meetings, sis_student_cohorts,
    sis_student_holds, sis_advisor_assignments, sis_student_registrations,
    sis_degree_completions, sis_admissions_applications, sis_transfer_credits,
    sis_student_test_scores, sis_student_prior_education,
    sis_student_term_record_vw, sis_student_registrations_vw, sis_degree_completions_vw
TO role_ir_analyst;

GRANT SELECT (
    person_id, term_code, appointment_campus_code, primary_dept_code,
    primary_college_code, rank_code, tenure_status_code, highest_degree_code,
    fte_allocation, contract_months, ipeds_hr_category, is_adjunct
) ON sis_faculty_appointments TO role_ir_analyst;

GRANT USAGE ON SCHEMA ir_analyst TO role_ir_analyst;
GRANT SELECT ON ALL TABLES IN SCHEMA ir_analyst TO role_ir_analyst;

-- Template for provisioning an individual named analyst (replace username & rotate password):
-- CREATE USER analyst_jdoe WITH PASSWORD 'REPLACE_WITH_STRONG_PASSWORD' IN ROLE role_ir_analyst;
-- ALTER ROLE analyst_jdoe SET statement_timeout = '30s';
-- Then add `"analyst_jdoe" "SCRAM-SHA-256$..."` to PgBouncer userlist.txt via:
--   python deploy/pgbouncer/generate_userlist.py
