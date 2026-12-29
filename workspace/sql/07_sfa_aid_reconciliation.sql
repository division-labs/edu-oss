-- Tabularis Statutory QA Recipe #07: IPEDS Student Financial Aid (SFA) & Orphan Aid Check (#292)
-- Run inside Tabularis (`/dba/`) ahead of IPEDS SFA Winter submission to verify cohort
-- student counts, Pell/grant averages, and zero orphan aid records before signing off.

SELECT
    academic_year,
    sfa_cohort_group,
    sfa_income_sai_band,
    student_n_suppressed,
    grant_recipients_n_suppressed,
    pell_recipients_n_suppressed,
    loan_recipients_n_suppressed,
    avg_grant_aid_usd_suppressed,
    avg_pell_aid_usd_suppressed,
    avg_net_price_title_iv_usd_suppressed,
    suppression_status
FROM main_gold.mart_ipeds_sfa_financial_aid
ORDER BY academic_year DESC, sfa_cohort_group ASC, sfa_income_sai_band ASC;
