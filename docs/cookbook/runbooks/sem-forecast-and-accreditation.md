# 5-Year SEM Cohort Forecast & Accreditation Evidence

## 1. Cohort-Survival & Net Tuition Revenue Scenarios

`06-federal-reporting-accreditation-plan/sem_forecast/sem_cohort_forecast.py` projects 5-year institutional headcount, retention, 6-year graduation, state Performance-Based Funding (PBF), and Net Tuition Revenue (`UNRESTRICTED_OP` vs. `RESTRICTED_ENDOW`) across three planning scenarios (`Baseline`, `Target`, `Downside`) written to `data/exports/sem_5yr_forecast.json`.

## 2. Accreditation Evidence-as-Code

`06-federal-reporting-accreditation-plan/dbt_marts/render_accreditation_matrix.py` parses dbt's compiled `manifest.json` and `run_results.json` to verify live model & test execution backing HLC / SACSCOC accreditation criteria in `Accreditation-Evidence-Matrix.md`.

```bash
./.venv/bin/python 06-federal-reporting-accreditation-plan/sem_forecast/sem_cohort_forecast.py
./.venv/bin/python 06-federal-reporting-accreditation-plan/dbt_marts/render_accreditation_matrix.py
```
