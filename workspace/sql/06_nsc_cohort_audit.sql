-- Tabularis Statutory QA Recipe #06: NSC StudentTracker 3.0 External Outcomes Audit (#292)
-- Run inside Tabularis (`/dba/`, Analyst/Admin Lakehouse connection) after loading an NSC
-- return file (`SOP-02`) to verify match rate, transfer destinations, and external degrees.

SELECT
    two_year_four_year,
    public_private,
    college_state,
    COUNT(*) AS return_records,
    SUM(CASE WHEN is_record_found THEN 1 ELSE 0 END) AS matched_records,
    SUM(CASE WHEN is_external_graduate THEN 1 ELSE 0 END) AS external_graduates
FROM main_silver_staging.stg_nsc__outcomes
GROUP BY 1, 2, 3
ORDER BY matched_records DESC, college_state ASC;
