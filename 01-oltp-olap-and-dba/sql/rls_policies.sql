-- =============================================================================
-- edu-oss — RBAC & PostgreSQL Row-Level Security (RLS)
-- Enforces college-level FERPA boundaries and isolates Financial Aid / Title IV
-- =============================================================================

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'role_ir_admin') THEN
        CREATE ROLE role_ir_admin NOLOGIN BYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'role_ir_analyst') THEN
        CREATE ROLE role_ir_analyst NOLOGIN NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'role_dean_engineering') THEN
        CREATE ROLE role_dean_engineering NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'role_dean_arts') THEN
        CREATE ROLE role_dean_arts NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'role_finaid_analyst') THEN
        CREATE ROLE role_finaid_analyst NOLOGIN;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ir_admin_user') THEN
        CREATE USER ir_admin_user WITH PASSWORD 'test_ir_pw' IN ROLE role_ir_admin;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ir_analyst_user') THEN
        CREATE USER ir_analyst_user WITH PASSWORD 'test_analyst_pw' IN ROLE role_ir_analyst;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dean_eng_user') THEN
        CREATE USER dean_eng_user WITH PASSWORD 'test_eng_pw' IN ROLE role_dean_engineering;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dean_arts_user') THEN
        CREATE USER dean_arts_user WITH PASSWORD 'test_arts_pw' IN ROLE role_dean_arts;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'finaid_user') THEN
        CREATE USER finaid_user WITH PASSWORD 'test_finaid_pw' IN ROLE role_finaid_analyst;
    END IF;
END
$$;

-- Ensure views execute with the caller's privileges so RLS applies to *_vw queries
ALTER VIEW sis_student_term_record_vw SET (security_invoker = true);
ALTER VIEW sis_student_registrations_vw SET (security_invoker = true);
ALTER VIEW sis_degree_completions_vw SET (security_invoker = true);
ALTER VIEW sis_financial_aid_awards_vw SET (security_invoker = true);

-- Base read grants for institutional roles
REVOKE ALL ON
    sis_financial_aid_awards, sis_financial_aid_awards_vw, sis_financial_aid_events,
    sis_student_charges, sis_student_payments, gl_finance_transactions,
    adv_constituents, adv_gifts_pledges, adv_alumni_outcomes
FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO role_ir_admin, role_ir_analyst, role_dean_engineering, role_dean_arts, role_finaid_analyst;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO role_ir_admin;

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
) ON sis_faculty_appointments TO role_ir_analyst, role_dean_engineering, role_dean_arts;

GRANT SELECT ON
    ref_terms, xw_term_year, ref_term_calendar, ref_academic_calendar_vw,
    ref_ipeds_race_ethnicity, ref_residency_codes, ref_reg_status_codes,
    ref_enrollment_status_codes, ref_grade_codes, ref_campuses, xw_program_plan,
    ref_act_sat_concordance, ref_fte_rules, ref_buildings, ref_rooms, ref_residence_halls,
    sis_person_identity, sis_student_career, sis_student_term_record,
    sis_student_program_plan_stack, sis_course_catalog, sis_class_sections,
    sis_section_instructors, sis_section_meetings, sis_student_cohorts,
    sis_student_holds, sis_advisor_assignments, sis_student_registrations,
    sis_student_term_record_vw, sis_student_registrations_vw
TO role_dean_engineering, role_dean_arts;

GRANT SELECT ON
    ref_terms, xw_term_year, ref_aid_fund_codes, ref_charge_codes, ref_campuses,
    sis_person_identity, sis_student_term_record, sis_student_holds,
    sis_student_charges, sis_student_payments,
    sis_financial_aid_awards, sis_financial_aid_awards_vw, sis_financial_aid_events
TO role_finaid_analyst;

-- Enable Row-Level Security on student, stack, section, registration, faculty, and holds tables
ALTER TABLE sis_student_program_plan_stack ENABLE ROW LEVEL SECURITY;
ALTER TABLE sis_student_term_record ENABLE ROW LEVEL SECURITY;
ALTER TABLE sis_class_sections ENABLE ROW LEVEL SECURITY;
ALTER TABLE sis_student_registrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE sis_faculty_appointments ENABLE ROW LEVEL SECURITY;
ALTER TABLE sis_student_holds ENABLE ROW LEVEL SECURITY;

-- Drop existing policies for idempotency
DROP POLICY IF EXISTS pps_ir_all ON sis_student_program_plan_stack;
DROP POLICY IF EXISTS pps_dean_eng ON sis_student_program_plan_stack;
DROP POLICY IF EXISTS pps_dean_arts ON sis_student_program_plan_stack;

DROP POLICY IF EXISTS str_ir_all ON sis_student_term_record;
DROP POLICY IF EXISTS str_dean_eng ON sis_student_term_record;
DROP POLICY IF EXISTS str_dean_arts ON sis_student_term_record;

DROP POLICY IF EXISTS sec_ir_all ON sis_class_sections;
DROP POLICY IF EXISTS sec_dean_eng ON sis_class_sections;
DROP POLICY IF EXISTS sec_dean_arts ON sis_class_sections;

DROP POLICY IF EXISTS reg_ir_all ON sis_student_registrations;
DROP POLICY IF EXISTS reg_dean_eng ON sis_student_registrations;
DROP POLICY IF EXISTS reg_dean_arts ON sis_student_registrations;

DROP POLICY IF EXISTS fac_ir_all ON sis_faculty_appointments;
DROP POLICY IF EXISTS fac_dean_eng ON sis_faculty_appointments;
DROP POLICY IF EXISTS fac_dean_arts ON sis_faculty_appointments;

DROP POLICY IF EXISTS hold_ir_all ON sis_student_holds;
DROP POLICY IF EXISTS hold_dean_eng ON sis_student_holds;
DROP POLICY IF EXISTS hold_dean_arts ON sis_student_holds;

-- 1. sis_student_program_plan_stack policies
CREATE POLICY pps_ir_all ON sis_student_program_plan_stack
    FOR SELECT TO role_ir_admin, role_ir_analyst USING (true);

CREATE POLICY pps_dean_eng ON sis_student_program_plan_stack
    FOR SELECT TO role_dean_engineering
    USING (EXISTS (
        SELECT 1 FROM xw_program_plan AS x
        WHERE x.program_code = sis_student_program_plan_stack.program_code
          AND x.plan_code = sis_student_program_plan_stack.plan_code
          AND x.subplan_code = sis_student_program_plan_stack.subplan_code
          AND x.college_code = 'ENG'
    ));

CREATE POLICY pps_dean_arts ON sis_student_program_plan_stack
    FOR SELECT TO role_dean_arts
    USING (EXISTS (
        SELECT 1 FROM xw_program_plan AS x
        WHERE x.program_code = sis_student_program_plan_stack.program_code
          AND x.plan_code = sis_student_program_plan_stack.plan_code
          AND x.subplan_code = sis_student_program_plan_stack.subplan_code
          AND x.college_code = 'ARTS'
    ));

-- 2. sis_student_term_record policies
CREATE POLICY str_ir_all ON sis_student_term_record
    FOR SELECT TO role_ir_admin, role_ir_analyst, role_finaid_analyst USING (true);

CREATE POLICY str_dean_eng ON sis_student_term_record
    FOR SELECT TO role_dean_engineering
    USING (EXISTS (
        SELECT 1
        FROM sis_student_program_plan_stack AS pps
        JOIN xw_program_plan AS x
          ON pps.program_code = x.program_code
         AND pps.plan_code = x.plan_code
         AND pps.subplan_code = x.subplan_code
        WHERE pps.person_id = sis_student_term_record.person_id
          AND pps.career_id = sis_student_term_record.career_id
          AND pps.term_code = sis_student_term_record.term_code
          AND x.college_code = 'ENG'
    ));

CREATE POLICY str_dean_arts ON sis_student_term_record
    FOR SELECT TO role_dean_arts
    USING (EXISTS (
        SELECT 1
        FROM sis_student_program_plan_stack AS pps
        JOIN xw_program_plan AS x
          ON pps.program_code = x.program_code
         AND pps.plan_code = x.plan_code
         AND pps.subplan_code = x.subplan_code
        WHERE pps.person_id = sis_student_term_record.person_id
          AND pps.career_id = sis_student_term_record.career_id
          AND pps.term_code = sis_student_term_record.term_code
          AND x.college_code = 'ARTS'
    ));

-- 3. sis_class_sections policies
CREATE POLICY sec_ir_all ON sis_class_sections
    FOR SELECT TO role_ir_admin, role_ir_analyst USING (true);

CREATE POLICY sec_dean_eng ON sis_class_sections
    FOR SELECT TO role_dean_engineering
    USING (EXISTS (
        SELECT 1 FROM sis_course_catalog AS cc
        WHERE cc.course_id = sis_class_sections.course_id
          AND cc.college_code = 'ENG'
    ));

CREATE POLICY sec_dean_arts ON sis_class_sections
    FOR SELECT TO role_dean_arts
    USING (EXISTS (
        SELECT 1 FROM sis_course_catalog AS cc
        WHERE cc.course_id = sis_class_sections.course_id
          AND cc.college_code = 'ARTS'
    ));

-- 4. sis_student_registrations policies
CREATE POLICY reg_ir_all ON sis_student_registrations
    FOR SELECT TO role_ir_admin, role_ir_analyst USING (true);

CREATE POLICY reg_dean_eng ON sis_student_registrations
    FOR SELECT TO role_dean_engineering
    USING (EXISTS (
        SELECT 1
        FROM sis_class_sections AS cs
        JOIN sis_course_catalog AS cc ON cs.course_id = cc.course_id
        WHERE cs.term_code = sis_student_registrations.term_code
          AND cs.crn = sis_student_registrations.crn
          AND cc.college_code = 'ENG'
    ));

CREATE POLICY reg_dean_arts ON sis_student_registrations
    FOR SELECT TO role_dean_arts
    USING (EXISTS (
        SELECT 1
        FROM sis_class_sections AS cs
        JOIN sis_course_catalog AS cc ON cs.course_id = cc.course_id
        WHERE cs.term_code = sis_student_registrations.term_code
          AND cs.crn = sis_student_registrations.crn
          AND cc.college_code = 'ARTS'
    ));

-- 5. sis_faculty_appointments policies (college-scoped; HR salary stays blocked from deans via column/table grants or college RLS)
CREATE POLICY fac_ir_all ON sis_faculty_appointments
    FOR SELECT TO role_ir_admin, role_ir_analyst USING (true);

CREATE POLICY fac_dean_eng ON sis_faculty_appointments
    FOR SELECT TO role_dean_engineering
    USING (primary_college_code = 'ENG');

CREATE POLICY fac_dean_arts ON sis_faculty_appointments
    FOR SELECT TO role_dean_arts
    USING (primary_college_code = 'ARTS');

-- 6. sis_student_holds policies (deans only see holds for students in their college; finaid sees financial holds)
CREATE POLICY hold_ir_all ON sis_student_holds
    FOR SELECT TO role_ir_admin, role_ir_analyst, role_finaid_analyst USING (true);

CREATE POLICY hold_dean_eng ON sis_student_holds
    FOR SELECT TO role_dean_engineering
    USING (EXISTS (
        SELECT 1
        FROM sis_student_program_plan_stack AS pps
        JOIN xw_program_plan AS x
          ON pps.program_code = x.program_code
         AND pps.plan_code = x.plan_code
         AND pps.subplan_code = x.subplan_code
        WHERE pps.person_id = sis_student_holds.person_id
          AND pps.term_code = sis_student_holds.term_code
          AND x.college_code = 'ENG'
    ));

CREATE POLICY hold_dean_arts ON sis_student_holds
    FOR SELECT TO role_dean_arts
    USING (EXISTS (
        SELECT 1
        FROM sis_student_program_plan_stack AS pps
        JOIN xw_program_plan AS x
          ON pps.program_code = x.program_code
         AND pps.plan_code = x.plan_code
         AND pps.subplan_code = x.subplan_code
        WHERE pps.person_id = sis_student_holds.person_id
          AND pps.term_code = sis_student_holds.term_code
          AND x.college_code = 'ARTS'
    ));
