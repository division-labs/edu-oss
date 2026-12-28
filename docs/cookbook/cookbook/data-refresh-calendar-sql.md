---
brief: Copy-paste DuckDB SQL recipes querying sem_data_refresh_calendar for expected
  ready times, SLA latency, and planned downtime windows.
owner: Analytics Engineering & IR Ops
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
---

# SQL Cookbook: Data Refresh, Freshness & Planned Downtime Calendar

`main_semantic.sem_data_refresh_calendar` (and `main_gold.dim_data_refresh_calendar` / `main_gold.fct_data_refresh_schedule`) models the refresh cycle, local schedule times, expected ready times, SLA latency bounds, and planned shutdown/quiesce windows across every upstream connector and Medallion asset—distinct from institutional events yet cleanly joinable with `sem_institutional_calendar` and `fct_survey_calendar_conflicts`.

## Copy-Paste DuckDB Recipes

=== "Today's Scheduled Refreshes & Expected Ready Times"

    ```sql
    SELECT
        data_element_id,
        window_kind,
        source_system,
        refresh_cadence,
        scheduled_time_local,
        expected_ready_time_local,
        timezone_name,
        sla_max_latency_hours,
        refresh_window_status
    FROM main_semantic.sem_data_refresh_calendar
    WHERE calendar_date = CURRENT_DATE
      AND (is_scheduled_refresh_day OR is_planned_shutdown_day)
    ORDER BY scheduled_time_local, data_element_id;
    ```

=== "Join Refresh Calendar with Institutional & Survey Calendars"

    ```sql
    SELECT
        r.calendar_date,
        r.term_code,
        i.fiscal_quarter_label,
        r.data_element_id,
        r.refresh_window_status,
        i.active_planning_events_summary,
        r.survey_conflict_count
    FROM main_semantic.sem_data_refresh_calendar AS r
    JOIN main_semantic.sem_institutional_calendar AS i
      ON r.calendar_date = i.calendar_date
    WHERE r.calendar_date = CURRENT_DATE
      AND r.is_scheduled_refresh_day
    ORDER BY r.scheduled_time_local;
    ```

=== "Planned Maintenance & Break Upgrade Windows (Admin)"

    ```sql
    SELECT
        calendar_date,
        data_element_id,
        scheduled_time_local,
        expected_downtime_minutes,
        is_campus_break_or_closure,
        has_statutory_filing_window,
        statutory_filing_windows
    FROM main_semantic.sem_data_refresh_calendar
    WHERE window_kind = 'PLANNED_SHUTDOWN'
      AND is_planned_shutdown_day
      AND calendar_date >= CURRENT_DATE
    ORDER BY calendar_date, scheduled_time_local
    LIMIT 30;
    ```
