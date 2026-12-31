-- Zero-Download Tabularis (Analyst DuckDB) -> VSCodium Assessment & What-If Parquet Handoff
-- Run inside Tabularis (`/dba/`, EduOSS Analyst Silver/Snapshots (DuckDB)) to export strictly
-- pseudonymized (`sha256`, zero direct PII) datasets for VSCodium (`/ide/`) notebook:
--   workspace/notebooks/03_higher_ed_assessment_survival_and_what_if.ipynb
--
-- Immediately readable inside VSCodium at /home/eduoss/workspace/exports/assessment_*.parquet
-- with zero local laptop downloads and zero raw analyst DB mounts inside VSCodium.

-- 1. Right-censored undergraduate survival cohort (`lifelines` Kaplan-Meier & Cox PH)
COPY (
    WITH latest AS (
        SELECT MAX(major_term_seq) AS max_seq
        FROM main_silver.int_student_term_cohort
        WHERE counts_in_census = TRUE
    ),
    grads AS (
        SELECT DISTINCT person_id FROM main_silver.stg_sis__completions
    ),
    ever_housed AS (
        SELECT DISTINCT person_id FROM main_silver.stg_housing__assignments
    ),
    spans AS (
        SELECT
            sha256(CAST(tc.canonical_person_id AS VARCHAR)) AS student_key,
            COUNT(DISTINCT tc.major_term_seq) AS duration_terms,
            MAX(tc.major_term_seq) AS last_seq,
            MAX(CAST(tc.is_entry_pell_eligible AS INTEGER)) AS is_pell,
            MAX(CAST(tc.is_entry_first_gen AS INTEGER)) AS is_first_gen,
            MAX(CASE WHEN h.person_id IS NOT NULL THEN 1 ELSE 0 END) AS on_campus,
            AVG(COALESCE(tc.attempted_credits, 12.0)) AS avg_attempted_credits,
            MAX(CASE WHEN g.person_id IS NOT NULL THEN 1 ELSE 0 END) AS graduated
        FROM main_silver.int_student_term_cohort AS tc
        LEFT JOIN grads AS g ON tc.person_id = g.person_id
        LEFT JOIN ever_housed AS h ON tc.person_id = h.person_id
        WHERE tc.career_code = 'UG' AND tc.counts_in_census = TRUE
        GROUP BY tc.canonical_person_id
    )
    SELECT
        s.student_key,
        CAST(s.duration_terms AS DOUBLE) AS duration_terms,
        CASE WHEN s.last_seq < l.max_seq AND s.graduated = 0 THEN 1 ELSE 0 END AS stopped_out,
        CASE WHEN s.on_campus = 1 THEN 'On-Campus' ELSE 'Commuter' END AS housing_group,
        CASE WHEN s.is_pell = 1 THEN 'Pell' ELSE 'Non-Pell' END AS pell_group,
        s.is_pell,
        s.is_first_gen,
        s.on_campus,
        s.avg_attempted_credits
    FROM spans AS s
    CROSS JOIN latest AS l
) TO '/exports/ml/assessment_survival_cohort.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);

-- 2. Entry undergraduate cohort for Propensity Score Matching & `dice-ml` What-If Counterfactuals
COPY (
    WITH latest AS (
        SELECT MAX(major_term_seq) AS max_seq
        FROM main_silver.int_student_term_cohort
        WHERE counts_in_census = TRUE
    )
    SELECT
        sha256(CAST(tc.canonical_person_id AS VARCHAR)) AS student_key,
        CASE WHEN h.person_id IS NOT NULL THEN 1 ELSE 0 END AS on_campus,
        CAST(tc.is_entry_pell_eligible AS DOUBLE) AS is_pell,
        CAST(tc.is_entry_first_gen AS DOUBLE) AS is_first_gen,
        CAST(COALESCE(tc.attempted_credits, 12.0) AS DOUBLE) AS attempted_credits,
        CAST(COALESCE(s.hs_gpa, 3.1) AS DOUBLE) AS hs_gpa,
        CAST(tc.term_gpa AS DOUBLE) AS term_gpa,
        tc.college_code,
        CASE WHEN nxt.canonical_person_id IS NOT NULL THEN 1 ELSE 0 END AS persisted_1yr
    FROM main_silver.int_student_term_cohort AS tc
    CROSS JOIN latest AS l
    LEFT JOIN main_silver.stg_housing__assignments AS h
        ON tc.person_id = h.person_id AND tc.term_code = h.term_code
    LEFT JOIN main_silver.stg_sis__students AS s
        ON tc.person_id = s.person_id
    LEFT JOIN main_silver.int_student_term_cohort AS nxt
        ON tc.canonical_person_id = nxt.canonical_person_id
       AND nxt.major_term_seq = tc.major_term_seq + 2
       AND nxt.counts_in_census = TRUE
    WHERE tc.career_code = 'UG'
      AND tc.counts_in_census = TRUE
      AND tc.term_code = tc.cohort_term_code
      AND tc.major_term_seq + 2 <= l.max_seq
) TO '/exports/ml/assessment_entry_cohort.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);

-- 3. Academic probation GPA = 2.0 Sharp Regression Discontinuity sample
COPY (
    WITH latest AS (
        SELECT MAX(major_term_seq) AS max_seq
        FROM main_silver.int_student_term_cohort
        WHERE counts_in_census = TRUE
    )
    SELECT
        CAST(tc.term_gpa AS DOUBLE) AS gpa,
        CASE WHEN nxt.canonical_person_id IS NOT NULL THEN 1.0 ELSE 0.0 END AS persisted
    FROM main_silver.int_student_term_cohort AS tc
    CROSS JOIN latest AS l
    LEFT JOIN main_silver.int_student_term_cohort AS nxt
        ON tc.canonical_person_id = nxt.canonical_person_id
       AND nxt.major_term_seq = tc.major_term_seq + 1
       AND nxt.counts_in_census = TRUE
    WHERE tc.career_code = 'UG'
      AND tc.counts_in_census = TRUE
      AND tc.major_term_seq < l.max_seq
      AND tc.term_gpa BETWEEN 1.0 AND 3.0
) TO '/exports/ml/assessment_probation_rd.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);

-- 4. Multi-year gateway sections (classroom size >= 15 across full lookback window) for HLM / ICC & era trends
COPY (
    WITH term_years AS (
        SELECT DISTINCT
            term_code,
            academic_year
        FROM main_snapshots.dim_academic_calendar
    ),
    sec_counts AS (
        SELECT e.term_code || '-' || e.crn AS section_id
        FROM main_silver.stg_sis__enrollments AS e
        WHERE e.is_gateway_course = TRUE
          AND e.counts_in_census = TRUE
          AND e.counts_in_gpa = TRUE
          AND e.effective_grade_points IS NOT NULL
        GROUP BY 1
        HAVING COUNT(*) >= 15
    )
    SELECT
        e.term_code,
        ty.academic_year,
        CASE
            WHEN ty.academic_year < 2020 THEN 'Pre-COVID'
            WHEN ty.academic_year <= 2021 THEN 'COVID'
            ELSE 'Post-COVID'
        END AS era,
        e.term_code || '-' || e.crn AS section_id,
        CAST(e.effective_grade_points AS DOUBLE) AS grade_pts
    FROM main_silver.stg_sis__enrollments AS e
    INNER JOIN term_years AS ty
        ON e.term_code = ty.term_code
    INNER JOIN sec_counts AS sc
        ON (e.term_code || '-' || e.crn) = sc.section_id
    WHERE e.counts_in_census = TRUE
      AND e.counts_in_gpa = TRUE
      AND e.effective_grade_points IS NOT NULL
) TO '/exports/ml/assessment_gateway_sections.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);

-- 5. Transfer credit articulation & Fall-to-Fall momentum cohort
COPY (
    WITH tr AS (
        SELECT
            person_id,
            MIN(applied_term_code) AS first_term,
            SUM(COALESCE(credits_attempted, 0.0)) AS credits_attempted,
            SUM(COALESCE(credits_accepted, 0.0)) AS credits_accepted,
            SUM(CASE WHEN is_applied_to_degree THEN COALESCE(credits_accepted, 0.0) ELSE 0.0 END) AS credits_applied_to_degree
        FROM main_silver.stg_sis__transfer_credits
        GROUP BY person_id
    ),
    latest AS (
        SELECT MAX(major_term_seq) AS max_seq
        FROM main_silver.int_student_term_cohort
        WHERE counts_in_census = TRUE
    )
    SELECT
        sha256(CAST(tc.canonical_person_id AS VARCHAR)) AS student_key,
        CAST(tr.credits_attempted AS DOUBLE) AS credits_attempted,
        CAST(tr.credits_accepted AS DOUBLE) AS credits_accepted,
        CAST(tr.credits_applied_to_degree AS DOUBLE) AS credits_applied_to_degree,
        CAST(COALESCE(tc.term_gpa, 2.5) AS DOUBLE) AS first_term_gpa,
        CAST(COALESCE(tc.attempted_credits, 12.0) AS DOUBLE) AS first_term_credits,
        CASE WHEN nxt.canonical_person_id IS NOT NULL THEN 1 ELSE 0 END AS persisted_1yr,
        CASE WHEN tc.is_entry_pell_eligible THEN 'Pell' ELSE 'Non-Pell' END AS pell_group
    FROM tr
    INNER JOIN main_silver.int_student_term_cohort AS tc
        ON tr.person_id = tc.person_id AND tr.first_term = tc.term_code
    CROSS JOIN latest AS l
    LEFT JOIN main_silver.int_student_term_cohort AS nxt
        ON tc.canonical_person_id = nxt.canonical_person_id
       AND nxt.major_term_seq = tc.major_term_seq + 2
       AND nxt.counts_in_census = TRUE
    WHERE tc.counts_in_census = TRUE
      AND tc.major_term_seq + 2 <= l.max_seq
) TO '/exports/ml/assessment_transfer_momentum.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);
