---
brief: Overnight Dagster ELT asset schedule, failure/quarantine sensors, and MAD drift
  profiling architecture.
owner: Analytics Engineering & IR Ops
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
---

# Overnight ELT, Dagster Sensors & MAD Drift Profiling

Dagster OSS ([`/dagster/`](https://localhost/dagster/)) orchestrates the entire Bronze → Silver → Gold → BI → Governance → Statutory pipeline in `02-elt-and-orchestration/orchestration/definitions.py`.

## 1. Asset Groups & Daily `03:30 AM` ET Execution Order

```mermaid
flowchart LR
    G1["Step 1: bronze_ingestion<br/>sis_and_external_bronze"] --> G2["Step 2: default (dbt Core)<br/>staging → silver → snapshots → gold → semantic"]
    G2 --> G3["Step 3: gold_distribution<br/>gold_marts_to_minio_parquet"]
    G3 --> G4["Step 4: bi_serving<br/>bi_duckdb_snapshot + Superset Cache Warm"]
    G4 --> G5["Step 5: data_governance<br/>openmetadata_governance_sync"]
    G4 --> G6["Step 6: statutory_reporting<br/>phase6_statutory_and_sem_exports"]
```

## 2. Dynamic Sensors & Zero-Threshold Drift Profiling

| Sensor / Schedule | Timing / Trigger | Automated Action |
| :--- | :--- | :--- |
| `daily_overnight_elt_schedule` | `30 3 * * *` (`America/New_York`) | Runs `eduoss_daily_elt_job` after Banner/PeopleSoft (`01:00–03:00 AM`) and Slate (`02:00 AM`) settle |
| `monthly_nsc_cohort_schedule` | `0 5 1 * *` (`America/New_York`) | Triggers monthly NSC StudentTracker 3.0 `H1`/`D1`/`T1` exchange & return audit |
| `academic_calendar_milestone_sensor` | Polls `dim_academic_calendar` | Fires career-aware `RunRequest` on `'census'` (`days_from_census = 0`), `'midterm'`, and `'eot'` |
| `elt_failure_alert_sensor` | `@run_failure_sensor` | Appends failure JSONL & files `[P1_Critical]` Frappe ticket in `ir-core-analytics` |
| `frappe_quarantine_triage_sensor` | Post-ELT sensor | Checks `main_quarantine.*` + runs `metadata_drift_profiler.py` |

!!! note "Modified Z-Score Drift Formula (`metadata_drift_profiler.py`)"
    Instead of fragile hardcoded row-count bounds, the profiler inspects DuckDB `information_schema` dynamically across historical periods and computes the Modified Z-Score:
    $$M_i = \frac{0.6745 \cdot (x_i - \tilde{x})}{\text{MAD}}$$
    Any metric or row count with $|M_i| > 3.5$ or an `ALL_NULL_COLUMN` is logged to `data/exports/data_drift_profile.json`, archived to MinIO, and routed to Frappe Helpdesk.
