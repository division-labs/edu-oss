# SOP-02: State SLDS Export & NSC StudentTracker 3.0

Implemented in `06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py` and `nsc/nsc_studenttracker_exchange.py`, and executed automatically by Dagster (`phase6_statutory_and_sem_exports`).

## 1. Pre-Submission 10-Rule SLDS Edit Check (`SLDS-01` – `SLDS-10`)

- `SLDS-01`: Non-empty census extract (`counts_in_census = true`)
- `SLDS-02`: Zero duplicate composite keys `(canonical_person_id, term_code, career_code, student_campus_code)`
- `SLDS-03`: Valid `YYYY1`/`2`/`3` `term_code`
- `SLDS-04`: Valid 6-digit CIP code (`^\d{6}$`)
- `SLDS-05`: Valid `student_campus_code`
- `SLDS-06`: Attempted credits within `[0, 30]`
- `SLDS-07`: Valid NCES IPEDS race/ethnicity code (`1..9`)
- `SLDS-08`: Valid sex code (`M`/`F`/`X`/`U`)
- `SLDS-09`: Valid academic `career_code`
- `SLDS-10`: **Zero-variance headcount reconciliation** against `main_gold.mart_census_control_totals`

## 2. CLI Execution Recipes

=== "Standard SLDS Export"

    ```bash
    ./.venv/bin/python 06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py
    ```

=== "Strict State Filing Gate"

    ```bash
    # Halts .psv release with non-zero exit if any of SLDS-01..SLDS-10 fail
    SLDS_STRICT=true ./.venv/bin/python 06-federal-reporting-accreditation-plan/state_slds/state_slds_export.py
    ```

=== "NSC StudentTracker 3.0 Exchange & Audit"

    ```bash
    # Parameterize OPEID & cohort term in .env (INSTITUTION_OPEID, NSC_COHORT_TERM_CODE)
    ./.venv/bin/python 06-federal-reporting-accreditation-plan/nsc/nsc_studenttracker_exchange.py
    ```
