---
brief: Step-by-step guide to wire incident detection, row quarantine, and custom Dagster
  sensors for a new EduOSS process.
owner: IR Director & Analytics Engineering
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
---

# New Process Sensors

> **Role Hub:** [Analytics Engineer Role](../onboarding/new-analytics-engineer.md)

Use this guide when creating a new analytical or operational process inside EduOSS and wiring automated incident detection, row quarantine, and drift monitoring for it.

## 1. Standard Processes (Zero Python Required)

Most new processes need **zero custom Dagster Python code**. EduOSS's platform sensors automatically detect job crashes, new quarantine views, and Gold table drift once you follow four steps in VSCodium (`/ide/`) and Git.

### Step 1: Add a dbt Quarantine View & Governance Metadata

Create a model under `02-elt-and-orchestration/university_analytics/models/quarantine/` named `quarantine_<process>.sql` returning only rows that fail validation (never dropping them silently):

```sql
-- models/quarantine/quarantine_unmapped_transfer_credits.sql
{{ config(materialized='view', schema='quarantine') }}

SELECT
    source_record_id,
    transfer_institution_code,
    term_code,
    'UNMAPPED_TRANSFER_INSTITUTION' AS quarantine_reason
FROM {{ ref('stg_sis__transfer_credits') }} AS src
LEFT JOIN {{ ref('seed_transfer_institutions') }} AS xw
    ON src.transfer_institution_code = xw.institution_code
WHERE xw.institution_code IS NULL
```

Declare its sensitivity and steward in `models/quarantine/schema.yml` (`L3_Confidential` keeps quarantined rows strictly out of Superset and EduAI):

```yaml
  - name: quarantine_unmapped_transfer_credits
    meta:
      ferpa_tier: T4_FERPA_Record
      sensitivity_level: L3_Confidential
      domain_owner: University_Registrar
    description: "Transfer credit rows with unmapped source institution codes."
```

Add a singular dbt test (`tests/assert_no_unmapped_transfer_credits.sql`) selecting from `{{ ref('quarantine_unmapped_transfer_credits') }}` so `dbt build` surfaces failures in CI as well.

### Step 2: Register Alert Routing in `intake_schemas.yaml`

Add one entry under `quarantine_webhook_routing` in `05-service-delivery-and-pm/ticketing/intake_schemas.yaml` (or your `EDUOSS_BLUEPRINT_DIR` overlay):

```yaml
  - alert_code: "UNMAPPED_TRANSFER_INSTITUTION"
    quarantine_table: "quarantine_unmapped_transfer_credits"
    default_sla: "P3_Standard"
    target_domain: "Student_Enrollment_Records"
    steward_role: "University_Registrar"
    auto_attach_runbook: "SOP-01-IPEDS-Fall-Enrollment.md"
```

- **Job crash routing (optional):** `elt_failure_alert_sensor` already watches every Dagster job via `DAGSTER_JOB_FAILURE`. To route a specific custom job to a different steward or SLA, add an entry with `alert_code: "JOB_FAILURE_<YOUR_JOB_NAME>"` in the same `quarantine_webhook_routing` list.
- **Unlisted fallback:** If you skip the YAML rule, `frappe_quarantine_triage_sensor` still discovers `quarantine_<process>` automatically and routes it via the model's `domain_owner` in `schema.yml` (falling back to `"admin"` if unmapped).

### Step 3: Statistical Drift (Automatic, Alerting Optional)

Any new `main_gold` or `main_semantic` table with a standard period column (`term_code`, `cohort_term_code`, `reporting_term_code`, or `academic_year`) is profiled automatically by `02-elt-and-orchestration/orchestration/metadata_drift_profiler.py` for 100%-NULL columns, zero-spikes, and Modified Z-Score (`|z| > 3.5`) shifts. Findings write to `data/exports/data_drift_profile.json` rather than auto-ticketing, avoiding alert fatigue on newly launched processes while keeping optional Frappe routing available for future adoption.

### Step 4: Verify in Shadow Mode, Then Go Live

1. Run `dbt build --select +quarantine_<process>` and confirm the view appears in `main_quarantine`.
2. Start with `ALERT_MODE=shadow` in `.env` during initial validation so dry runs write only to `data/audit/dagster_failure_alerts.jsonl`.
3. Open **Dagster** (`/dagster/automation`), select `frappe_quarantine_triage_sensor`, and click **Test Sensor** to confirm the table is discovered and mapped to the expected steward queue.
4. Set `ALERT_MODE=live`, verify one test ticket opens cleanly in Frappe Helpdesk (`/helpdesk/`) without duplicating on the next tick, and confirm the Portal (`/`) freshness footer reflects the live quarantine count.

## 2. Custom `@sensor` Template (External Triggers Only)

Only write a custom Python sensor when a process reacts to an event outside dbt and DuckDB (such as an external SFTP/MinIO file arrival or a third-party API watermark).

1. Add a pure evaluation helper and a thin `@sensor` wrapper in `02-elt-and-orchestration/orchestration/sensors.py` using cursor deduplication and `route_quarantine_alert()`:

```python
def evaluate_custom_process_trigger(
    state_path: Path,
    cursor_raw: str | None = None,
) -> tuple[str, bool, str]:
    """Pure, unit-testable trigger evaluator returning (next_cursor, should_run, message)."""
    if not state_path.is_file():
        return cursor_raw or "", False, f"Waiting for {state_path.name}."
    marker = str(state_path.stat().st_mtime_ns)
    if marker == (cursor_raw or ""):
        return marker, False, "No new file modification since last cursor."
    return marker, True, f"Detected updated artifact {state_path.name}."


@sensor(job=full_elt_job, minimum_interval_seconds=900)
def custom_process_arrival_sensor(context: SensorEvaluationContext) -> RunRequest | SkipReason:
    """Trigger ELT idempotently when an external campus drop updates."""
    next_cursor, should_run, msg = evaluate_custom_process_trigger(
        REPO_ROOT / "data" / "incoming" / "campus_drop.parquet",
        cursor_raw=context.cursor,
    )
    if next_cursor != (context.cursor or ""):
        context.update_cursor(next_cursor)
    if not should_run:
        return SkipReason(msg)
    return RunRequest(run_key=f"campus-drop-{next_cursor}")
```

2. Export the sensor from `02-elt-and-orchestration/orchestration/definitions.py` inside `Definitions(sensors=[...])`.
3. Add a unit test calling `evaluate_custom_process_trigger()` directly (verifying initial trigger, idempotent skip on unchanged cursor, and missing-file handling).
4. Open `/dagster/automation` after reload, test the sensor tick, and toggle it on.
