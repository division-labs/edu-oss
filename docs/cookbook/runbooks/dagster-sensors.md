---
brief: Reference for live Dagster sensors in /dagster/automation, cursor deduplication,
  ALERT_MODE, and unified Frappe alert routing.
owner: IR Director & Analytics Engineering
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
---

# Dagster Sensors

> **Role Hub:** [Analytics Engineer Role](../onboarding/new-analytics-engineer.md)

This page explains the sensors visible in **Dagster** (`/dagster/automation`) so operators understand what each one watches, how duplicate alerts are prevented, and how incidents route to Frappe Helpdesk.

## 1. Live Sensors in `/dagster/automation`

| Sensor | Cadence | Trigger Condition | Action |
| :--- | :--- | :--- | :--- |
| `elt_failure_alert_sensor` | On run failure | Any Dagster job fails | Logs to `data/audit/dagster_failure_alerts.jsonl`, sends optional SMTP/webhook, and opens a Frappe ticket via `DAGSTER_JOB_FAILURE` (or `JOB_FAILURE_<JOB_NAME>`) in `intake_schemas.yaml` |
| `frappe_quarantine_triage_sensor` | Hourly (`3600s`) | Row count `> 0` in any table returned by `discover_quarantine_tables()` | Routes each quarantine view through `intake_schemas.yaml` (or `GovernanceManifest` `domain_owner` -> `"admin"`) and opens one Frappe ticket per new finding |
| `academic_calendar_milestone_sensor` | Default tick | Active `dim_institutional_calendar` milestone (census, midterm, EOT, R2T4, statutory filing window) | Triggers `eduoss_daily_elt_job`, statutory deadline alerts, and recurring filing epics |
| `intraday_census_calendar_sensor` | Every 4 hours (`14400s`) | Active census add/drop window | Triggers `intraday_bi_refresh_job` to refresh the read-only BI DuckDB snapshot |
| `frappe_intake_governance_sensor` | Every 5 min (`300s`) | New Frappe Helpdesk intake tickets | Enforces IRB 30-day survey cooldown checks and routes tickets to the owning steward queue |
| `ml_retention_drift_sensor` | Default tick | `data/exports/ml/retention_drift_status.json` exceeds PSI or calibration ECE threshold | Opens one Frappe triage ticket via `ML_RETENTION_DRIFT` in `intake_schemas.yaml` |

## 2. Unified Routing & Delivery

All incident, quarantine, and ML drift alerts pass through one routing contract (`05-service-delivery-and-pm/ticketing/intake_schemas.yaml` -> `route_quarantine_alert()` in `frappe_webhook_router.py`):

1. **Exact rule match:** Matches `alert_code` (or `quarantine_table` mapped to `alert_code`, or per-job `JOB_FAILURE_<JOB_NAME>`).
2. **Shared fallback:** Unmatched `JOB_FAILURE_<JOB_NAME>` falls back to `DAGSTER_JOB_FAILURE`. Unmatched custom `quarantine_*.sql` views resolve their `domain_owner` from `GovernanceManifest` (`schema.yml`).
3. **Safe default:** Any unresolved steward or queue falls back cleanly to `"admin"` (never a hardcoded office role).
4. **Shadow mode (`ALERT_MODE=shadow`):** Records structured JSONL audit entries in `data/audit/dagster_failure_alerts.jsonl` while suppressing external SMTP, webhook, and Frappe ticket creation during dry runs or upgrades. Set `ALERT_MODE=live` for normal operations.

## 3. Quarantine Discovery & Portal Visibility

`discover_quarantine_tables()` in `eduoss/contracts/governance.py` dynamically inspects DuckDB `information_schema.tables` for every table in `main_quarantine` (and any `quarantine_*` table in `main_silver` or `main_gold`). The same dynamic scan powers:

- `frappe_quarantine_triage_sensor` (automated Frappe steward tickets)
- `eduoss/governance/statutory_vault.py` (live quarantine count shown in the Portal and EduAI freshness bar)

## 4. Reading Sensor State in `/dagster/automation`

- **Tick status (`Skipped` vs. `Requested`):** A `Skipped` tick is normal when zero new rows or failures occurred. Click the skip reason to inspect what the sensor evaluated.
- **Cursor deduplication:** `frappe_quarantine_triage_sensor` stores `{alert_code: row_count}` JSON in its Dagster cursor and checks open Frappe ticket subjects so repeated hourly ticks never spam duplicate tickets while a count stays unchanged.
- **Manual evaluation:** Open any sensor in `/dagster/automation` and click **Test Sensor** to evaluate it on demand against the current lakehouse and cursor state.
