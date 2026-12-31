"""Dagster asset jobs and cron schedules for daily ELT, intraday census refresh, compliance, and retention."""

from __future__ import annotations

import os

from dagster import (
    AssetSelection,
    DefaultScheduleStatus,
    ScheduleDefinition,
    define_asset_job,
    in_process_executor,
)

from orchestration.assets_elt import (
    bi_duckdb_snapshot,
    ml_gateway_dfw_scoring,
    quarterly_compliance_audit_report,
    sis_and_external_bronze,
    university_analytics_dbt_assets,
)
from orchestration.assets_retention import (
    annual_retention_disposition_review,
    daily_kanban_archive_sweep,
    frappe_sql_archive_sweep,
)
from orchestration.context import EDUOSS_TIMEZONE

full_elt_job = define_asset_job(
    name="eduoss_daily_elt_job",
    selection=(
        AssetSelection.all()
        - AssetSelection.assets(quarterly_compliance_audit_report)
        - AssetSelection.groups("retention_and_archival")
    ),
    executor_def=in_process_executor,
    tags={"dagster/max_concurrent_runs": "1", "duckdb_writer": "1"},
)

intraday_bi_refresh_job = define_asset_job(
    name="eduoss_intraday_bi_refresh_job",
    selection=AssetSelection.assets(
        sis_and_external_bronze,
        university_analytics_dbt_assets,
        ml_gateway_dfw_scoring,
        bi_duckdb_snapshot,
    ),
    executor_def=in_process_executor,
    tags={"dagster/max_concurrent_runs": "1", "duckdb_writer": "1"},
)

quarterly_compliance_job = define_asset_job(
    name="eduoss_quarterly_compliance_job",
    selection=AssetSelection.assets(quarterly_compliance_audit_report),
)

daily_kanban_archive_sweep_job = define_asset_job(
    name="daily_kanban_archive_sweep_job",
    selection=AssetSelection.assets(daily_kanban_archive_sweep),
    executor_def=in_process_executor,
)
frappe_sql_archive_sweep_job = define_asset_job(
    name="frappe_sql_archive_sweep_job",
    selection=AssetSelection.assets(frappe_sql_archive_sweep),
    executor_def=in_process_executor,
)
annual_retention_disposition_review_job = define_asset_job(
    name="annual_retention_disposition_review_job",
    selection=AssetSelection.assets(annual_retention_disposition_review),
    executor_def=in_process_executor,
)

# Staggered overnight schedule: runs at 03:30 AM local after PowerFAIDS/COD (02:30-03:00 AM),
# SIS OLTP nightly batch (01:00-03:00 AM), and Slate overnight exports (02:00 AM) settle.
daily_elt_schedule = ScheduleDefinition(
    name="daily_overnight_elt_schedule",
    job=full_elt_job,
    cron_schedule="30 3 * * *",
    execution_timezone=EDUOSS_TIMEZONE,
    default_status=DefaultScheduleStatus.RUNNING,
)

# Optional Add-Drop / Census-week intra-day delta schedule (complemented by intraday_census_calendar_sensor;
# automatically defers on campus breaks and during EDUOSS_PEAK_BLACKOUT_WINDOWS).
intraday_census_tier1_delta_schedule = ScheduleDefinition(
    name="intraday_census_tier1_delta_schedule",
    job=intraday_bi_refresh_job,
    cron_schedule="0 8,12,16,20 * * 1-5",
    execution_timezone=EDUOSS_TIMEZONE,
    default_status=DefaultScheduleStatus.STOPPED,
)

# Monthly external cohort pull aligned to NSC StudentTracker 3.0 batch cadence.
monthly_nsc_cohort_schedule = ScheduleDefinition(
    name="monthly_nsc_cohort_schedule",
    job=full_elt_job,
    cron_schedule="0 5 1 * *",
    execution_timezone=EDUOSS_TIMEZONE,
)

quarterly_compliance_schedule = ScheduleDefinition(
    name="quarterly_compliance_schedule",
    job=quarterly_compliance_job,
    cron_schedule="0 6 1 1,4,7,10 *",
    execution_timezone=EDUOSS_TIMEZONE,
)

daily_kanban_archive_sweep_schedule = ScheduleDefinition(
    job=daily_kanban_archive_sweep_job,
    cron_schedule="0 2 * * *",
    execution_timezone=os.getenv("EDUOSS_TIMEZONE", "America/New_York"),
    default_status=DefaultScheduleStatus.RUNNING,
)
frappe_sql_archive_sweep_schedule = ScheduleDefinition(
    job=frappe_sql_archive_sweep_job,
    cron_schedule="30 2 * * 0",
    execution_timezone=os.getenv("EDUOSS_TIMEZONE", "America/New_York"),
    default_status=DefaultScheduleStatus.RUNNING,
)
annual_retention_disposition_review_schedule = ScheduleDefinition(
    job=annual_retention_disposition_review_job,
    cron_schedule="0 4 1 7 *",
    execution_timezone=os.getenv("EDUOSS_TIMEZONE", "America/New_York"),
    default_status=DefaultScheduleStatus.RUNNING,
)
