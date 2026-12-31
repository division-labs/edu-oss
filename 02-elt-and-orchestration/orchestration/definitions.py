#!/usr/bin/env python3
"""Thin Dagster composition root assembling EduOSS ELT assets, retention sweeps, schedules, and sensors."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dagster import Definitions, in_process_executor
from dagster_dbt import DbtCliResource

_ELT_ROOT = Path(__file__).resolve().parent.parent
if str(_ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(_ELT_ROOT))

from orchestration.assets_elt import (
    _EduOssDbtTranslator,
    bi_duckdb_snapshot,
    gold_marts_to_minio_parquet,
    ml_gateway_dfw_scoring,
    openmetadata_governance_sync,
    phase6_statutory_and_sem_exports,
    program_review_packets,
    quarterly_compliance_audit_report,
    sis_and_external_bronze,
    university_analytics_dbt_assets,
)
from orchestration.assets_public_enrichment import (
    load_verified_public_benchmarks_to_duckdb,
    public_enrichment_bronze,
)
from orchestration.assets_retention import (
    annual_retention_disposition_review,
    daily_kanban_archive_sweep,
    frappe_sql_archive_sweep,
)
from orchestration.context import (
    DBT_EXECUTABLE as _DBT_EXECUTABLE,
    DBT_PROJECT_DIR,
    EDUOSS_TIMEZONE,
    ELT_ROOT,
    REPO_ROOT,
    _duckdb_path,
    _existing_gold_tables,
    _open_frappe_client,
    dbt_project,
)
from orchestration.schedules import (
    annual_retention_disposition_review_job,
    annual_retention_disposition_review_schedule,
    daily_elt_schedule,
    daily_kanban_archive_sweep_job,
    daily_kanban_archive_sweep_schedule,
    frappe_sql_archive_sweep_job,
    frappe_sql_archive_sweep_schedule,
    full_elt_job,
    intraday_bi_refresh_job,
    intraday_census_tier1_delta_schedule,
    monthly_nsc_cohort_schedule,
    quarterly_compliance_job,
    quarterly_compliance_schedule,
)
from orchestration.sensors import (
    academic_calendar_milestone_sensor,
    elt_failure_alert_sensor,
    evaluate_calendar_milestones,
    evaluate_intake_governance,
    evaluate_intraday_census_delta,
    evaluate_ml_retention_drift,
    evaluate_quarantine_triage,
    evaluate_recurring_filing_epics,
    evaluate_statutory_deadline_alerts,
    frappe_intake_governance_sensor,
    frappe_quarantine_triage_sensor,
    intraday_census_calendar_sensor,
    ml_retention_drift_sensor,
)

__all__ = [
    "DBT_PROJECT_DIR",
    "EDUOSS_TIMEZONE",
    "ELT_ROOT",
    "REPO_ROOT",
    "_EduOssDbtTranslator",
    "_duckdb_path",
    "_existing_gold_tables",
    "_open_frappe_client",
    "academic_calendar_milestone_sensor",
    "annual_retention_disposition_review",
    "annual_retention_disposition_review_job",
    "annual_retention_disposition_review_schedule",
    "bi_duckdb_snapshot",
    "daily_elt_schedule",
    "daily_kanban_archive_sweep",
    "daily_kanban_archive_sweep_job",
    "daily_kanban_archive_sweep_schedule",
    "dbt_project",
    "defs",
    "elt_failure_alert_sensor",
    "evaluate_calendar_milestones",
    "evaluate_intake_governance",
    "evaluate_intraday_census_delta",
    "evaluate_ml_retention_drift",
    "evaluate_quarantine_triage",
    "evaluate_recurring_filing_epics",
    "evaluate_statutory_deadline_alerts",
    "frappe_intake_governance_sensor",
    "frappe_quarantine_triage_sensor",
    "frappe_sql_archive_sweep",
    "frappe_sql_archive_sweep_job",
    "frappe_sql_archive_sweep_schedule",
    "full_elt_job",
    "gold_marts_to_minio_parquet",
    "in_process_executor",
    "intraday_bi_refresh_job",
    "intraday_census_calendar_sensor",
    "intraday_census_tier1_delta_schedule",
    "load_verified_public_benchmarks_to_duckdb",
    "ml_gateway_dfw_scoring",
    "ml_retention_drift_sensor",
    "monthly_nsc_cohort_schedule",
    "openmetadata_governance_sync",
    "phase6_statutory_and_sem_exports",
    "program_review_packets",
    "public_enrichment_bronze",
    "quarterly_compliance_audit_report",
    "quarterly_compliance_job",
    "quarterly_compliance_schedule",
    "sis_and_external_bronze",
    "university_analytics_dbt_assets",
]

defs = Definitions(
    assets=[
        sis_and_external_bronze,
        public_enrichment_bronze,
        university_analytics_dbt_assets,
        ml_gateway_dfw_scoring,
        gold_marts_to_minio_parquet,
        bi_duckdb_snapshot,
        openmetadata_governance_sync,
        phase6_statutory_and_sem_exports,
        program_review_packets,
        quarterly_compliance_audit_report,
        daily_kanban_archive_sweep,
        frappe_sql_archive_sweep,
        annual_retention_disposition_review,
    ],
    jobs=[
        full_elt_job,
        intraday_bi_refresh_job,
        quarterly_compliance_job,
        daily_kanban_archive_sweep_job,
        frappe_sql_archive_sweep_job,
        annual_retention_disposition_review_job,
    ],
    schedules=[
        daily_elt_schedule,
        intraday_census_tier1_delta_schedule,
        monthly_nsc_cohort_schedule,
        quarterly_compliance_schedule,
        daily_kanban_archive_sweep_schedule,
        frappe_sql_archive_sweep_schedule,
        annual_retention_disposition_review_schedule,
    ],
    sensors=[
        academic_calendar_milestone_sensor,
        intraday_census_calendar_sensor,
        elt_failure_alert_sensor,
        frappe_quarantine_triage_sensor,
        frappe_intake_governance_sensor,
        ml_retention_drift_sensor,
    ],
    resources={"dbt": DbtCliResource(project_dir=os.fspath(DBT_PROJECT_DIR), dbt_executable=_DBT_EXECUTABLE)},
)
