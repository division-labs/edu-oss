-- Tabularis Quarantine Triage Recipe #04: Unmapped CIP / Program-Plan Crosswalk Audit (#292)
-- Run inside Tabularis (`/dba/`, Analyst/Admin Lakehouse connection) when Dagster opens a
-- Frappe quarantine alert (`UNMAPPED_PROGRAM_CODE`) to identify missing rows for
-- `seeds/seed_program_plan_crosswalk.csv`.

SELECT
    program_code,
    plan_code,
    subplan_code,
    program_status_code,
    quarantine_reason_code,
    COUNT(DISTINCT person_id) AS affected_students,
    MAX(quarantined_at) AS latest_quarantined_at
FROM main_quarantine.quarantine_unmapped_programs
GROUP BY 1, 2, 3, 4, 5
ORDER BY affected_students DESC, program_code ASC, plan_code ASC;
