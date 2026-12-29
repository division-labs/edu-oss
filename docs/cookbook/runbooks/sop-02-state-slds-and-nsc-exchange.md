---
brief: Term-census State SLDS 10-rule edit-check runbook and monthly National Student
  Clearinghouse StudentTracker 3.0 fixed-width cohort exchange.
owner: Associate Director, Federal & State Reporting (IR)
frappe_queue: ir-steward-registrar
priority: High
review_cycle: term_census
sop_id: SOP-02
---

# SOP-02: State SLDS Export & NSC StudentTracker 3.0

> **Owner:** Associate Director, Federal & State Reporting (IR)  
> **Cadence:** Term Census & EOT (State SLDS) · Monthly Cohort Exchange (NSC StudentTracker 3.0)  
> **Automation:** Dagster `phase6_statutory_and_sem_exports` and `monthly_nsc_cohort_schedule`

## 1. Pre-Submission 10-Rule SLDS Edit Check (`SLDS-01` – `SLDS-10`)

Implemented in `06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py`, every pipe-delimited (`.psv`) State Longitudinal Data System submission must clear all 10 automated edit rules before release:

| Rule ID | Validation Check | Failure Impact |
| :--- | :--- | :--- |
| **`SLDS-01`** | Non-empty census extract (`counts_in_census = true`) | Blocks empty-file submission |
| **`SLDS-02`** | Zero duplicate composite keys `(canonical_person_id, term_code, career_code, student_campus_code)` | Prevents double-counted headcount |
| **`SLDS-03` – `SLDS-05`** | Valid `YYYY1`/`2`/`3` `term_code`, 6-digit CIP (`^\d{6}$`), and `student_campus_code` | Flags unmapped academic programs |
| **`SLDS-06` – `SLDS-09`** | Attempted credits in `[0, 30]`, IPEDS race/ethnicity (`1..9`), sex (`M`/`F`/`X`/`U`), valid `career_code` | Ensures state schema compliance |
| **`SLDS-10`** | **Zero-variance headcount reconciliation** against `main_gold.mart_census_control_totals` | Guarantees exact parity with IPEDS/Registrar |

## 2. NSC StudentTracker 3.0 Exchange & Return Audit

Implemented in `06-federal-reporting-accreditation-plan/nsc/nsc_studenttracker_exchange.py` and scheduled monthly via Dagster (`monthly_nsc_cohort_schedule`):

- **Fixed-Width Submission (`H1` / `D1` / `T1`):** Generates National Student Clearinghouse StudentTracker 3.0 header (`H1`), student detail (`D1` parameterized by `INSTITUTION_OPEID` and `NSC_COHORT_TERM_CODE`), and trailer (`T1`) records.
- **Return Ingestion & Transfer Tracking:** Subsequent-enrollment and degree-completion return files flow into `stg_nsc__outcomes`, enabling accurate transfer-out tracking for IPEDS Outcome Measures and longitudinal stop-out recovery analyses. Audit cohort parity in Tabularis with `workspace/sql/06_nsc_cohort_audit.sql`.
- **Statutory Vault & Privacy Handling:** Published `.psv` and NSC exchange artifacts land in MinIO `lakehouse-statutory-filings/{cycle}/{term}/` with SHA-256 manifests for `statutory-reader` download and `receipts/` confirmation upload. Raw NSC exchange files contain `L3_Confidential` student identifiers and stay strictly on the secured lakehouse export boundary, never exposed in public BI snapshots.

## 3. CLI Execution Recipes

=== "Standard SLDS Export"

    ```bash
    ./.venv/bin/python \
      06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py
    ```

=== "Strict State Filing Gate"

    ```bash
    # Halts .psv release with non-zero exit if any of SLDS-01..SLDS-10 fail
    SLDS_STRICT=true ./.venv/bin/python \
      06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py
    ```

=== "NSC StudentTracker 3.0 Exchange & Audit"

    ```bash
    # Parameterize INSTITUTION_OPEID & NSC_COHORT_TERM_CODE in .env
    ./.venv/bin/python \
      06-federal-reporting-accreditation-plan/nsc/nsc_studenttracker_exchange.py
    ```
