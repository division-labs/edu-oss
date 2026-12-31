-- Zero-Download Tabularis (Analyst DuckDB) -> VSCodium Individual-Level Parquet Handoff
-- Run inside Tabularis (`/dba/`, EduOSS Analyst Silver/Snapshots (DuckDB)) to export a
-- pseudonymized individual-level longitudinal retention dataset (FTFT & Transfer Fall cohorts)
-- with zero direct PII (no names, DOBs, emails, or SSNs) and zero local laptop downloads.
-- Immediately readable in VSCodium (`/ide/`) at:
--   /home/eduoss/workspace/exports/student_retention_lifecycle.parquet
--   (also mounted at /app/data/exports/ml/student_retention_lifecycle.parquet)

COPY (
    WITH fall_terms AS (
        SELECT DISTINCT
            term_code,
            academic_year
        FROM main_snapshots.dim_academic_calendar
        WHERE term_season_code = 'FALL'
    ),

    latest_fall AS (
        SELECT MAX(ft.academic_year) AS max_fall_year
        FROM main_silver.int_student_term_cohort AS stc
        INNER JOIN fall_terms AS ft ON stc.term_code = ft.term_code
        WHERE stc.counts_in_census = TRUE
    ),

    entry AS (
        SELECT
            e.person_id,
            e.career_id,
            e.cohort_term_code,
            ft.academic_year AS cohort_year,
            e.cohort_admit_type_code,
            e.entry_campus_code,
            e.entry_college_code,
            CAST(e.is_entry_first_gen AS INTEGER) AS is_first_gen,
            CAST(e.is_entry_pell_eligible AS INTEGER) AS is_pell,
            e.ipeds_race_ethnicity_code,
            e.sex_code,
            t.residency_code,
            t.enrollment_load_code,
            t.attempted_credits,
            t.earned_credits,
            t.term_gpa,
            t.cum_gpa,
            CAST(t.is_sap_early_warning AS INTEGER) AS is_sap_early_warning
        FROM main_silver.int_cohort_entry AS e
        INNER JOIN fall_terms AS ft
            ON e.cohort_term_code = ft.term_code
        CROSS JOIN latest_fall AS lf
        INNER JOIN main_silver.int_student_term_cohort AS t
            ON e.person_id = t.person_id
            AND e.career_id = t.career_id
            AND e.cohort_term_code = t.term_code
        WHERE e.career_code = 'UG'
          AND e.cohort_admit_type_code IN ('FTFT', 'TRNS')
          AND ft.academic_year <= lf.max_fall_year - 1
    ),

    next_fall AS (
        SELECT DISTINCT
            stc.person_id,
            stc.career_id,
            ft.academic_year
        FROM main_silver.int_student_term_cohort AS stc
        INNER JOIN fall_terms AS ft ON stc.term_code = ft.term_code
        WHERE stc.counts_in_census = TRUE
    ),

    prior_ed AS (
        SELECT person_id, MAX(normalized_gpa_4pt) AS hs_gpa
        FROM main_silver.stg_sis__prior_education
        GROUP BY person_id
    ),

    tests AS (
        SELECT person_id, MAX(best_concorded_sat_superscore) AS sat_superscore
        FROM main_silver.int_student_test_superscores
        GROUP BY person_id
    ),

    housing AS (
        SELECT person_id, career_id, term_code, 1 AS on_campus_housing
        FROM main_silver.stg_housing__assignments
        GROUP BY person_id, career_id, term_code
    ),

    xfer AS (
        SELECT person_id, career_id, COALESCE(SUM(credits_accepted), 0.0) AS transfer_credits_accepted
        FROM main_silver.stg_sis__transfer_credits
        GROUP BY person_id, career_id
    ),

    sec_contact AS (
        SELECT
            term_code,
            crn,
            SUM(COALESCE(weekly_contact_hours, 0.0)) AS section_weekly_contact_hours
        FROM main_silver.stg_space__section_meetings
        GROUP BY term_code, crn
    ),

    enr AS (
        SELECT
            r.person_id,
            r.career_id,
            r.term_code,
            COUNT(*) AS n_courses,
            SUM(CASE WHEN r.is_gateway_course THEN 1 ELSE 0 END) AS gateway_n,
            SUM(CASE WHEN r.is_developmental THEN 1 ELSE 0 END) AS dev_n,
            SUM(CASE WHEN r.midterm_grade IN ('D', 'F', 'W', 'WF', 'U') THEN 1 ELSE 0 END) AS midterm_dfw_n,
            SUM(CASE WHEN r.is_dfw THEN 1 ELSE 0 END) AS eot_dfw_n,
            AVG(CASE WHEN r.instructional_method_code = 'ONLN' THEN 1.0 ELSE 0.0 END) AS online_course_share,
            SUM(
                COALESCE(
                    sc.section_weekly_contact_hours,
                    CASE
                        WHEN r.instructional_method_code = 'INPR' THEN COALESCE(r.credit_hours_billed, 3.0)
                        WHEN r.instructional_method_code = 'HYBR' THEN COALESCE(r.credit_hours_billed, 3.0) * 0.5
                        ELSE 0.0
                    END
                )
            ) AS weekly_contact_hours,
            SUM(
                CASE
                    WHEN r.instructional_method_code = 'INPR' THEN COALESCE(sc.section_weekly_contact_hours, r.credit_hours_billed, 3.0)
                    WHEN r.instructional_method_code = 'HYBR' THEN COALESCE(sc.section_weekly_contact_hours, r.credit_hours_billed, 3.0) * 0.5
                    ELSE 0.0
                END
            ) AS in_person_contact_hours
        FROM main_silver.stg_sis__enrollments AS r
        LEFT JOIN sec_contact AS sc
            ON r.term_code = sc.term_code
            AND r.crn = sc.crn
        GROUP BY r.person_id, r.career_id, r.term_code
    )

    SELECT
        sha256(CAST(e.person_id AS VARCHAR) || ':' || CAST(e.career_id AS VARCHAR)) AS student_key,
        e.cohort_year,
        e.cohort_term_code,
        e.cohort_admit_type_code,
        e.entry_campus_code,
        e.entry_college_code,
        COALESCE(e.residency_code, 'UNK') AS residency_code,
        COALESCE(e.enrollment_load_code, 'FT') AS enrollment_load_code,
        e.is_first_gen,
        e.is_pell,
        COALESCE(e.ipeds_race_ethnicity_code, 'UNK') AS ipeds_race_ethnicity_code,
        COALESCE(e.sex_code, 'U') AS sex_code,
        COALESCE(p.hs_gpa, 3.0) AS hs_gpa,
        COALESCE(ts.sat_superscore, 1100.0) AS sat_superscore,
        COALESCE(h.on_campus_housing, 0) AS on_campus_housing,
        COALESCE(x.transfer_credits_accepted, 0.0) AS transfer_credits_accepted,
        COALESCE(e.attempted_credits, 12.0) AS attempted_credits,
        COALESCE(en.n_courses, 4) AS n_courses,
        COALESCE(en.gateway_n, 0) AS gateway_n,
        COALESCE(en.dev_n, 0) AS dev_n,
        COALESCE(en.online_course_share, 0.0) AS online_course_share,
        COALESCE(en.weekly_contact_hours, 0.0) AS weekly_contact_hours,
        COALESCE(en.in_person_contact_hours, 0.0) AS in_person_contact_hours,
        COALESCE(en.midterm_dfw_n, 0) AS midterm_dfw_n,
        COALESCE(e.term_gpa, 2.5) AS term_gpa,
        COALESCE(e.earned_credits, 0.0) / GREATEST(COALESCE(e.attempted_credits, 1.0), 1.0) AS credit_completion_ratio,
        COALESCE(en.eot_dfw_n, 0) AS eot_dfw_n,
        e.is_sap_early_warning,
        CASE WHEN nf.person_id IS NULL THEN 1 ELSE 0 END AS attrited_y2
    FROM entry AS e
    LEFT JOIN next_fall AS nf
        ON e.person_id = nf.person_id
        AND e.career_id = nf.career_id
        AND nf.academic_year = e.cohort_year + 1
    LEFT JOIN prior_ed AS p ON e.person_id = p.person_id
    LEFT JOIN tests AS ts ON e.person_id = ts.person_id
    LEFT JOIN housing AS h
        ON e.person_id = h.person_id
        AND e.career_id = h.career_id
        AND e.cohort_term_code = h.term_code
    LEFT JOIN xfer AS x ON e.person_id = x.person_id AND e.career_id = x.career_id
    LEFT JOIN enr AS en
        ON e.person_id = en.person_id
        AND e.career_id = en.career_id
        AND e.cohort_term_code = en.term_code
    ORDER BY e.cohort_year, student_key
) TO '/exports/ml/student_retention_lifecycle.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);
