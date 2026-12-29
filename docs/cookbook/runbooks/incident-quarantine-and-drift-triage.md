---
brief: Incident, Silver quarantine triage, and MAD drift response runbook for Dagster
  ELT sensors and Frappe Helpdesk routing.
owner: IR Director & Analytics Engineering
frappe_queue: ir-core-analytics
priority: High
review_cycle: quarterly
---

# Incident, Quarantine & Drift Triage Runbook

`edu-oss` eliminates silent data drops by routing upstream anomalies into dedicated Silver quarantine views (`main_quarantine.*`) and monitoring Gold trends dynamically in Dagster.

## Triage & Escalation Flow

```mermaid
flowchart TD
    D["Dagster Nightly ELT / Sensors"] -->|Asset Failure| P1["Frappe Ticket [P1_Critical]<br/>Queue: ir-core-analytics"]
    D -->|UNMAPPED_PROGRAM_CODE| P3A["Frappe Ticket [P3_Standard]<br/>Queue: ir-steward-registrar"]
    D -->|UNMAPPED_FUND_CODE| P3B["Frappe Ticket [P3_Standard]<br/>Queue: ir-steward-finaid"]
    D -->|CENSUS_CONTROL_VARIANCE| P2A["Frappe Ticket [P2_Urgent]<br/>Dual Control: Registrar + IR Director"]
    D -->|TITLE_IV_R2T4_OR_SAP_ALERT| P2B["Frappe Ticket [P2_Urgent]<br/>Queue: ir-steward-finaid"]
```

## 1. Automated Sensors & Ticket Routing

| Dagster Sensor / Profiler | Trigger Condition | Frappe Queue & Priority | First Action |
| :--- | :--- | :--- | :--- |
| `elt_failure_alert_sensor` | Any asset failure in `eduoss_daily_elt_job` | `ir-core-analytics` (`P1_Critical`) | Inspect Dagster run logs (`/dagster/`) & Postgres/MinIO health |
| `frappe_quarantine_triage_sensor` (`UNMAPPED_PROGRAM_CODE`) | `COUNT(*) > 0` in `main_quarantine.quarantine_unmapped_programs` | `ir-steward-registrar` (`P3_Standard`) | Add missing `(program_code, plan_code, subplan_code)` to `seed_program_plan_crosswalk.csv` |
| `frappe_quarantine_triage_sensor` (`UNMAPPED_FUND_CODE`) | `COUNT(*) > 0` in `main_quarantine.quarantine_orphan_aid` | `ir-steward-finaid` (`P3_Standard`) | Reconcile disbursed aid vs. withdrawn/unregistered `term_code` in SIS (check R2T4 exposure) |
| `metadata_drift_profiler.py` | Modified Z-Score `|z| > 3.5` across historical periods | Logged to `data/exports/data_drift_profile.json` | Compare latest term row count / numeric mean against trailing median |

## 2. Quarantine Inspection SQL (Lakehouse DuckDB)

=== "Unmapped Programs (`quarantine_unmapped_programs`)"

    ```sql
    SELECT *
    FROM main_quarantine.quarantine_unmapped_programs
    LIMIT 25;
    ```

=== "Orphan Financial Aid (`quarantine_orphan_aid`)"

    ```sql
    SELECT *
    FROM main_quarantine.quarantine_orphan_aid
    LIMIT 25;
    ```

## 3. Browser-Native Resolution Loop

1. Open the auto-created ticket in **Frappe Helpdesk** ([`/helpdesk/`](https://localhost/helpdesk/)). Active quarantine counts or delayed refresh ticket IDs also appear quietly in the Portal (`/`) and EduAI (`/eduai/`) freshness footer (`platform_status.json`).
2. Inspect the quarantined rows in **Tabularis** (`/dba/`) using starter recipe `workspace/sql/04_audit_unmapped_cip_quarantine.sql` (`L3`/`L4` restricted, never exposed in Superset or EduAI).
3. Open **VSCodium** (`/ide/`) to update `seed_program_plan_crosswalk.csv` via PR, or coordinate with Financial Aid / Registrar to correct the source SIS record.
4. Trigger Dagster `eduoss_daily_elt_job` (or run `make dbt-build`) and confirm `assert_100pct_program_plan_crosswalk_coverage` and `assert_no_orphan_aid` pass with `0` quarantined rows before resolving the ticket.
