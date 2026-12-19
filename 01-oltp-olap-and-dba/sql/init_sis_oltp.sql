-- =============================================================================
-- edu-oss — Server 1: Wide 3NF OLTP SIS Schema
-- Target Engine: PostgreSQL 16 (with pg_stat_statements & wal_level=logical)
-- Note: Baseline reference columns; institutional business needs will necessitate others.
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

-- -----------------------------------------------------------------------------
-- 0. Shared automatic audit trigger function (PostgreSQL NOW()/SESSION_USER + upstream source_user_id)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION set_audit_columns()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        NEW.created_at = COALESCE(NEW.created_at, NOW());
        NEW.created_by = COALESCE(NEW.created_by, NEW.source_user_id, SESSION_USER);
    END IF;
    NEW.updated_at = NOW();
    NEW.updated_by = SESSION_USER;
    NEW.source_user_id = COALESCE(NEW.source_user_id, SESSION_USER);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- -----------------------------------------------------------------------------
-- 1. Reference Lookup & Crosswalk Tables
-- -----------------------------------------------------------------------------
CREATE TABLE ref_terms (
    term_code           VARCHAR(6) PRIMARY KEY,
    term_desc           VARCHAR(50) NOT NULL,
    term_season_code    VARCHAR(4) NOT NULL CHECK (term_season_code IN ('SPRG', 'SUMM', 'FALL')),
    academic_year       SMALLINT NOT NULL,
    academic_year_label VARCHAR(9) NOT NULL,
    aid_year            SMALLINT NOT NULL,
    aid_year_label      VARCHAR(9) NOT NULL,
    term_seq            SMALLINT NOT NULL UNIQUE,
    major_term_seq      SMALLINT UNIQUE,
    is_summer_term      BOOLEAN NOT NULL DEFAULT FALSE
);

-- Articulates how each term_code maps to institutional/statutory year definitions (ACAD, FINAID, IPEDS, STATE)
CREATE TABLE xw_term_year (
    term_code           VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    year_type_code      VARCHAR(8) NOT NULL CHECK (year_type_code IN ('ACAD', 'FINAID', 'IPEDS', 'STATE')),
    year                SMALLINT NOT NULL,
    year_label          VARCHAR(9) NOT NULL,
    PRIMARY KEY (term_code, year_type_code)
);

-- Career-specific academic calendars (e.g., LAW/MED vs. UG/GR) with contiguous coverage windows
CREATE TABLE ref_term_calendar (
    term_code            VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    career_code          VARCHAR(4) NOT NULL CHECK (career_code IN ('UG', 'GR', 'PB', 'LAW', 'MED', 'ND')),
    coverage_start_date  DATE NOT NULL,
    coverage_end_date    DATE NOT NULL,
    start_date           DATE NOT NULL,
    add_drop_deadline    DATE NOT NULL,
    census_date          DATE NOT NULL,
    midterm_date         DATE NOT NULL,
    withdrawal_deadline  DATE NOT NULL,
    end_date             DATE NOT NULL,
    PRIMARY KEY (term_code, career_code),
    CHECK (coverage_start_date <= start_date AND start_date <= add_drop_deadline
       AND add_drop_deadline <= census_date AND census_date <= midterm_date
       AND midterm_date <= withdrawal_deadline AND withdrawal_deadline <= end_date
       AND end_date <= coverage_end_date)
);

-- Complete daily date spine per career for O(1) date -> term_code, fiscal_year & days_from_census lookup
CREATE OR REPLACE VIEW ref_academic_calendar_vw AS
SELECT
    d::DATE AS calendar_date,
    tc.career_code,
    tc.term_code,
    t.term_season_code,
    t.academic_year,
    t.academic_year_label,
    t.aid_year,
    t.aid_year_label,
    t.term_seq,
    t.major_term_seq,
    EXTRACT(YEAR FROM d)::SMALLINT AS calendar_year,
    EXTRACT(QUARTER FROM d)::SMALLINT AS calendar_quarter,
    (CASE
        WHEN EXTRACT(MONTH FROM d) >= 7 THEN (EXTRACT(YEAR FROM d)::INT + 1)::SMALLINT
        ELSE EXTRACT(YEAR FROM d)::SMALLINT
    END) AS fiscal_year,
    ('FY' || RIGHT((CASE
        WHEN EXTRACT(MONTH FROM d) >= 7 THEN EXTRACT(YEAR FROM d)::INT + 1
        ELSE EXTRACT(YEAR FROM d)::INT
    END)::TEXT, 2)) AS fiscal_year_label,
    ((((EXTRACT(MONTH FROM d)::INT - 7 + 12) % 12) / 3) + 1)::SMALLINT AS fiscal_quarter,
    ('IP-FY' || RIGHT((CASE
        WHEN EXTRACT(MONTH FROM d) >= 7 THEN EXTRACT(YEAR FROM d)::INT + 1
        ELSE EXTRACT(YEAR FROM d)::INT
    END)::TEXT, 2)) AS planning_cycle_code,
    (d::DATE - tc.start_date) + 1 AS term_day_number,
    (d::DATE - tc.census_date) AS days_from_census,
    CASE
        WHEN d::DATE < tc.start_date         THEN 'PRE_TERM'
        WHEN d::DATE <= tc.add_drop_deadline THEN 'ADD_DROP'
        WHEN d::DATE <= tc.end_date          THEN 'IN_TERM'
        ELSE 'BREAK'
    END AS term_phase_code,
    (d::DATE BETWEEN tc.start_date AND tc.end_date AND EXTRACT(ISODOW FROM d) < 6) AS is_instructional_day,
    (d::DATE = tc.census_date) AS is_census_day
FROM ref_term_calendar AS tc
INNER JOIN ref_terms AS t
    ON tc.term_code = t.term_code
CROSS JOIN LATERAL generate_series(tc.coverage_start_date, tc.coverage_end_date, INTERVAL '1 day') AS d;

CREATE TABLE ref_ipeds_race_ethnicity (
    ipeds_race_ethnicity_code SMALLINT PRIMARY KEY,
    ipeds_category_label      VARCHAR(60) NOT NULL,
    is_urm                    BOOLEAN NOT NULL,
    reporting_order           SMALLINT NOT NULL
);

CREATE TABLE ref_residency_codes (
    residency_code             VARCHAR(4) NOT NULL,
    effective_from_term        VARCHAR(6) NOT NULL DEFAULT '20183',
    effective_to_term          VARCHAR(6),
    residency_desc             VARCHAR(60) NOT NULL,
    state_slds_residency_code  CHAR(1) NOT NULL,
    tuition_rate_tier          VARCHAR(16) NOT NULL,
    is_in_state_pbf_eligible   BOOLEAN NOT NULL,
    PRIMARY KEY (residency_code, effective_from_term),
    CHECK (effective_to_term IS NULL OR effective_to_term >= effective_from_term)
);

CREATE TABLE ref_reg_status_codes (
    reg_status_code       VARCHAR(2) PRIMARY KEY,
    reg_status_desc       VARCHAR(60) NOT NULL,
    counts_as_enrolled    BOOLEAN NOT NULL,
    counts_in_census      BOOLEAN NOT NULL,
    counts_as_withdrawal  BOOLEAN NOT NULL,
    is_active_registration BOOLEAN NOT NULL
);

CREATE TABLE ref_grade_codes (
    grade_code            VARCHAR(2) PRIMARY KEY,
    grade_desc            VARCHAR(40) NOT NULL,
    grade_points          NUMERIC(4, 2),
    counts_in_gpa         BOOLEAN NOT NULL,
    counts_as_earned      BOOLEAN NOT NULL,
    counts_as_dfw         BOOLEAN NOT NULL,
    is_pass_fail          BOOLEAN NOT NULL DEFAULT FALSE,
    is_incomplete         BOOLEAN NOT NULL DEFAULT FALSE,
    is_audit              BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE ref_enrollment_status_codes (
    enrollment_status_code VARCHAR(6) PRIMARY KEY,
    enrollment_status_desc VARCHAR(60) NOT NULL,
    counts_as_enrolled     BOOLEAN NOT NULL,
    counts_in_census       BOOLEAN NOT NULL,
    is_term_withdrawal     BOOLEAN NOT NULL
);

-- Fixed-width 14-char positional fund code (AAAA-BBBB-0001) + decoupled FDM hierarchy & GL ledger tags
CREATE TABLE ref_aid_fund_codes (
    fund_code              VARCHAR(14) PRIMARY KEY,
    fund_group_code        VARCHAR(18) NOT NULL,
    parent_fund_group_code VARCHAR(24) NOT NULL,
    gl_fund_type_code      VARCHAR(20) NOT NULL CHECK (gl_fund_type_code IN (
        'UNRESTRICTED_OP', 'RESTRICTED_ENDOW', 'FEDERAL_SPONSORED', 'STATE_APPROPRIATED', 'AGENCY'
    )),
    cost_center_code       VARCHAR(16) NOT NULL,
    funding_pool_code      VARCHAR(16) NOT NULL,
    effective_from_term    VARCHAR(6) NOT NULL DEFAULT '20183',
    effective_to_term      VARCHAR(6),
    fund_title             VARCHAR(100) NOT NULL,
    fund_source_code       VARCHAR(6) NOT NULL,
    fund_type_code         VARCHAR(6) NOT NULL,
    ipeds_aid_category     VARCHAR(24) NOT NULL,
    reporting_sort_order   INTEGER NOT NULL,
    is_title_iv            BOOLEAN NOT NULL DEFAULT FALSE,
    is_need_based          BOOLEAN NOT NULL DEFAULT FALSE,
    is_merit_based         BOOLEAN NOT NULL DEFAULT FALSE,
    is_pell_grant          BOOLEAN NOT NULL DEFAULT FALSE,
    CHECK (effective_to_term IS NULL OR effective_to_term >= effective_from_term)
);

CREATE TABLE ref_campuses (
    campus_code           VARCHAR(8) PRIMARY KEY,
    campus_name           VARCHAR(80) NOT NULL,
    institution_code      VARCHAR(12) NOT NULL,
    ipeds_unitid          CHAR(6) NOT NULL,
    opeid                 CHAR(8),
    state_campus_code     VARCHAR(12),
    is_main_campus        BOOLEAN NOT NULL DEFAULT FALSE,
    is_online_campus      BOOLEAN NOT NULL DEFAULT FALSE,
    is_active             BOOLEAN NOT NULL DEFAULT TRUE
);

-- Effective-dated tuition & fee rate schedule for Net Tuition Revenue (NTR = Gross Tuition/Fees - Institutional Aid/Waivers)
CREATE TABLE ref_tuition_rates (
    career_code           VARCHAR(4) NOT NULL CHECK (career_code IN ('UG', 'GR', 'PB', 'LAW', 'MED', 'ND')),
    residency_code        VARCHAR(4) NOT NULL,
    student_campus_code   VARCHAR(8) NOT NULL DEFAULT '*',
    effective_from_term   VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    effective_to_term     VARCHAR(6) REFERENCES ref_terms(term_code),
    per_credit_rate       NUMERIC(10, 2) NOT NULL CHECK (per_credit_rate >= 0),
    fulltime_flat_rate    NUMERIC(10, 2) CHECK (fulltime_flat_rate IS NULL OR fulltime_flat_rate >= 0),
    fulltime_credit_floor NUMERIC(4, 2) NOT NULL DEFAULT 12.00 CHECK (fulltime_credit_floor > 0),
    mandatory_fee_per_term NUMERIC(10, 2) NOT NULL DEFAULT 0.00 CHECK (mandatory_fee_per_term >= 0),
    PRIMARY KEY (career_code, residency_code, student_campus_code, effective_from_term),
    CHECK (effective_to_term IS NULL OR effective_to_term >= effective_from_term)
);

CREATE TABLE xw_program_plan (
    program_code              VARCHAR(16) NOT NULL,
    plan_code                 VARCHAR(16) NOT NULL,
    subplan_code              VARCHAR(16) NOT NULL DEFAULT '',
    campus_code               VARCHAR(8) NOT NULL DEFAULT '*',
    effective_from_term       VARCHAR(6) NOT NULL DEFAULT '20183',
    effective_to_term         VARCHAR(6),
    program_title             VARCHAR(100) NOT NULL,
    plan_title                VARCHAR(100) NOT NULL,
    plan_type_code            VARCHAR(4) NOT NULL CHECK (plan_type_code IN ('MAJ', 'MIN', 'CONC', 'CERT', 'SPEC')),
    subplan_title             VARCHAR(100),
    degree_code               VARCHAR(6) NOT NULL,
    ipeds_award_level_code    VARCHAR(4) NOT NULL,
    college_code              VARCHAR(6) NOT NULL,
    dept_code                 VARCHAR(10) NOT NULL,
    cip_code_6                CHAR(7) NOT NULL,
    cip_title                 VARCHAR(120) NOT NULL,
    cip_version_year          SMALLINT NOT NULL DEFAULT 2020,
    is_dhs_stem_designated    BOOLEAN NOT NULL DEFAULT FALSE,
    is_stem_pbf_eligible      BOOLEAN NOT NULL DEFAULT FALSE,
    state_program_code        VARCHAR(16),
    hegis_code                CHAR(4),
    accreditation_body_code   VARCHAR(12),
    primary_soc_code          CHAR(7),
    offering_status_code      VARCHAR(4) NOT NULL DEFAULT 'ACTV' CHECK (offering_status_code IN ('ACTV', 'TOUT', 'INAC', 'EOL')),
    PRIMARY KEY (program_code, plan_code, subplan_code, campus_code, effective_from_term),
    CHECK (effective_to_term IS NULL OR effective_to_term >= effective_from_term)
);

-- Parameterized Full-Time Equivalent (FTE) calculation rules across statutory/budget methodologies
-- Separates headcount-based (IPEDS EF, CDS B1/I-3) from credit-hour-based (IPEDS E12, State/Budget SCH) FTE
CREATE TABLE ref_fte_rules (
    fte_methodology_code      VARCHAR(24) NOT NULL,
    career_code               VARCHAR(4) NOT NULL CHECK (career_code IN ('UG', 'GR', 'PB', 'LAW', 'MED', 'ND')),
    calendar_system           VARCHAR(12) NOT NULL DEFAULT 'SEMESTER' CHECK (calendar_system IN ('SEMESTER', 'QUARTER')),
    basis_type                VARCHAR(24) NOT NULL CHECK (basis_type IN ('HEADCOUNT_FACTOR', 'TERM_CREDIT_CAP', 'TERM_SCH_DIVISOR', 'ANNUAL_SCH_DIVISOR')),
    fulltime_credit_threshold NUMERIC(4, 2) NOT NULL CHECK (fulltime_credit_threshold > 0),
    parttime_headcount_factor NUMERIC(8, 6),
    credit_divisor            NUMERIC(5, 2) NOT NULL CHECK (credit_divisor > 0),
    cap_ft_at_one             BOOLEAN NOT NULL DEFAULT TRUE,
    include_non_degree        BOOLEAN NOT NULL DEFAULT TRUE,
    exclude_audit_credits     BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (fte_methodology_code, career_code, calendar_system)
);

INSERT INTO ref_fte_rules (
    fte_methodology_code, career_code, calendar_system, basis_type,
    fulltime_credit_threshold, parttime_headcount_factor, credit_divisor,
    cap_ft_at_one, include_non_degree, exclude_audit_credits
) VALUES
    -- 1. NCES IPEDS Fall Enrollment (4-Year Public EF factors: UG PT=0.403543, GR PT=0.361702)
    ('IPEDS_EF_4YR_PUB',  'UG',  'SEMESTER', 'HEADCOUNT_FACTOR',   12.00, 0.403543, 12.00, TRUE, TRUE,  TRUE),
    ('IPEDS_EF_4YR_PUB',  'GR',  'SEMESTER', 'HEADCOUNT_FACTOR',    9.00, 0.361702,  9.00, TRUE, TRUE,  TRUE),
    ('IPEDS_EF_4YR_PUB',  'PB',  'SEMESTER', 'HEADCOUNT_FACTOR',    9.00, 0.361702,  9.00, TRUE, TRUE,  TRUE),
    ('IPEDS_EF_4YR_PUB',  'LAW', 'SEMESTER', 'HEADCOUNT_FACTOR',   12.00, 0.361702, 12.00, TRUE, TRUE,  TRUE),
    ('IPEDS_EF_4YR_PUB',  'MED', 'SEMESTER', 'HEADCOUNT_FACTOR',   12.00, 0.361702, 12.00, TRUE, TRUE,  TRUE),
    ('IPEDS_EF_4YR_PUB',  'ND',  'SEMESTER', 'HEADCOUNT_FACTOR',   12.00, 0.403543, 12.00, TRUE, TRUE,  TRUE),
    -- 2. Common Data Set (CDS B1 / I-2) Standard 1/3 PT Rule (degree-seeking focus)
    ('CDS_ONE_THIRD',     'UG',  'SEMESTER', 'HEADCOUNT_FACTOR',   12.00, 0.333333, 12.00, TRUE, FALSE, TRUE),
    ('CDS_ONE_THIRD',     'GR',  'SEMESTER', 'HEADCOUNT_FACTOR',    9.00, 0.333333,  9.00, TRUE, FALSE, TRUE),
    ('CDS_ONE_THIRD',     'PB',  'SEMESTER', 'HEADCOUNT_FACTOR',    9.00, 0.333333,  9.00, TRUE, FALSE, TRUE),
    ('CDS_ONE_THIRD',     'ND',  'SEMESTER', 'HEADCOUNT_FACTOR',   12.00, 0.333333, 12.00, TRUE, FALSE, TRUE),
    -- 3. NCES IPEDS 12-Month Instructional Activity (E12): Annual SCH / 30 (UG) or / 24 (GR)
    ('IPEDS_E12_ANNUAL',  'UG',  'SEMESTER', 'ANNUAL_SCH_DIVISOR', 12.00, NULL,     30.00, FALSE, TRUE, TRUE),
    ('IPEDS_E12_ANNUAL',  'GR',  'SEMESTER', 'ANNUAL_SCH_DIVISOR',  9.00, NULL,     24.00, FALSE, TRUE, TRUE),
    ('IPEDS_E12_ANNUAL',  'PB',  'SEMESTER', 'ANNUAL_SCH_DIVISOR',  9.00, NULL,     24.00, FALSE, TRUE, TRUE),
    ('IPEDS_E12_ANNUAL',  'ND',  'SEMESTER', 'ANNUAL_SCH_DIVISOR', 12.00, NULL,     30.00, FALSE, TRUE, TRUE),
    -- 4. Institutional Student-Side Budget FTE (1.0 per FT, PT credits / FT threshold)
    ('BUDGET_TERM_CAPPED','UG',  'SEMESTER', 'TERM_CREDIT_CAP',    12.00, NULL,     12.00, TRUE, TRUE,  TRUE),
    ('BUDGET_TERM_CAPPED','GR',  'SEMESTER', 'TERM_CREDIT_CAP',     9.00, NULL,      9.00, TRUE, TRUE,  TRUE),
    ('BUDGET_TERM_CAPPED','PB',  'SEMESTER', 'TERM_CREDIT_CAP',     9.00, NULL,      9.00, TRUE, TRUE,  TRUE),
    ('BUDGET_TERM_CAPPED','ND',  'SEMESTER', 'TERM_CREDIT_CAP',    12.00, NULL,     12.00, TRUE, TRUE,  TRUE),
    -- 5. Instructional / Delaware Cost Study Term SCH FTE (SCH / 15 UG, / 12 GR by course level)
    ('INSTR_SCH_TERM',    'UG',  'SEMESTER', 'TERM_SCH_DIVISOR',   12.00, NULL,     15.00, FALSE, TRUE, TRUE),
    ('INSTR_SCH_TERM',    'GR',  'SEMESTER', 'TERM_SCH_DIVISOR',    9.00, NULL,     12.00, FALSE, TRUE, TRUE),
    ('INSTR_SCH_TERM',    'PB',  'SEMESTER', 'TERM_SCH_DIVISOR',    9.00, NULL,     12.00, FALSE, TRUE, TRUE),
    ('INSTR_SCH_TERM',    'ND',  'SEMESTER', 'TERM_SCH_DIVISOR',   12.00, NULL,     15.00, FALSE, TRUE, TRUE);

-- Seed reference crosswalk examples
INSERT INTO ref_ipeds_race_ethnicity (ipeds_race_ethnicity_code, ipeds_category_label, is_urm, reporting_order) VALUES
    (1, 'Nonresident Alien', FALSE, 1),
    (2, 'Hispanic/Latino', TRUE, 2),
    (3, 'American Indian or Alaska Native', TRUE, 3),
    (4, 'Asian', FALSE, 4),
    (5, 'Black or African American', TRUE, 5),
    (6, 'Native Hawaiian or Other Pacific Islander', TRUE, 6),
    (7, 'White', FALSE, 7),
    (8, 'Two or more races', TRUE, 8),
    (9, 'Race and ethnicity unknown', FALSE, 9);

INSERT INTO ref_residency_codes (residency_code, residency_desc, state_slds_residency_code, tuition_rate_tier, is_in_state_pbf_eligible) VALUES
    ('IN',  'In-State Resident',                    'R', 'RESIDENT',     TRUE),
    ('OUT', 'Out-of-State Non-Resident',            'N', 'NON_RESIDENT', FALSE),
    ('REC', 'Regional Tuition Exchange',            'E', 'RECIPROCITY',  TRUE),
    ('INT', 'International Visa Holder',            'F', 'NON_RESIDENT', FALSE),
    ('MIL', 'Military / Veteran Tuition Waiver',    'M', 'RESIDENT',     TRUE),
    ('UNK', 'Missing / Unverified Residency',       'U', 'NON_RESIDENT', FALSE);

INSERT INTO ref_reg_status_codes (reg_status_code, reg_status_desc, counts_as_enrolled, counts_in_census, counts_as_withdrawal, is_active_registration) VALUES
    ('RE', 'Registered (Enrolled)',                 TRUE,  TRUE,  FALSE, TRUE),
    ('RW', 'Registered via Web',                    TRUE,  TRUE,  FALSE, TRUE),
    ('DD', 'Dropped Prior to Census',               FALSE, FALSE, FALSE, FALSE),
    ('DC', 'Dropped by Department',                 FALSE, FALSE, FALSE, FALSE),
    ('WD', 'Withdrawn Post-Census',                 FALSE, TRUE,  TRUE,  FALSE),
    ('WF', 'Withdrawn Failing Post-Census',         FALSE, TRUE,  TRUE,  FALSE),
    ('AU', 'Audit Registration (Non-Credit)',       TRUE,  TRUE,  FALSE, TRUE);

INSERT INTO ref_grade_codes (grade_code, grade_desc, grade_points, counts_in_gpa, counts_as_earned, counts_as_dfw, is_pass_fail, is_incomplete, is_audit) VALUES
    ('A',  'Excellent',               4.00, TRUE,  TRUE,  FALSE, FALSE, FALSE, FALSE),
    ('A-', 'Very Good',               3.70, TRUE,  TRUE,  FALSE, FALSE, FALSE, FALSE),
    ('B+', 'Good Plus',               3.30, TRUE,  TRUE,  FALSE, FALSE, FALSE, FALSE),
    ('B',  'Good',                    3.00, TRUE,  TRUE,  FALSE, FALSE, FALSE, FALSE),
    ('C+', 'Satisfactory Plus',       2.30, TRUE,  TRUE,  FALSE, FALSE, FALSE, FALSE),
    ('C',  'Satisfactory',            2.00, TRUE,  TRUE,  FALSE, FALSE, FALSE, FALSE),
    ('D',  'Passing (Below Standard)',1.00, TRUE,  TRUE,  TRUE,  FALSE, FALSE, FALSE),
    ('F',  'Failing',                 0.00, TRUE,  FALSE, TRUE,  FALSE, FALSE, FALSE),
    ('WF', 'Withdrawn Failing',       0.00, TRUE,  FALSE, TRUE,  FALSE, FALSE, FALSE),
    ('W',  'Withdrawn',               NULL, FALSE, FALSE, TRUE,  FALSE, FALSE, FALSE),
    ('P',  'Pass (Pass/Fail)',        NULL, FALSE, TRUE,  FALSE, TRUE,  FALSE, FALSE),
    ('NP', 'No Pass (Pass/Fail)',     NULL, FALSE, FALSE, TRUE,  TRUE,  FALSE, FALSE),
    ('I',  'Incomplete',              NULL, FALSE, FALSE, FALSE, FALSE, TRUE,  FALSE),
    ('AU', 'Audit',                   NULL, FALSE, FALSE, FALSE, FALSE, FALSE, TRUE);

INSERT INTO ref_enrollment_status_codes (enrollment_status_code, enrollment_status_desc, counts_as_enrolled, counts_in_census, is_term_withdrawal) VALUES
    ('ENRL', 'Enrolled for Term',                     TRUE,  TRUE,  FALSE),
    ('WDRL', 'Withdrawn from Term (Institutional)',   FALSE, TRUE,  TRUE),
    ('CANC', 'Cancelled Prior to Term Start',         FALSE, FALSE, FALSE),
    ('LOA',  'Approved Leave of Absence',             FALSE, FALSE, FALSE),
    ('DEFR', 'Deferred Admission / Enrollment',       FALSE, FALSE, FALSE);

INSERT INTO ref_aid_fund_codes (
    fund_code, fund_group_code, parent_fund_group_code, gl_fund_type_code, cost_center_code, funding_pool_code,
    fund_title, fund_source_code, fund_type_code, ipeds_aid_category, reporting_sort_order,
    is_title_iv, is_need_based, is_merit_based, is_pell_grant
) VALUES
    ('FEDG-PELL-0001', 'FED_GRANT',      'FEDERAL_AID',       'FEDERAL_SPONSORED',  'CC_FINAID',  'POOL_TIV_PELL', 'Federal Pell Grant',                 'FED',  'GRNT', 'PELL_GRANT',      10, TRUE,  TRUE,  FALSE, TRUE),
    ('FEDG-SEOG-0001', 'FED_GRANT',      'FEDERAL_AID',       'FEDERAL_SPONSORED',  'CC_FINAID',  'POOL_TIV_SEOG', 'Federal SEOG Grant',                 'FED',  'GRNT', 'OTHER_FED_GRANT', 20, TRUE,  TRUE,  FALSE, FALSE),
    ('FEDG-HEER-0001', 'FED_GRANT',      'FEDERAL_AID',       'FEDERAL_SPONSORED',  'CC_FINAID',  'POOL_EMERG_AID','Federal Emergency Relief Grant (HEERF)','FED','GRNT', 'OTHER_FED_GRANT', 25, FALSE, FALSE, FALSE, FALSE),
    ('STAG-NEED-0001', 'STATE_GRANT',    'STATE_AID',         'STATE_APPROPRIATED', 'CC_FINAID',  'POOL_ST_GRANT', 'State Need-Based Tuition Grant',     'STAT', 'GRNT', 'STATE_LOCAL',     30, FALSE, TRUE,  FALSE, FALSE),
    ('INST-MRIT-0001', 'INST_SCHOL',     'INSTITUTIONAL_AID', 'UNRESTRICTED_OP',    'CC_PROVOST', 'POOL_OP_DISC',  'Institutional Merit Scholarship',    'INST', 'SCHL', 'INSTITUTIONAL',   40, FALSE, FALSE, TRUE,  FALSE),
    ('INST-ENDW-0001', 'INST_ENDOWED',   'INSTITUTIONAL_AID', 'RESTRICTED_ENDOW',   'CC_FOUND',   'POOL_GIFT_001', 'Endowed Donor Scholarship',          'INST', 'SCHL', 'INSTITUTIONAL',   45, FALSE, TRUE,  TRUE,  FALSE),
    ('FEDL-SUBS-0001', 'FED_LOAN',       'FEDERAL_AID',       'FEDERAL_SPONSORED',  'CC_FINAID',  'POOL_TIV_LOAN', 'Federal Direct Subsidized Loan',     'FED',  'LOAN', 'FEDERAL_LOAN',    50, TRUE,  TRUE,  FALSE, FALSE),
    ('WAIV-GRAD-0001', 'TUITION_WAIVER', 'INSTITUTIONAL_AID', 'UNRESTRICTED_OP',    'CC_GRAD',    'POOL_OP_WAIV',  'Graduate / Employee Tuition Waiver', 'INST', 'WAIV', 'INSTITUTIONAL',   60, FALSE, FALSE, FALSE, FALSE);

INSERT INTO xw_program_plan (
    program_code, plan_code, subplan_code, campus_code, program_title, plan_title, plan_type_code,
    degree_code, ipeds_award_level_code, college_code, dept_code, cip_code_6, cip_title,
    is_dhs_stem_designated, is_stem_pbf_eligible, state_program_code, hegis_code, accreditation_body_code, primary_soc_code
) VALUES
    ('BS-ENG',   'CSCI',    '', '*', 'Bachelor of Science in Engineering', 'Computer Science',                     'MAJ',  'BS',   '5',  'ENG',  'CS',      '11.0701', 'Computer Science',                         TRUE,  TRUE,  'ST-110701', '0701', 'ABET',  '15-1252'),
    ('BS-ENG',   'MECH',    '', '*', 'Bachelor of Science in Engineering', 'Mechanical Engineering',               'MAJ',  'BS',   '5',  'ENG',  'ME',      '14.1901', 'Mechanical Engineering',                   TRUE,  TRUE,  'ST-141901', '0910', 'ABET',  '17-2141'),
    ('BS-ENG',   'ELEC',    '', '*', 'Bachelor of Science in Engineering', 'Electrical Engineering',               'MAJ',  'BS',   '5',  'ENG',  'EE',      '14.1001', 'Electrical and Electronics Engineering',   TRUE,  TRUE,  'ST-141001', '0909', 'ABET',  '17-2071'),
    ('BSN-HLTH', 'NURS',    '', '*', 'Bachelor of Science in Nursing',     'Nursing (BSN)',                        'MAJ',  'BSN',  '5',  'HLTH', 'NUR',     '51.3801', 'Registered Nursing/Registered Nurse',      FALSE, TRUE,  'ST-513801', '1203', 'CCNE',  '29-1141'),
    ('BS-ARTS',  'BIOL',    '', '*', 'Bachelor of Science',                'Biology',                              'MAJ',  'BS',   '5',  'ARTS', 'BIO',     '26.0101', 'Biology/Biological Sciences General',      TRUE,  TRUE,  'ST-260101', '0401', NULL,    '19-1029'),
    ('BA-ARTS',  'PSYC',    '', '*', 'Bachelor of Arts',                   'Psychology',                           'MAJ',  'BA',   '5',  'ARTS', 'PSY',     '42.0101', 'Psychology General',                       FALSE, FALSE, 'ST-420101', '2001', NULL,    '19-3039'),
    ('BA-ARTS',  'ENGL',    '', '*', 'Bachelor of Arts',                   'English Literature',                   'MAJ',  'BA',   '5',  'ARTS', 'ENG_LIT', '23.0101', 'English Language and Literature General',  FALSE, FALSE, 'ST-230101', '1501', NULL,    '25-1123'),
    ('BS-BUS',   'ACCT',    '', '*', 'Bachelor of Science in Business',    'Accounting',                           'MAJ',  'BS',   '5',  'BUS',  'ACC',     '52.0301', 'Accounting',                               FALSE, FALSE, 'ST-520301', '0502', 'AACSB', '13-2011'),
    ('BS-BUS',   'FINA',    '', '*', 'Bachelor of Science in Business',    'Finance',                              'MAJ',  'BS',   '5',  'BUS',  'FIN',     '52.0801', 'Finance General',                          FALSE, FALSE, 'ST-520801', '0504', 'AACSB', '13-2051'),
    ('BS-EDU',   'EDUC',    '', '*', 'Bachelor of Science in Education',   'Elementary Education',                 'MAJ',  'BS',   '5',  'EDU',  'TED',     '13.1202', 'Elementary Education and Teaching',        FALSE, FALSE, 'ST-131202', '0802', 'CAEP',  '25-2021'),
    ('MS-ENG',   'DATA',    '', '*', 'Master of Science',                  'Data Science & Analytics (MS)',        'MAJ',  'MS',   '7',  'ENG',  'CS',      '30.7001', 'Data Science General',                     TRUE,  TRUE,  'ST-307001', '0701', NULL,    '15-2051'),
    ('MS-ENG',   'CSCI_MS', '', '*', 'Master of Science',                  'Computer Science (MS)',                'MAJ',  'MS',   '7',  'ENG',  'CS',      '11.0701', 'Computer Science',                         TRUE,  TRUE,  'ST-110702', '0701', NULL,    '15-1221'),
    ('MBA-BUS',  'MBA',     '', '*', 'Master of Business Administration',  'Business Administration (MBA)',        'MAJ',  'MBA',  '7',  'BUS',  'MBA',     '52.0201', 'Business Administration and Management',   FALSE, FALSE, 'ST-520201', '0506', 'AACSB', '11-1021'),
    ('MSN-HLTH', 'MSN',     '', '*', 'Master of Science in Nursing',       'Nursing Practice & Leadership (MSN)',  'MAJ',  'MSN',  '7',  'HLTH', 'NUR',     '51.3808', 'Nursing Science',                          FALSE, TRUE,  'ST-513808', '1203', 'CCNE',  '29-1171'),
    ('MPH-HLTH', 'MPH',     '', '*', 'Master of Public Health',            'Public Health (MPH)',                  'MAJ',  'MPH',  '7',  'HLTH', 'PH',      '51.2201', 'Public Health General',                    FALSE, TRUE,  'ST-512202', '1214', 'CEPH',  '19-1041'),
    ('PHD-ENG',  'CSCI_PHD','', '*', 'Doctor of Philosophy',               'Computer Science (PhD)',               'MAJ',  'PHD',  '17', 'ENG',  'CS',      '11.0701', 'Computer Science',                         TRUE,  TRUE,  'ST-110799', '0701', NULL,    '15-1221'),
    ('PHD-ARTS', 'BIOL_PHD','', '*', 'Doctor of Philosophy',               'Biological Sciences (PhD)',            'MAJ',  'PHD',  '17', 'ARTS', 'BIO',     '26.0101', 'Biology/Biological Sciences General',      TRUE,  TRUE,  'ST-260199', '0401', NULL,    '19-1029'),
    ('DNP-HLTH', 'DNP',     '', '*', 'Doctor of Nursing Practice',         'Nursing Practice (DNP)',               'MAJ',  'DNP',  '18', 'HLTH', 'NUR',     '51.3818', 'Nursing Practice',                         FALSE, TRUE,  'ST-513818', '1203', 'CCNE',  '29-1171'),
    ('PB-CERT',  'DATA-PB', '', '*', 'Post-Baccalaureate Certificate',     'Applied Data Analytics (Post-Bacc)',   'CERT', 'CERT', '6',  'ENG',  'CS',      '30.7001', 'Data Science General',                     TRUE,  TRUE,  'ST-307002', NULL,   NULL,    '15-2051'),
    ('MIN-ARTS', 'PSYC-MIN','', '*', 'Undergraduate Minor',                'Psychology Minor',                     'MIN',  'ND',   '5',  'ARTS', 'PSY',     '42.0101', 'Psychology General',                       FALSE, FALSE, NULL,        '2001', NULL,    NULL),
    ('ND-UG',    'UNDC',    '', '*', 'Exploratory / Non-Degree',           'Undeclared / Exploratory',             'MAJ',  'ND',   '5',  'ARTS', 'ADV',     '24.0102', 'General Studies',                          FALSE, FALSE, NULL,        '4901', NULL,    NULL);

-- -----------------------------------------------------------------------------
-- 2. Core Wide 3NF Transactional SIS Tables (5 Banner/PeopleSoft-Scale Tables)
-- -----------------------------------------------------------------------------

-- 2.1 sis_person_identity (29 columns; raw multi-select race/ethnicity booleans per Two-Question Standard;
--     ipeds_race_ethnicity_code derived in sis_student_term_record_vw & dbt; admit_term/type live on sis_student_career)
CREATE TABLE sis_person_identity (
    person_id                     BIGINT PRIMARY KEY,
    university_id                 VARCHAR(12) NOT NULL UNIQUE,
    ssn_hash                      CHAR(64) NOT NULL,
    legal_first_name              VARCHAR(60) NOT NULL,
    legal_last_name               VARCHAR(60) NOT NULL,
    preferred_name                VARCHAR(60),
    birth_date                    DATE NOT NULL,
    is_hispanic_latino            BOOLEAN,
    is_race_aian                  BOOLEAN NOT NULL DEFAULT FALSE,
    is_race_asian                 BOOLEAN NOT NULL DEFAULT FALSE,
    is_race_black                 BOOLEAN NOT NULL DEFAULT FALSE,
    is_race_nhpi                  BOOLEAN NOT NULL DEFAULT FALSE,
    is_race_white                 BOOLEAN NOT NULL DEFAULT FALSE,
    sex_code                      CHAR(1) NOT NULL CHECK (sex_code IN ('F', 'M', 'X', 'U')),
    citizenship_code              VARCHAR(4) NOT NULL,
    visa_type                     VARCHAR(8),
    is_first_gen                  BOOLEAN NOT NULL DEFAULT FALSE,
    veteran_status_code           VARCHAR(4) NOT NULL DEFAULT 'NONE',
    has_ferpa_directory_opt_out   BOOLEAN NOT NULL DEFAULT FALSE,
    high_school_ceeb              VARCHAR(6),
    hs_gpa                        NUMERIC(4, 3) CHECK (hs_gpa IS NULL OR (hs_gpa >= 0.000 AND hs_gpa <= 5.000)),
    sat_composite                 SMALLINT CHECK (sat_composite IS NULL OR (sat_composite BETWEEN 400 AND 1600)),
    act_composite                 SMALLINT CHECK (act_composite IS NULL OR (act_composite BETWEEN 1 AND 36)),
    home_state_code               CHAR(2),
    home_county_fips              CHAR(5),
    home_postal_prefix            CHAR(3),
    origin_country_code           CHAR(3) NOT NULL DEFAULT 'USA',
    merged_into_person_id         BIGINT REFERENCES sis_person_identity(person_id),
    merged_at                     TIMESTAMPTZ,
    merged_by                     VARCHAR(64),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

-- 2.2 sis_student_career (15 columns; separates UG, GR, PB, ND, dual-career, and readmit lifecycles)
CREATE TABLE sis_student_career (
    career_id                     BIGSERIAL PRIMARY KEY,
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    career_code                   VARCHAR(4) NOT NULL CHECK (career_code IN ('UG', 'GR', 'PB', 'LAW', 'MED', 'ND')),
    career_seq                    SMALLINT NOT NULL DEFAULT 1,
    student_campus_code           VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    admit_term_code               VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    admit_type_code               VARCHAR(5) NOT NULL,
    career_status_code            VARCHAR(4) NOT NULL DEFAULT 'ACTV' CHECK (career_status_code IN ('ACTV', 'COMP', 'DISC', 'WDRL', 'LOA')),
    completed_term_code           VARCHAR(6) REFERENCES ref_terms(term_code),
    cum_gpa                       NUMERIC(4, 3) CHECK (cum_gpa IS NULL OR (cum_gpa >= 0.000 AND cum_gpa <= 4.000)),
    cum_earned_credits            NUMERIC(6, 2) NOT NULL DEFAULT 0.00 CHECK (cum_earned_credits >= 0),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    UNIQUE (person_id, career_code, career_seq)
);

-- 2.3 sis_student_term_record (25 columns; career-term grain with student_campus_code & institutional term withdrawal)
CREATE TABLE sis_student_term_record (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    career_id                     BIGINT NOT NULL REFERENCES sis_student_career(career_id),
    term_code                     VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    student_campus_code           VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    student_type_code             VARCHAR(5) NOT NULL CHECK (student_type_code IN ('FTFT', 'TRNS', 'CONT', 'READM', 'DUAL', 'VSTG')),
    enrollment_status_code        VARCHAR(6) NOT NULL REFERENCES ref_enrollment_status_codes(enrollment_status_code),
    term_withdrawn_at             TIMESTAMPTZ,
    term_withdrawn_by             VARCHAR(64),
    term_withdrawal_reason_code   VARCHAR(8),
    last_attendance_date          DATE,
    residency_code                VARCHAR(4),
    academic_standing_code        VARCHAR(6) NOT NULL,
    enrollment_load_code          CHAR(2) NOT NULL CHECK (enrollment_load_code IN ('FT', 'PT')),
    attempted_credits             NUMERIC(5, 2) NOT NULL DEFAULT 0.00 CHECK (attempted_credits >= 0),
    earned_credits                NUMERIC(5, 2) NOT NULL DEFAULT 0.00 CHECK (earned_credits >= 0),
    term_gpa                      NUMERIC(4, 3) CHECK (term_gpa IS NULL OR (term_gpa >= 0.000 AND term_gpa <= 4.000)),
    cum_gpa                       NUMERIC(4, 3) CHECK (cum_gpa IS NULL OR (cum_gpa >= 0.000 AND cum_gpa <= 4.000)),
    is_pell_eligible              BOOLEAN NOT NULL DEFAULT FALSE,
    advisor_id                    BIGINT REFERENCES sis_person_identity(person_id),
    is_frozen                     BOOLEAN NOT NULL DEFAULT FALSE,
    frozen_at                     TIMESTAMPTZ,
    frozen_by                     VARCHAR(64),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, career_id, term_code)
);

CREATE INDEX idx_str_campus_term ON sis_student_term_record (student_campus_code, term_code);

-- 2.4 sis_student_program_plan_stack (23 cols; long, term-based, effective-dated stack; college/dept/degree/plan_type derived from xw_program_plan)
CREATE TABLE sis_student_program_plan_stack (
    stack_id                      BIGSERIAL PRIMARY KEY,
    person_id                     BIGINT NOT NULL,
    career_id                     BIGINT NOT NULL,
    term_code                     VARCHAR(6) NOT NULL,
    program_seq                   SMALLINT NOT NULL DEFAULT 1,
    plan_seq                      SMALLINT NOT NULL DEFAULT 1,
    effdt                         DATE NOT NULL,
    effseq                        SMALLINT NOT NULL DEFAULT 0,
    program_code                  VARCHAR(16) NOT NULL,
    plan_code                     VARCHAR(16) NOT NULL,
    subplan_code                  VARCHAR(16) NOT NULL DEFAULT '',
    program_campus_code           VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    program_status_code           VARCHAR(4) NOT NULL DEFAULT 'ACTV' CHECK (program_status_code IN ('ACTV', 'COMP', 'DISC', 'WDRL', 'LOA')),
    action_code                   VARCHAR(6) NOT NULL DEFAULT 'MATR',
    action_reason_code            VARCHAR(8),
    is_primary_for_career         BOOLEAN NOT NULL DEFAULT TRUE,
    is_frozen                     BOOLEAN NOT NULL DEFAULT FALSE,
    frozen_at                     TIMESTAMPTZ,
    frozen_by                     VARCHAR(64),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    UNIQUE (person_id, career_id, term_code, program_seq, plan_seq, effdt, effseq),
    FOREIGN KEY (person_id, career_id, term_code) REFERENCES sis_student_term_record(person_id, career_id, term_code)
);

CREATE INDEX idx_pps_lookup ON sis_student_program_plan_stack (person_id, career_id, term_code, program_status_code, effdt DESC, effseq DESC);
CREATE INDEX idx_pps_campus ON sis_student_program_plan_stack (program_campus_code, term_code);

-- 2.5 sis_course_catalog (20 columns; effective-dated curriculum definition; alphanumeric course_number encodes level bands)
CREATE TABLE sis_course_catalog (
    course_id                     BIGSERIAL PRIMARY KEY,
    subject_code                  VARCHAR(8) NOT NULL,
    course_number                 VARCHAR(10) NOT NULL,
    effective_from_term           VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    effective_to_term             VARCHAR(6) REFERENCES ref_terms(term_code),
    course_title                  VARCHAR(120) NOT NULL,
    college_code                  VARCHAR(6) NOT NULL,
    dept_code                     VARCHAR(10) NOT NULL,
    course_level_code             VARCHAR(4) NOT NULL CHECK (course_level_code IN ('DEV', 'UG', 'GR', 'PROF')),
    cip_code_6                    CHAR(7) NOT NULL,
    credit_hours_min              NUMERIC(4, 2) NOT NULL CHECK (credit_hours_min >= 0),
    credit_hours_max              NUMERIC(4, 2) NOT NULL CHECK (credit_hours_max >= credit_hours_min),
    default_grade_mode_code       VARCHAR(2) NOT NULL DEFAULT 'GR',
    course_status_code            VARCHAR(4) NOT NULL DEFAULT 'ACTV' CHECK (course_status_code IN ('ACTV', 'TOUT', 'INAC', 'EOL')),
    is_gateway_course             BOOLEAN NOT NULL DEFAULT FALSE,
    is_gen_ed                     BOOLEAN NOT NULL DEFAULT FALSE,
    gen_ed_domain_code            VARCHAR(12),
    is_developmental              BOOLEAN NOT NULL DEFAULT FALSE,
    is_repeatable_for_credit      BOOLEAN NOT NULL DEFAULT FALSE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    UNIQUE (subject_code, course_number, effective_from_term),
    CHECK (effective_to_term IS NULL OR effective_to_term >= effective_from_term)
);

-- 2.6 sis_class_sections (22 columns; scheduled term offering; class_campus_code = instructional campus)
CREATE TABLE sis_class_sections (
    term_code                     VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    crn                           VARCHAR(8) NOT NULL,
    course_id                     BIGINT NOT NULL REFERENCES sis_course_catalog(course_id),
    section_number                VARCHAR(6) NOT NULL,
    class_campus_code             VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    instructional_method_code     VARCHAR(6) NOT NULL,
    component_code                VARCHAR(6) NOT NULL DEFAULT 'LEC' CHECK (component_code IN ('LEC', 'LAB', 'REC', 'SEM', 'CLIN', 'INDP')),
    is_primary_component          BOOLEAN NOT NULL DEFAULT TRUE,
    session_code                  VARCHAR(8) NOT NULL DEFAULT 'FULL',
    session_start_date            DATE NOT NULL,
    session_census_date           DATE NOT NULL,
    session_end_date              DATE NOT NULL,
    combined_section_id           VARCHAR(16),
    is_combined_primary           BOOLEAN NOT NULL DEFAULT TRUE,
    class_status_code             VARCHAR(4) NOT NULL DEFAULT 'OPEN' CHECK (class_status_code IN ('OPEN', 'CLOS', 'CANC', 'HOLD')),
    cancelled_at                  TIMESTAMPTZ,
    cancelled_by                  VARCHAR(64),
    cancel_reason_code            VARCHAR(16),
    max_enrollment                INTEGER NOT NULL CHECK (max_enrollment > 0),
    waitlist_capacity             INTEGER NOT NULL DEFAULT 0 CHECK (waitlist_capacity >= 0),
    instructor_id                 BIGINT,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (term_code, crn),
    CHECK (session_start_date <= session_census_date AND session_census_date <= session_end_date)
);

-- 2.7 sis_student_registrations (27 columns, declaratively partitioned by term_code;
--     career_id attributes cross-career courses; amended_grade* stays NULL unless post-EOT grade change occurs)
CREATE TABLE sis_student_registrations (
    person_id                     BIGINT NOT NULL,
    career_id                     BIGINT NOT NULL,
    term_code                     VARCHAR(6) NOT NULL,
    crn                           VARCHAR(8) NOT NULL,
    reg_status_code               VARCHAR(2) NOT NULL REFERENCES ref_reg_status_codes(reg_status_code),
    reg_status_date               DATE NOT NULL,
    credit_hours_billed           NUMERIC(4, 2) NOT NULL CHECK (credit_hours_billed >= 0),
    grade_mode_code               VARCHAR(2) NOT NULL,
    midterm_grade                 VARCHAR(2),
    final_grade                   VARCHAR(2),
    grade_date                    DATE,
    amended_grade                 VARCHAR(2),
    amended_grade_at              TIMESTAMPTZ,
    amended_grade_by              VARCHAR(64),
    amended_grade_reason_code     VARCHAR(12),
    repeat_status_code            CHAR(1) NOT NULL DEFAULT 'N',
    enrolled_at                   TIMESTAMPTZ NOT NULL,
    dropped_at                    TIMESTAMPTZ,
    withdrawn_at                  TIMESTAMPTZ,
    last_attendance_date          DATE,
    is_frozen                     BOOLEAN NOT NULL DEFAULT FALSE,
    frozen_at                     TIMESTAMPTZ,
    frozen_by                     VARCHAR(64),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, career_id, term_code, crn),
    FOREIGN KEY (person_id, career_id, term_code) REFERENCES sis_student_term_record(person_id, career_id, term_code),
    FOREIGN KEY (term_code, crn) REFERENCES sis_class_sections(term_code, crn),
    CHECK (dropped_at IS NULL OR dropped_at >= enrolled_at),
    CHECK (withdrawn_at IS NULL OR withdrawn_at >= enrolled_at),
    CHECK ((amended_grade IS NULL AND amended_grade_at IS NULL AND amended_grade_by IS NULL AND amended_grade_reason_code IS NULL)
        OR (amended_grade IS NOT NULL AND amended_grade_at IS NOT NULL AND amended_grade_by IS NOT NULL))
) PARTITION BY LIST (term_code);

CREATE TABLE sis_student_registrations_default
    PARTITION OF sis_student_registrations DEFAULT;

CREATE INDEX idx_reg_term_crn_status ON sis_student_registrations (term_code, crn, reg_status_code);
CREATE INDEX idx_reg_active_re ON sis_student_registrations (term_code, person_id)
    WHERE reg_status_code = 'RE';

-- 2.8 sis_financial_aid_awards (20 cols; fund attributes derived from ref_aid_fund_codes in sis_financial_aid_awards_vw)
CREATE TABLE sis_financial_aid_awards (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    aid_year                      SMALLINT NOT NULL,
    fund_code                     VARCHAR(24) NOT NULL REFERENCES ref_aid_fund_codes(fund_code),
    sai_index                     INTEGER,
    cost_of_attendance            NUMERIC(10, 2) NOT NULL CHECK (cost_of_attendance >= 0),
    offered_amount                NUMERIC(10, 2) NOT NULL DEFAULT 0 CHECK (offered_amount >= 0),
    accepted_amount               NUMERIC(10, 2) NOT NULL DEFAULT 0 CHECK (accepted_amount >= 0),
    disbursed_amount              NUMERIC(10, 2) NOT NULL DEFAULT 0 CHECK (disbursed_amount >= 0),
    cancelled_amount              NUMERIC(10, 2) NOT NULL DEFAULT 0 CHECK (cancelled_amount >= 0),
    offer_date                    DATE,
    offered_at                    TIMESTAMPTZ,
    offered_by                    VARCHAR(64),
    accepted_at                   TIMESTAMPTZ,
    accepted_by                   VARCHAR(64),
    disbursement_date             DATE,
    disbursed_at                  TIMESTAMPTZ,
    disbursed_by                  VARCHAR(64),
    cancelled_at                  TIMESTAMPTZ,
    cancelled_by                  VARCHAR(64),
    aid_status_code               VARCHAR(6) NOT NULL,
    aid_adjustment_reason_code    VARCHAR(16),
    is_frozen                     BOOLEAN NOT NULL DEFAULT FALSE,
    frozen_at                     TIMESTAMPTZ,
    frozen_by                     VARCHAR(64),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'POWERFAIDS',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, aid_year, fund_code),
    CHECK (accepted_amount <= offered_amount AND disbursed_amount <= accepted_amount)
);

-- -----------------------------------------------------------------------------
-- 3. Domain Extension Tables (Admissions, Completions, Faculty, CDC Ledgers)
-- -----------------------------------------------------------------------------

-- 3.1 sis_admissions_applications (Wide milestone booleans + timestamps:
--     Prospect -> Apply -> Admit -> Confirm -> Registered -> Matriculate; melt is derived downstream)
CREATE TABLE sis_admissions_applications (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    admit_term_code               VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    app_seq                       SMALLINT NOT NULL DEFAULT 1,
    admit_type_code               VARCHAR(5) NOT NULL,
    intended_campus_code          VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    intended_career_code          VARCHAR(4) NOT NULL CHECK (intended_career_code IN ('UG', 'GR', 'PB', 'LAW', 'MED', 'ND')),
    intended_program_code         VARCHAR(12) NOT NULL,
    intended_plan_code            VARCHAR(12) NOT NULL,
    decision_code                 VARCHAR(8),
    is_prospect                   BOOLEAN NOT NULL DEFAULT FALSE,
    prospected_at                 TIMESTAMPTZ,
    is_applied                    BOOLEAN NOT NULL DEFAULT TRUE,
    applied_at                    TIMESTAMPTZ NOT NULL,
    is_complete                   BOOLEAN NOT NULL DEFAULT FALSE,
    completed_at                  TIMESTAMPTZ,
    is_admitted                   BOOLEAN NOT NULL DEFAULT FALSE,
    admitted_at                   TIMESTAMPTZ,
    is_confirmed                  BOOLEAN NOT NULL DEFAULT FALSE,
    confirmed_at                  TIMESTAMPTZ,
    is_registered                 BOOLEAN NOT NULL DEFAULT FALSE,
    registered_at                 TIMESTAMPTZ,
    is_matriculated               BOOLEAN NOT NULL DEFAULT FALSE,
    matriculated_at               TIMESTAMPTZ,
    test_score_quintile           SMALLINT CHECK (test_score_quintile IS NULL OR test_score_quintile BETWEEN 1 AND 5),
    hs_gpa                        NUMERIC(4, 3) CHECK (hs_gpa IS NULL OR (hs_gpa >= 0.000 AND hs_gpa <= 5.000)),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SLATE_CRM',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, admit_term_code, app_seq),
    CHECK (prospected_at IS NULL OR prospected_at <= applied_at),
    CHECK (completed_at IS NULL OR completed_at >= applied_at),
    CHECK (admitted_at IS NULL OR admitted_at >= applied_at),
    CHECK (confirmed_at IS NULL OR (admitted_at IS NOT NULL AND confirmed_at >= admitted_at)),
    CHECK (registered_at IS NULL OR (admitted_at IS NOT NULL AND registered_at >= admitted_at)),
    CHECK (matriculated_at IS NULL OR (registered_at IS NOT NULL AND matriculated_at >= registered_at))
);

-- 3.2 sis_degree_completions (18 columns; degree_code, award_level & cip_code_6 derived via xw_program_plan)
CREATE TABLE sis_degree_completions (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    career_id                     BIGINT NOT NULL REFERENCES sis_student_career(career_id),
    stack_id                      BIGINT REFERENCES sis_student_program_plan_stack(stack_id),
    award_term_code               VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    degree_seq                    SMALLINT NOT NULL DEFAULT 1,
    award_campus_code             VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    program_code                  VARCHAR(16) NOT NULL,
    plan_code                     VARCHAR(16) NOT NULL,
    subplan_code                  VARCHAR(16) NOT NULL DEFAULT '',
    ipeds_major_num               SMALLINT NOT NULL DEFAULT 1 CHECK (ipeds_major_num IN (1, 2)),
    conferral_date                DATE NOT NULL,
    honors_code                   VARCHAR(8),
    is_primary_award              BOOLEAN NOT NULL DEFAULT TRUE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, career_id, award_term_code, degree_seq)
);

-- 3.3 sis_faculty_appointments (19 columns; Accreditation Std. 7, IPEDS HR, CUPA-HR, Delaware Cost Study)
CREATE TABLE sis_faculty_appointments (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    term_code                     VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    appointment_campus_code       VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    primary_dept_code             VARCHAR(10) NOT NULL,
    primary_college_code          VARCHAR(6) NOT NULL,
    rank_code                     VARCHAR(6) NOT NULL,
    tenure_status_code            VARCHAR(4) NOT NULL,
    highest_degree_code           VARCHAR(6) NOT NULL,
    fte_allocation                NUMERIC(4, 2) NOT NULL CHECK (fte_allocation > 0 AND fte_allocation <= 1.00),
    contract_months               SMALLINT NOT NULL DEFAULT 9 CHECK (contract_months IN (9, 10, 11, 12)),
    ipeds_hr_category             VARCHAR(16) NOT NULL DEFAULT 'INSTRUCTION'
        CHECK (ipeds_hr_category IN ('INSTRUCTION', 'RESEARCH', 'PUBLIC_SERVICE', 'ADMIN_ACADEMIC')),
    is_adjunct                    BOOLEAN NOT NULL DEFAULT FALSE,
    secondary_dept_code           VARCHAR(10),
    secondary_college_code        VARCHAR(6),
    primary_dept_fte_pct          NUMERIC(5, 2) NOT NULL DEFAULT 100.00
        CHECK (primary_dept_fte_pct > 0 AND primary_dept_fte_pct <= 100.00),
    salary_base_annual            NUMERIC(10, 2) CHECK (salary_base_annual IS NULL OR salary_base_annual >= 0),
    salary_9mo_equated            NUMERIC(10, 2) CHECK (salary_9mo_equated IS NULL OR salary_9mo_equated >= 0),
    salary_band                   VARCHAR(12) NOT NULL,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'HR_SIS',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, term_code)
);

ALTER TABLE sis_class_sections
    ADD CONSTRAINT fk_sections_instructor
    FOREIGN KEY (instructor_id, term_code)
    REFERENCES sis_faculty_appointments(person_id, term_code);

-- 3.3b sis_section_instructors (Multi-instructor co-taught & lecture/lab split workload)
CREATE TABLE sis_section_instructors (
    term_code                     VARCHAR(6) NOT NULL,
    crn                           VARCHAR(8) NOT NULL,
    person_id                     BIGINT NOT NULL,
    instructional_role_code       VARCHAR(12) NOT NULL DEFAULT 'PRIMARY'
        CHECK (instructional_role_code IN ('PRIMARY', 'CO_TAUGHT', 'LAB_TA', 'SUPERVISOR')),
    is_primary_instructor         BOOLEAN NOT NULL DEFAULT TRUE,
    responsibility_pct            NUMERIC(5, 2) NOT NULL DEFAULT 100.00
        CHECK (responsibility_pct > 0 AND responsibility_pct <= 100.00),
    workload_fte                  NUMERIC(4, 2) NOT NULL DEFAULT 0.25
        CHECK (workload_fte > 0 AND workload_fte <= 1.00),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (term_code, crn, person_id),
    FOREIGN KEY (term_code, crn) REFERENCES sis_class_sections(term_code, crn),
    FOREIGN KEY (person_id, term_code) REFERENCES sis_faculty_appointments(person_id, term_code)
);

-- 3.4 sis_transfer_credits (16 columns; separates transfer/AP/IB/CLEP/military credits from institutional credits)
CREATE TABLE sis_transfer_credits (
    transfer_credit_id            BIGSERIAL PRIMARY KEY,
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    career_id                     BIGINT NOT NULL REFERENCES sis_student_career(career_id),
    applied_term_code             VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    credit_source_type_code       VARCHAR(6) NOT NULL CHECK (credit_source_type_code IN ('TRNS', 'AP', 'IB', 'CLEP', 'MIL', 'PLAR')),
    source_institution_ceeb       VARCHAR(8),
    source_course_code            VARCHAR(20),
    equivalent_course_id          BIGINT REFERENCES sis_course_catalog(course_id),
    credits_attempted             NUMERIC(5, 2) NOT NULL CHECK (credits_attempted >= 0),
    credits_accepted              NUMERIC(5, 2) NOT NULL CHECK (credits_accepted >= 0 AND credits_accepted <= credits_attempted),
    transfer_grade                VARCHAR(4),
    is_applied_to_degree          BOOLEAN NOT NULL DEFAULT TRUE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

CREATE INDEX idx_trns_person_career ON sis_transfer_credits (person_id, career_id, applied_term_code);

-- 3.5 sis_registration_events (Append-only CDC ledger partitioned by RANGE (event_ts) for Iceberg archival)
CREATE TABLE sis_registration_events (
    event_id                      BIGSERIAL NOT NULL,
    person_id                     BIGINT NOT NULL,
    term_code                     VARCHAR(6) NOT NULL,
    crn                           VARCHAR(8) NOT NULL,
    event_type                    VARCHAR(16) NOT NULL,
    prev_reg_status_code          VARCHAR(2),
    new_reg_status_code           VARCHAR(2),
    credit_hours_billed           NUMERIC(4, 2),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    actor_user_id                 VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    db_user                       VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    event_ts                      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (event_id, event_ts)
) PARTITION BY RANGE (event_ts);

CREATE TABLE sis_registration_events_default
    PARTITION OF sis_registration_events DEFAULT;

CREATE INDEX idx_reg_events_term_ts ON sis_registration_events (term_code, event_ts);

-- 3.6 sis_application_events (Append-only funnel-pacing ledger partitioned by RANGE (event_ts) for Iceberg archival)
CREATE TABLE sis_application_events (
    event_id                      BIGSERIAL NOT NULL,
    person_id                     BIGINT NOT NULL,
    admit_term_code               VARCHAR(6) NOT NULL,
    app_seq                       SMALLINT NOT NULL,
    stage_code                    VARCHAR(16) NOT NULL,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SLATE_CRM',
    actor_user_id                 VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    db_user                       VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    event_ts                      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (event_id, event_ts)
) PARTITION BY RANGE (event_ts);

CREATE TABLE sis_application_events_default
    PARTITION OF sis_application_events DEFAULT;

CREATE INDEX idx_app_events_term_ts ON sis_application_events (admit_term_code, event_ts);

-- 3.7 sis_financial_aid_events (Append-only Title IV & aid-adjustment audit ledger partitioned by RANGE (event_ts))
CREATE TABLE sis_financial_aid_events (
    event_id                      BIGSERIAL NOT NULL,
    person_id                     BIGINT NOT NULL,
    aid_year                      SMALLINT NOT NULL,
    fund_code                     VARCHAR(24) NOT NULL,
    event_type                    VARCHAR(20) NOT NULL,
    prev_offered_amount           NUMERIC(10, 2),
    new_offered_amount            NUMERIC(10, 2),
    prev_disbursed_amount         NUMERIC(10, 2),
    new_disbursed_amount          NUMERIC(10, 2),
    prev_aid_status_code          VARCHAR(6),
    new_aid_status_code           VARCHAR(6),
    adjustment_reason_code        VARCHAR(16),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'POWERFAIDS',
    actor_user_id                 VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    db_user                       VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    event_ts                      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (event_id, event_ts)
) PARTITION BY RANGE (event_ts);

CREATE TABLE sis_financial_aid_events_default
    PARTITION OF sis_financial_aid_events DEFAULT;

CREATE INDEX idx_aid_events_year_ts ON sis_financial_aid_events (aid_year, event_ts);

-- -----------------------------------------------------------------------------
-- 3.8 Student Success Signals (Cohorts, Registration Holds, Advisor Assignments)
-- -----------------------------------------------------------------------------
CREATE TABLE sis_student_cohorts (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    career_id                     BIGINT NOT NULL REFERENCES sis_student_career(career_id),
    cohort_code                   VARCHAR(16) NOT NULL CHECK (cohort_code IN (
        'FIRST_GEN', 'TRIO', 'HONORS', 'ATHL_D1', 'PROMISE_SCHOLAR',
        'PELL_COHORT', 'ADULT_RETURN', 'MIL_VET'
    )),
    cohort_term_code              VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    end_term_code                 VARCHAR(6) REFERENCES ref_terms(term_code),
    is_active                     BOOLEAN NOT NULL DEFAULT TRUE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, career_id, cohort_code, cohort_term_code)
);

CREATE TABLE sis_student_holds (
    hold_id                       BIGSERIAL PRIMARY KEY,
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    term_code                     VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    hold_type_code                VARCHAR(16) NOT NULL CHECK (hold_type_code IN (
        'FIN_BURSAR', 'ADV_REG', 'IMMUNIZATION', 'ACAD_PROB', 'DEAN_COND', 'LIBRARY'
    )),
    hold_category                 VARCHAR(16) NOT NULL CHECK (hold_category IN (
        'FINANCIAL', 'ADVISING', 'COMPLIANCE', 'ACADEMIC'
    )),
    blocks_registration           BOOLEAN NOT NULL DEFAULT TRUE,
    blocks_transcript             BOOLEAN NOT NULL DEFAULT FALSE,
    amount_owed_usd               NUMERIC(10, 2) CHECK (amount_owed_usd IS NULL OR amount_owed_usd >= 0),
    placed_at                     TIMESTAMPTZ NOT NULL,
    released_at                   TIMESTAMPTZ,
    release_reason_code           VARCHAR(16),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

CREATE INDEX idx_holds_person_term ON sis_student_holds (person_id, term_code, blocks_registration);

CREATE TABLE sis_advisor_assignments (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    career_id                     BIGINT NOT NULL REFERENCES sis_student_career(career_id),
    term_code                     VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    advisor_id                    BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    advisor_role_code             VARCHAR(16) NOT NULL DEFAULT 'FAC_ADVISOR'
        CHECK (advisor_role_code IN ('FAC_ADVISOR', 'SUCCESS_COACH', 'HONORS_ADVISOR')),
    effective_from_date           DATE NOT NULL DEFAULT CURRENT_DATE,
    effective_to_date             DATE,
    is_primary                    BOOLEAN NOT NULL DEFAULT TRUE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, career_id, term_code, advisor_id, advisor_role_code)
);

-- -----------------------------------------------------------------------------
-- 3.9 Pre-College Preparation (Official 2018 ACT/SAT Concordance, Superscoring & Prior Ed)
-- -----------------------------------------------------------------------------
CREATE TABLE ref_act_sat_concordance (
    act_composite                 SMALLINT PRIMARY KEY CHECK (act_composite BETWEEN 9 AND 36),
    sat_concorded_composite       SMALLINT NOT NULL CHECK (sat_concorded_composite BETWEEN 590 AND 1600),
    sat_range_low                 SMALLINT NOT NULL,
    sat_range_high                SMALLINT NOT NULL
);

-- Official 2018 ACT / College Board Concordance Table (ACT 9-36 <-> SAT 590-1600)
INSERT INTO ref_act_sat_concordance (act_composite, sat_concorded_composite, sat_range_low, sat_range_high) VALUES
    (36, 1590, 1570, 1600), (35, 1540, 1530, 1560), (34, 1500, 1490, 1520), (33, 1460, 1450, 1480),
    (32, 1430, 1420, 1440), (31, 1400, 1390, 1410), (30, 1370, 1360, 1380), (29, 1340, 1330, 1350),
    (28, 1310, 1300, 1320), (27, 1280, 1260, 1290), (26, 1240, 1230, 1250), (25, 1210, 1200, 1220),
    (24, 1180, 1160, 1190), (23, 1140, 1130, 1150), (22, 1110, 1100, 1120), (21, 1080, 1060, 1090),
    (20, 1040, 1030, 1050), (19, 1010,  990, 1020), (18,  970,  960,  980), (17,  930,  920,  950),
    (16,  890,  880,  910), (15,  850,  830,  870), (14,  800,  780,  820), (13,  760,  730,  770),
    (12,  710,  690,  720), (11,  670,  650,  680), (10,  630,  620,  640), ( 9,  590,  590,  610);

CREATE TABLE sis_student_test_scores (
    test_score_id                 BIGSERIAL PRIMARY KEY,
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    test_type_code                VARCHAR(12) NOT NULL CHECK (test_type_code IN (
        'SAT', 'ACT', 'AP_CALC', 'AP_CS', 'IB', 'ALEKS_MATH', 'WRITE_PLAC'
    )),
    test_scale_version            VARCHAR(12) NOT NULL DEFAULT 'SAT_2016' CHECK (test_scale_version IN (
        'SAT_2016', 'SAT_2005', 'ACT_STD', 'ACT_ENH', 'AP_5PT', 'IB_7PT', 'ALEKS_100', 'PLAC_STD'
    )),
    test_date                     DATE NOT NULL,
    composite_score               SMALLINT NOT NULL,
    subscore_erw                  SMALLINT,
    subscore_english              SMALLINT,
    subscore_math                 SMALLINT,
    subscore_reading              SMALLINT,
    subscore_science              SMALLINT,
    is_official                   BOOLEAN NOT NULL DEFAULT TRUE,
    is_considered_in_decision     BOOLEAN NOT NULL DEFAULT TRUE,
    is_superscore_eligible        BOOLEAN NOT NULL DEFAULT TRUE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SLATE_CRM',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

CREATE INDEX idx_tests_person_type_dt ON sis_student_test_scores (person_id, test_type_code, test_date);

CREATE TABLE sis_student_prior_education (
    prior_ed_id                   BIGSERIAL PRIMARY KEY,
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    institution_ceeb              VARCHAR(8) NOT NULL,
    institution_name              VARCHAR(100) NOT NULL,
    institution_type_code         VARCHAR(12) NOT NULL CHECK (institution_type_code IN ('HIGH_SCHOOL', 'CC_2YR', 'UNIV_4YR')),
    institution_state_code        CHAR(2),
    graduation_date               DATE,
    prior_gpa                     NUMERIC(5, 3) CHECK (prior_gpa IS NULL OR (prior_gpa >= 0.000 AND prior_gpa <= 100.000)),
    gpa_scale                     NUMERIC(5, 2) NOT NULL DEFAULT 4.00 CHECK (gpa_scale IN (4.00, 5.00, 100.00)),
    is_weighted_gpa               BOOLEAN NOT NULL DEFAULT FALSE,
    normalized_gpa_4pt            NUMERIC(4, 3) CHECK (normalized_gpa_4pt IS NULL OR (normalized_gpa_4pt >= 0.000 AND normalized_gpa_4pt <= 4.000)),
    class_rank                    INTEGER,
    class_size                    INTEGER,
    degree_earned_code            VARCHAR(8),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SLATE_CRM',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

-- -----------------------------------------------------------------------------
-- 3.10 Bursar / Student Accounts & IPEDS Finance Functional GL
-- -----------------------------------------------------------------------------
CREATE TABLE ref_charge_codes (
    charge_code                   VARCHAR(16) PRIMARY KEY,
    charge_desc                   VARCHAR(80) NOT NULL,
    charge_category               VARCHAR(16) NOT NULL CHECK (charge_category IN (
        'TUITION', 'MANDATORY_FEE', 'COURSE_FEE', 'HOUSING', 'MEAL_PLAN', 'WAIVER', 'REFUND'
    )),
    gl_account_code               VARCHAR(16) NOT NULL,
    is_tuition_revenue            BOOLEAN NOT NULL DEFAULT FALSE,
    is_auxiliary_revenue          BOOLEAN NOT NULL DEFAULT FALSE,
    is_mandatory_fee              BOOLEAN NOT NULL DEFAULT FALSE
);

INSERT INTO ref_charge_codes (
    charge_code, charge_desc, charge_category, gl_account_code,
    is_tuition_revenue, is_auxiliary_revenue, is_mandatory_fee
) VALUES
    ('TUITION_UG',    'Undergraduate Tuition',                 'TUITION',       '40100-TUIT', TRUE,  FALSE, FALSE),
    ('TUITION_GR',    'Graduate / Prof Tuition',               'TUITION',       '40120-TUIT', TRUE,  FALSE, FALSE),
    ('FEE_MAND',      'Mandatory Student Services & Tech Fee', 'MANDATORY_FEE', '40200-FEES', TRUE,  FALSE, TRUE),
    ('FEE_DIFF_PROG', 'Differential Program Fee (ENG / NURS)', 'COURSE_FEE',    '40220-DIFF', TRUE,  FALSE, FALSE),
    ('FEE_ONLN',      'Online Course Delivery Fee',            'COURSE_FEE',    '40250-ONLN', TRUE,  FALSE, FALSE),
    ('HOUSING_CHG',   'Campus Housing Term Charge',            'HOUSING',       '45100-HOUS', FALSE, TRUE,  FALSE),
    ('MEAL_CHG',      'Campus Dining Meal Plan Charge',        'MEAL_PLAN',     '45200-MEAL', FALSE, TRUE,  FALSE),
    ('WAIV_RES',      'Residency / Institutional Tuition Waiver','WAIVER',      '49100-WAIV', TRUE,  FALSE, FALSE),
    ('REFUND_R2T4',   'Post-Withdrawal Prorated Tuition Refund','REFUND',       '49200-REFD', TRUE,  FALSE, FALSE);

CREATE TABLE sis_student_charges (
    charge_id                     BIGSERIAL PRIMARY KEY,
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    career_id                     BIGINT NOT NULL REFERENCES sis_student_career(career_id),
    term_code                     VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    fiscal_year                   SMALLINT NOT NULL,
    charge_code                   VARCHAR(16) NOT NULL REFERENCES ref_charge_codes(charge_code),
    charge_status_code            VARCHAR(12) NOT NULL DEFAULT 'BILLED' CHECK (charge_status_code IN ('BILLED', 'ADJUSTED', 'REVERSED')),
    charge_date                   DATE NOT NULL,
    gross_amount                  NUMERIC(10, 2) NOT NULL,
    waiver_amount                 NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    refund_amount                 NUMERIC(10, 2) NOT NULL DEFAULT 0.00,
    net_billed_amount             NUMERIC(10, 2) NOT NULL,
    is_frozen                     BOOLEAN NOT NULL DEFAULT TRUE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'BURSAR_SIS',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

CREATE INDEX idx_charges_person_term ON sis_student_charges (person_id, term_code, charge_code);

CREATE TABLE sis_student_payments (
    payment_id                    BIGSERIAL PRIMARY KEY,
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    term_code                     VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    payment_date                  DATE NOT NULL,
    payment_source_code           VARCHAR(16) NOT NULL CHECK (payment_source_code IN (
        'FA_DISB', 'OUT_OF_POCKET', 'PLAN_529', 'EMPLOYER_SPONS', 'VA_GIBILL', 'WRITE_OFF'
    )),
    amount_usd                    NUMERIC(10, 2) NOT NULL CHECK (amount_usd >= 0),
    is_third_party_sponsor        BOOLEAN NOT NULL DEFAULT FALSE,
    is_bad_debt_writeoff          BOOLEAN NOT NULL DEFAULT FALSE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'BURSAR_SIS',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

CREATE TABLE gl_finance_transactions (
    gl_tx_id                      BIGSERIAL PRIMARY KEY,
    fiscal_year                   SMALLINT NOT NULL,
    term_code                     VARCHAR(6) REFERENCES ref_terms(term_code),
    campus_code                   VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    fund_type_code                VARCHAR(20) NOT NULL CHECK (fund_type_code IN (
        'UNRESTRICTED_OP', 'RESTRICTED_ENDOW', 'FEDERAL_SPONSORED', 'STATE_APPROPRIATED', 'AUXILIARY'
    )),
    ipeds_functional_class        VARCHAR(28) NOT NULL CHECK (ipeds_functional_class IN (
        'REV_TUITION_NET', 'REV_STATE_APPROP', 'REV_FED_GRANTS', 'REV_AUXILIARY', 'REV_GIFTS_ENDOW',
        'EXP_INSTRUCTION', 'EXP_RESEARCH', 'EXP_ACAD_SUPPORT', 'EXP_STUDENT_SVC',
        'EXP_INST_SUPPORT', 'EXP_AUXILIARY', 'EXP_SCHOLARSHIP_ALLOWANCE'
    )),
    natural_account_code          VARCHAR(16) NOT NULL,
    amount_usd                    NUMERIC(14, 2) NOT NULL,
    posted_date                   DATE NOT NULL,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'FINANCE_GL',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

-- -----------------------------------------------------------------------------
-- 3.11 Facilities, Classrooms & Instructional Space Utilization
-- -----------------------------------------------------------------------------
CREATE TABLE ref_buildings (
    building_code                 VARCHAR(12) PRIMARY KEY,
    campus_code                   VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    building_name                 VARCHAR(80) NOT NULL,
    year_built                    SMALLINT NOT NULL,
    year_renovated                SMALLINT,
    asf_gross_sqft                INTEGER NOT NULL CHECK (asf_gross_sqft > 0),
    asf_instructional_sqft        INTEGER NOT NULL CHECK (asf_instructional_sqft >= 0),
    deferred_maintenance_usd      NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    facility_condition_index      NUMERIC(4, 3) NOT NULL CHECK (facility_condition_index BETWEEN 0.000 AND 1.000)
);

CREATE TABLE ref_rooms (
    room_id                       VARCHAR(20) PRIMARY KEY,
    building_code                 VARCHAR(12) NOT NULL REFERENCES ref_buildings(building_code),
    room_number                   VARCHAR(12) NOT NULL,
    room_type_code                VARCHAR(16) NOT NULL CHECK (room_type_code IN (
        'LECTURE', 'SEMINAR', 'LAB', 'AUDITORIUM', 'STUDIO'
    )),
    seat_capacity                 SMALLINT NOT NULL CHECK (seat_capacity > 0),
    asf_sqft                      INTEGER NOT NULL CHECK (asf_sqft > 0),
    has_hybrid_av                 BOOLEAN NOT NULL DEFAULT FALSE,
    is_general_purpose_classroom  BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE sis_section_meetings (
    term_code                     VARCHAR(6) NOT NULL,
    crn                           VARCHAR(8) NOT NULL,
    meeting_seq                   SMALLINT NOT NULL DEFAULT 1,
    building_code                 VARCHAR(12) REFERENCES ref_buildings(building_code),
    room_id                       VARCHAR(20) REFERENCES ref_rooms(room_id),
    days_pattern                  VARCHAR(7) NOT NULL,
    start_time                    TIME,
    end_time                      TIME,
    weekly_contact_hours          NUMERIC(4, 2) NOT NULL CHECK (weekly_contact_hours >= 0),
    is_prime_time                 BOOLEAN NOT NULL DEFAULT FALSE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'SIS_OLTP',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (term_code, crn, meeting_seq),
    FOREIGN KEY (term_code, crn) REFERENCES sis_class_sections(term_code, crn)
);

-- -----------------------------------------------------------------------------
-- 3.12 Campus Housing & Dining Meal Plans
-- -----------------------------------------------------------------------------
CREATE TABLE ref_residence_halls (
    hall_code                     VARCHAR(12) PRIMARY KEY,
    campus_code                   VARCHAR(8) NOT NULL REFERENCES ref_campuses(campus_code),
    hall_name                     VARCHAR(80) NOT NULL,
    hall_tier                     VARCHAR(16) NOT NULL CHECK (hall_tier IN ('TRADITIONAL', 'SUITE', 'APARTMENT')),
    design_bed_capacity           INTEGER NOT NULL CHECK (design_bed_capacity > 0),
    offline_maintenance_beds      INTEGER NOT NULL DEFAULT 0 CHECK (offline_maintenance_beds >= 0),
    term_rate_usd                 NUMERIC(8, 2) NOT NULL CHECK (term_rate_usd >= 0),
    year_built                    SMALLINT NOT NULL
);

CREATE TABLE sis_housing_assignments (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    career_id                     BIGINT NOT NULL REFERENCES sis_student_career(career_id),
    term_code                     VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    hall_code                     VARCHAR(12) NOT NULL REFERENCES ref_residence_halls(hall_code),
    room_occupancy_type           VARCHAR(12) NOT NULL CHECK (room_occupancy_type IN ('SINGLE', 'DOUBLE', 'SUITE')),
    housing_status_code           VARCHAR(12) NOT NULL CHECK (housing_status_code IN ('ASSIGNED', 'CHECKED_IN', 'CANCELLED', 'MOVED_OUT')),
    billed_housing_rate           NUMERIC(8, 2) NOT NULL CHECK (billed_housing_rate >= 0),
    prorated_credit_usd           NUMERIC(8, 2) NOT NULL DEFAULT 0.00 CHECK (prorated_credit_usd >= 0),
    move_in_date                  DATE,
    move_out_date                 DATE,
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'HOUSING_SYS',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, career_id, term_code)
);

CREATE TABLE sis_meal_plan_assignments (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    term_code                     VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    meal_plan_code                VARCHAR(16) NOT NULL CHECK (meal_plan_code IN ('UNLIM_PLUS', 'BLOCK_150', 'COMMUTER_50')),
    billed_meal_rate              NUMERIC(8, 2) NOT NULL CHECK (billed_meal_rate >= 0),
    plan_status_code              VARCHAR(12) NOT NULL DEFAULT 'ACTIVE',
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'HOUSING_SYS',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, term_code)
);

-- -----------------------------------------------------------------------------
-- 3.13 Alumni Advancement (VSE) & NACE First-Destination Outcomes
-- -----------------------------------------------------------------------------
CREATE TABLE adv_constituents (
    constituent_id                BIGSERIAL PRIMARY KEY,
    person_id                     BIGINT REFERENCES sis_person_identity(person_id),
    constituent_type_code         VARCHAR(12) NOT NULL CHECK (constituent_type_code IN ('ALUMNI', 'PARENT', 'FRIEND', 'FOUNDATION')),
    first_degree_year             SMALLINT,
    primary_college_code          VARCHAR(6),
    is_living                     BOOLEAN NOT NULL DEFAULT TRUE,
    is_degree_holder              BOOLEAN NOT NULL DEFAULT TRUE,
    is_solicitable                BOOLEAN NOT NULL DEFAULT TRUE,
    lifetime_giving_usd           NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    wealth_rating_tier            VARCHAR(8),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'ADVANCE_CRM',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

CREATE TABLE adv_gifts_pledges (
    gift_id                       BIGSERIAL PRIMARY KEY,
    constituent_id                BIGINT NOT NULL REFERENCES adv_constituents(constituent_id),
    fiscal_year                   SMALLINT NOT NULL,
    gift_date                     DATE NOT NULL,
    gift_type_code                VARCHAR(16) NOT NULL CHECK (gift_type_code IN ('OUTRIGHT', 'PLEDGE_PAYMENT', 'PLANNED', 'MATCHING')),
    designation_purpose           VARCHAR(20) NOT NULL CHECK (designation_purpose IN (
        'ANNUAL_FUND', 'SCHOLARSHIP_ENDOW', 'CAPITAL', 'FACULTY_CHAIR', 'ATHLETICS'
    )),
    fund_restriction_type         VARCHAR(20) NOT NULL CHECK (fund_restriction_type IN (
        'UNRESTRICTED', 'RESTRICTED_ENDOW', 'RESTRICTED_CURRENT'
    )),
    is_hard_credit                BOOLEAN NOT NULL DEFAULT TRUE,
    pledge_commitment_usd         NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (pledge_commitment_usd >= 0),
    amount_usd                    NUMERIC(12, 2) NOT NULL CHECK (amount_usd > 0),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'ADVANCE_CRM',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER
);

CREATE TABLE adv_alumni_outcomes (
    person_id                     BIGINT NOT NULL REFERENCES sis_person_identity(person_id),
    career_id                     BIGINT NOT NULL REFERENCES sis_student_career(career_id),
    award_term_code               VARCHAR(6) NOT NULL REFERENCES ref_terms(term_code),
    survey_window_months          SMALLINT NOT NULL DEFAULT 6,
    outcome_status_code           VARCHAR(16) NOT NULL CHECK (outcome_status_code IN (
        'EMPLOYED_FT', 'EMPLOYED_PT', 'GRAD_SCHOOL', 'MILITARY', 'VOLUNTEER', 'SEEKING', 'NOT_SEEKING'
    )),
    is_in_field_employment        BOOLEAN,
    employer_industry_naics       VARCHAR(6),
    annual_starting_salary_usd    NUMERIC(10, 2) CHECK (annual_starting_salary_usd IS NULL OR annual_starting_salary_usd >= 0),
    continuing_ed_institution     VARCHAR(100),
    knowledge_rate_source         VARCHAR(16) NOT NULL DEFAULT 'SURVEY'
        CHECK (knowledge_rate_source IN ('SURVEY', 'LINKEDIN_NSC', 'CAREER_SVC')),
    source_system_code            VARCHAR(16) NOT NULL DEFAULT 'CAREER_OUT',
    source_user_id                VARCHAR(64),
    created_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    updated_at                    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by                    VARCHAR(64) NOT NULL DEFAULT SESSION_USER,
    PRIMARY KEY (person_id, career_id, award_term_code)
);

-- -----------------------------------------------------------------------------
-- 4. Attach Automatic Audit Triggers (created_at, updated_at, updated_by)
-- -----------------------------------------------------------------------------
CREATE TRIGGER trg_person_audit BEFORE INSERT OR UPDATE ON sis_person_identity
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_career_audit BEFORE INSERT OR UPDATE ON sis_student_career
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_str_audit BEFORE INSERT OR UPDATE ON sis_student_term_record
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_pps_audit BEFORE INSERT OR UPDATE ON sis_student_program_plan_stack
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_catalog_audit BEFORE INSERT OR UPDATE ON sis_course_catalog
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_sections_audit BEFORE INSERT OR UPDATE ON sis_class_sections
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_regs_audit BEFORE INSERT OR UPDATE ON sis_student_registrations
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_aid_audit BEFORE INSERT OR UPDATE ON sis_financial_aid_awards
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_apps_audit BEFORE INSERT OR UPDATE ON sis_admissions_applications
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_comp_audit BEFORE INSERT OR UPDATE ON sis_degree_completions
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_fac_audit BEFORE INSERT OR UPDATE ON sis_faculty_appointments
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_trns_audit BEFORE INSERT OR UPDATE ON sis_transfer_credits
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_sec_inst_audit BEFORE INSERT OR UPDATE ON sis_section_instructors
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_cohorts_audit BEFORE INSERT OR UPDATE ON sis_student_cohorts
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_holds_audit BEFORE INSERT OR UPDATE ON sis_student_holds
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_advisors_audit BEFORE INSERT OR UPDATE ON sis_advisor_assignments
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_tests_audit BEFORE INSERT OR UPDATE ON sis_student_test_scores
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_priored_audit BEFORE INSERT OR UPDATE ON sis_student_prior_education
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_charges_audit BEFORE INSERT OR UPDATE ON sis_student_charges
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_payments_audit BEFORE INSERT OR UPDATE ON sis_student_payments
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_gl_audit BEFORE INSERT OR UPDATE ON gl_finance_transactions
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_meetings_audit BEFORE INSERT OR UPDATE ON sis_section_meetings
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_housing_audit BEFORE INSERT OR UPDATE ON sis_housing_assignments
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_meal_audit BEFORE INSERT OR UPDATE ON sis_meal_plan_assignments
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_constit_audit BEFORE INSERT OR UPDATE ON adv_constituents
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_gifts_audit BEFORE INSERT OR UPDATE ON adv_gifts_pledges
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
CREATE TRIGGER trg_outcomes_audit BEFORE INSERT OR UPDATE ON adv_alumni_outcomes
    FOR EACH ROW EXECUTE FUNCTION set_audit_columns();
-- -----------------------------------------------------------------------------
-- 5. Standard Reference-Joined Views (_vw suffix, zero-gap 3NF projections)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW sis_student_term_record_vw AS
WITH person_ipeds AS (
    SELECT
        pi.*,
        CASE
            WHEN pi.citizenship_code <> 'US' AND pi.visa_type IS NOT NULL THEN 1
            WHEN pi.is_hispanic_latino IS TRUE THEN 2
            WHEN (
                (CASE WHEN pi.is_race_aian  THEN 1 ELSE 0 END) +
                (CASE WHEN pi.is_race_asian THEN 1 ELSE 0 END) +
                (CASE WHEN pi.is_race_black THEN 1 ELSE 0 END) +
                (CASE WHEN pi.is_race_nhpi  THEN 1 ELSE 0 END) +
                (CASE WHEN pi.is_race_white THEN 1 ELSE 0 END)
            ) >= 2 THEN 8
            WHEN pi.is_race_aian  THEN 3
            WHEN pi.is_race_asian THEN 4
            WHEN pi.is_race_black THEN 5
            WHEN pi.is_race_nhpi  THEN 6
            WHEN pi.is_race_white THEN 7
            ELSE 9
        END::SMALLINT AS ipeds_race_ethnicity_code
    FROM sis_person_identity AS pi
),
primary_stack AS (
    SELECT
        pps.*,
        ROW_NUMBER() OVER (
            PARTITION BY pps.person_id, pps.career_id, pps.term_code
            ORDER BY
                CASE WHEN pps.program_status_code = 'ACTV' THEN 0 ELSE 1 END,
                CASE WHEN pps.is_primary_for_career THEN 0 ELSE 1 END,
                pps.program_seq ASC,
                pps.plan_seq ASC,
                pps.effdt DESC,
                pps.effseq DESC
        ) AS stack_rn
    FROM sis_student_program_plan_stack AS pps
)
SELECT
    str.person_id,
    str.career_id,
    sc.career_code,
    sc.career_seq,
    sc.admit_term_code AS career_admit_term_code,
    sc.admit_type_code AS career_admit_type_code,
    sc.career_status_code,
    pi.university_id,
    str.term_code,
    t.term_desc,
    t.academic_year,
    t.academic_year_label,
    t.aid_year,
    t.aid_year_label,
    tc.start_date,
    tc.census_date,
    tc.midterm_date,
    tc.end_date,
    str.student_campus_code,
    sc_camp.campus_name AS student_campus_name,
    sc_camp.institution_code,
    sc_camp.ipeds_unitid,
    str.student_type_code,
    str.enrollment_status_code,
    es.enrollment_status_desc,
    es.counts_as_enrolled,
    es.counts_in_census,
    es.is_term_withdrawal,
    str.term_withdrawn_at,
    str.term_withdrawn_by,
    str.term_withdrawal_reason_code,
    str.last_attendance_date,
    str.enrollment_load_code,
    str.residency_code,
    rc.residency_desc,
    rc.state_slds_residency_code,
    rc.tuition_rate_tier,
    rc.is_in_state_pbf_eligible,
    ps.stack_id,
    ps.program_code,
    ps.plan_code,
    ps.subplan_code,
    ps.program_campus_code,
    ps.program_status_code,
    xwalk.plan_type_code,
    xwalk.college_code,
    xwalk.dept_code,
    xwalk.degree_code,
    xwalk.program_title,
    xwalk.plan_title,
    xwalk.cip_code_6,
    xwalk.cip_title,
    xwalk.ipeds_award_level_code,
    xwalk.is_dhs_stem_designated,
    xwalk.is_stem_pbf_eligible,
    xwalk.state_program_code,
    xwalk.hegis_code,
    xwalk.accreditation_body_code,
    xwalk.primary_soc_code,
    xwalk.offering_status_code,
    pi.is_hispanic_latino,
    pi.is_race_aian,
    pi.is_race_asian,
    pi.is_race_black,
    pi.is_race_nhpi,
    pi.is_race_white,
    pi.ipeds_race_ethnicity_code,
    ipeds.ipeds_category_label,
    ipeds.is_urm,
    pi.sex_code,
    pi.is_first_gen,
    pi.has_ferpa_directory_opt_out,
    str.is_pell_eligible,
    str.is_frozen,
    str.frozen_at,
    str.frozen_by,
    str.attempted_credits,
    str.earned_credits,
    str.term_gpa,
    str.cum_gpa
FROM sis_student_term_record AS str
INNER JOIN sis_student_career AS sc
    ON str.career_id = sc.career_id
INNER JOIN person_ipeds AS pi
    ON str.person_id = pi.person_id
LEFT JOIN primary_stack AS ps
    ON str.person_id = ps.person_id
    AND str.career_id = ps.career_id
    AND str.term_code = ps.term_code
    AND ps.stack_rn = 1
LEFT JOIN ref_campuses AS sc_camp
    ON str.student_campus_code = sc_camp.campus_code
LEFT JOIN ref_enrollment_status_codes AS es
    ON str.enrollment_status_code = es.enrollment_status_code
LEFT JOIN ref_terms AS t
    ON str.term_code = t.term_code
LEFT JOIN ref_term_calendar AS tc
    ON str.term_code = tc.term_code AND sc.career_code = tc.career_code
LEFT JOIN ref_ipeds_race_ethnicity AS ipeds
    ON pi.ipeds_race_ethnicity_code = ipeds.ipeds_race_ethnicity_code
LEFT JOIN xw_program_plan AS xwalk
    ON ps.program_code = xwalk.program_code
    AND ps.plan_code = xwalk.plan_code
    AND ps.subplan_code = xwalk.subplan_code
    AND xwalk.campus_code = COALESCE(
        (SELECT cw.campus_code FROM xw_program_plan AS cw
         WHERE cw.program_code = ps.program_code
           AND cw.plan_code = ps.plan_code
           AND cw.subplan_code = ps.subplan_code
           AND cw.campus_code = ps.program_campus_code
           AND str.term_code >= cw.effective_from_term
           AND (cw.effective_to_term IS NULL OR str.term_code <= cw.effective_to_term)
         LIMIT 1),
        '*'
    )
    AND str.term_code >= xwalk.effective_from_term
    AND (xwalk.effective_to_term IS NULL OR str.term_code <= xwalk.effective_to_term)
LEFT JOIN ref_residency_codes AS rc
    ON str.residency_code = rc.residency_code
    AND str.term_code >= rc.effective_from_term
    AND (rc.effective_to_term IS NULL OR str.term_code <= rc.effective_to_term);

CREATE OR REPLACE VIEW sis_student_registrations_vw AS
SELECT
    r.person_id,
    r.career_id,
    sc.career_code,
    r.term_code,
    t.academic_year,
    tc.census_date AS career_census_date,
    r.crn,
    cs.course_id,
    cc.subject_code,
    cc.course_number,
    cs.section_number,
    cc.course_title,
    cc.course_level_code,
    cc.course_status_code,
    cc.cip_code_6,
    cc.college_code,
    cc.dept_code,
    cc.is_gateway_course,
    cc.is_gen_ed,
    cc.gen_ed_domain_code,
    cc.is_developmental,
    cs.class_campus_code,
    cs.instructional_method_code,
    cs.component_code,
    cs.is_primary_component,
    cs.session_code,
    cs.session_census_date,
    cs.combined_section_id,
    cs.is_combined_primary,
    cs.class_status_code,
    cs.instructor_id,
    fa.appointment_campus_code,
    fa.rank_code AS instructor_rank_code,
    fa.tenure_status_code AS instructor_tenure_status_code,
    r.reg_status_code,
    rs.reg_status_desc,
    rs.counts_as_enrolled,
    rs.counts_in_census,
    rs.counts_as_withdrawal,
    rs.is_active_registration,
    r.credit_hours_billed,
    r.grade_mode_code,
    (r.grade_mode_code = 'PF') AS is_pass_fail,
    r.final_grade,
    r.grade_date,
    r.amended_grade,
    r.amended_grade_at,
    r.amended_grade_by,
    r.amended_grade_reason_code,
    COALESCE(r.amended_grade, r.final_grade) AS effective_final_grade,
    (r.amended_grade IS NOT NULL) AS is_grade_amended,
    gc.grade_points AS effective_grade_points,
    gc.counts_in_gpa,
    gc.counts_as_earned,
    r.repeat_status_code,
    (COALESCE(gc.counts_as_dfw, FALSE) OR rs.counts_as_withdrawal) AS is_dfw,
    r.enrolled_at,
    r.dropped_at,
    r.withdrawn_at,
    r.is_frozen,
    r.frozen_at
FROM sis_student_registrations AS r
INNER JOIN sis_student_career AS sc
    ON r.career_id = sc.career_id
INNER JOIN sis_class_sections AS cs
    ON r.term_code = cs.term_code AND r.crn = cs.crn
INNER JOIN sis_course_catalog AS cc
    ON cs.course_id = cc.course_id
LEFT JOIN sis_faculty_appointments AS fa
    ON cs.instructor_id = fa.person_id AND cs.term_code = fa.term_code
LEFT JOIN ref_reg_status_codes AS rs
    ON r.reg_status_code = rs.reg_status_code
LEFT JOIN ref_grade_codes AS gc
    ON COALESCE(r.amended_grade, r.final_grade) = gc.grade_code
LEFT JOIN ref_terms AS t
    ON r.term_code = t.term_code
LEFT JOIN ref_term_calendar AS tc
    ON r.term_code = tc.term_code AND sc.career_code = tc.career_code;

CREATE OR REPLACE VIEW sis_degree_completions_vw AS
SELECT
    dc.person_id,
    dc.career_id,
    sc.career_code,
    dc.stack_id,
    pps.program_seq,
    pps.plan_seq,
    pps.program_status_code AS stack_status_code,
    dc.award_term_code,
    t.academic_year,
    dc.degree_seq,
    dc.award_campus_code,
    c.campus_name AS award_campus_name,
    dc.program_code,
    dc.plan_code,
    dc.subplan_code,
    dc.ipeds_major_num,
    xwalk.plan_type_code,
    xwalk.degree_code,
    xwalk.ipeds_award_level_code,
    xwalk.program_title,
    xwalk.plan_title,
    xwalk.cip_code_6,
    xwalk.cip_title,
    xwalk.is_dhs_stem_designated,
    xwalk.is_stem_pbf_eligible,
    xwalk.state_program_code,
    xwalk.hegis_code,
    xwalk.primary_soc_code,
    dc.conferral_date,
    dc.honors_code,
    dc.is_primary_award
FROM sis_degree_completions AS dc
INNER JOIN sis_student_career AS sc
    ON dc.career_id = sc.career_id
LEFT JOIN sis_student_program_plan_stack AS pps
    ON dc.stack_id = pps.stack_id
LEFT JOIN ref_campuses AS c
    ON dc.award_campus_code = c.campus_code
LEFT JOIN xw_program_plan AS xwalk
    ON dc.program_code = xwalk.program_code
    AND dc.plan_code = xwalk.plan_code
    AND dc.subplan_code = xwalk.subplan_code
    AND xwalk.campus_code = COALESCE(
        (SELECT cw.campus_code FROM xw_program_plan AS cw
         WHERE cw.program_code = dc.program_code
           AND cw.plan_code = dc.plan_code
           AND cw.subplan_code = dc.subplan_code
           AND cw.campus_code = dc.award_campus_code
           AND dc.award_term_code >= cw.effective_from_term
           AND (cw.effective_to_term IS NULL OR dc.award_term_code <= cw.effective_to_term)
         LIMIT 1),
        '*'
    )
    AND dc.award_term_code >= xwalk.effective_from_term
    AND (xwalk.effective_to_term IS NULL OR dc.award_term_code <= xwalk.effective_to_term)
LEFT JOIN ref_terms AS t
    ON dc.award_term_code = t.term_code;

CREATE OR REPLACE VIEW sis_financial_aid_awards_vw AS
SELECT
    fa.person_id,
    pi.university_id,
    fa.aid_year,
    fa.fund_code,
    fc.fund_group_code,
    fc.parent_fund_group_code,
    fc.gl_fund_type_code,
    fc.cost_center_code,
    fc.funding_pool_code,
    fc.fund_title,
    fc.fund_source_code,
    fc.fund_type_code,
    fc.ipeds_aid_category,
    fc.reporting_sort_order,
    fc.is_title_iv,
    fc.is_need_based,
    fc.is_merit_based,
    fc.is_pell_grant,
    fa.sai_index,
    fa.cost_of_attendance,
    fa.offered_amount,
    fa.accepted_amount,
    fa.disbursed_amount,
    fa.cancelled_amount,
    fa.offer_date,
    fa.offered_at,
    fa.offered_by,
    fa.accepted_at,
    fa.accepted_by,
    fa.disbursement_date,
    fa.disbursed_at,
    fa.disbursed_by,
    fa.cancelled_at,
    fa.cancelled_by,
    fa.aid_status_code,
    fa.aid_adjustment_reason_code,
    fa.is_frozen,
    fa.frozen_at,
    fa.frozen_by,
    fa.source_system_code,
    fa.source_user_id,
    fa.created_at,
    fa.created_by,
    fa.updated_at,
    fa.updated_by
FROM sis_financial_aid_awards AS fa
INNER JOIN sis_person_identity AS pi
    ON fa.person_id = pi.person_id
INNER JOIN ref_aid_fund_codes AS fc
    ON fa.fund_code = fc.fund_code;

CREATE OR REPLACE VIEW sis_admissions_applications_vw AS
SELECT
    aa.person_id,
    pi.university_id,
    aa.admit_term_code,
    t.academic_year,
    tc.start_date AS term_start_date,
    tc.census_date AS term_census_date,
    aa.app_seq,
    aa.admit_type_code,
    aa.intended_campus_code,
    c.campus_name AS intended_campus_name,
    aa.intended_career_code,
    aa.intended_program_code,
    aa.intended_plan_code,
    xwalk.college_code AS intended_college_code,
    xwalk.dept_code AS intended_dept_code,
    xwalk.cip_code_6 AS intended_cip_code_6,
    aa.decision_code,
    aa.is_prospect,
    aa.prospected_at,
    aa.is_applied,
    aa.applied_at,
    aa.is_complete,
    aa.completed_at,
    aa.is_admitted,
    aa.admitted_at,
    aa.is_confirmed,
    aa.confirmed_at,
    aa.is_registered,
    aa.registered_at,
    aa.is_matriculated,
    aa.matriculated_at,
    (aa.is_confirmed AND NOT aa.is_matriculated) AS is_melted,
    aa.test_score_quintile,
    aa.hs_gpa,
    aa.source_system_code
FROM sis_admissions_applications AS aa
INNER JOIN sis_person_identity AS pi
    ON aa.person_id = pi.person_id
LEFT JOIN ref_campuses AS c
    ON aa.intended_campus_code = c.campus_code
LEFT JOIN ref_terms AS t
    ON aa.admit_term_code = t.term_code
LEFT JOIN ref_term_calendar AS tc
    ON aa.admit_term_code = tc.term_code AND aa.intended_career_code = tc.career_code
LEFT JOIN xw_program_plan AS xwalk
    ON aa.intended_program_code = xwalk.program_code
    AND aa.intended_plan_code = xwalk.plan_code
    AND xwalk.subplan_code = ''
    AND xwalk.campus_code = COALESCE(
        (SELECT cw.campus_code FROM xw_program_plan AS cw
         WHERE cw.program_code = aa.intended_program_code
           AND cw.plan_code = aa.intended_plan_code
           AND cw.subplan_code = ''
           AND cw.campus_code = aa.intended_campus_code
           AND aa.admit_term_code >= cw.effective_from_term
           AND (cw.effective_to_term IS NULL OR aa.admit_term_code <= cw.effective_to_term)
         LIMIT 1),
        '*'
    )
    AND aa.admit_term_code >= xwalk.effective_from_term
    AND (xwalk.effective_to_term IS NULL OR aa.admit_term_code <= xwalk.effective_to_term);

CREATE OR REPLACE VIEW sis_transfer_credits_vw AS
SELECT
    tc.transfer_credit_id,
    tc.person_id,
    pi.university_id,
    tc.career_id,
    sc.career_code,
    tc.applied_term_code,
    t.academic_year,
    tc.credit_source_type_code,
    tc.source_institution_ceeb,
    tc.source_course_code,
    tc.equivalent_course_id,
    cc.subject_code AS equivalent_subject_code,
    cc.course_number AS equivalent_course_number,
    cc.course_title AS equivalent_course_title,
    cc.cip_code_6 AS equivalent_cip_code_6,
    tc.credits_attempted,
    tc.credits_accepted,
    tc.transfer_grade,
    tc.is_applied_to_degree
FROM sis_transfer_credits AS tc
INNER JOIN sis_person_identity AS pi
    ON tc.person_id = pi.person_id
INNER JOIN sis_student_career AS sc
    ON tc.career_id = sc.career_id
LEFT JOIN ref_terms AS t
    ON tc.applied_term_code = t.term_code
LEFT JOIN sis_course_catalog AS cc
    ON tc.equivalent_course_id = cc.course_id;
