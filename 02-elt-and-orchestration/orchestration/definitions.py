#!/usr/bin/env python3
"""Dagster OSS Software-Defined Assets & calendar-driven sensors for edu-oss Phase 2."""

import json
import os
import runpy
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import requests
from dagster import (
    AssetExecutionContext,
    AssetKey,
    AssetSelection,
    DefaultScheduleStatus,
    DefaultSensorStatus,
    Definitions,
    RunFailureSensorContext,
    RunRequest,
    ScheduleDefinition,
    SensorEvaluationContext,
    SkipReason,
    asset,
    define_asset_job,
    in_process_executor,
    run_failure_sensor,
    sensor,
)
from dagster_dbt import DagsterDbtTranslator, DagsterDbtTranslatorSettings, DbtCliResource, DbtProject, dbt_assets
from dotenv import load_dotenv

load_dotenv()

ELT_ROOT = Path(__file__).resolve().parent.parent
if str(ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(ELT_ROOT))

REPO_ROOT = ELT_ROOT.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
_TICKETING_DIR = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
if _TICKETING_DIR not in sys.path:
    sys.path.insert(0, _TICKETING_DIR)
from frappe_client import (
    SharedFrappeClient,
    render_ticket_brief_html,
    render_ticket_brief_text,
    resolve_steward_title,
)
from service_urls import resolve_service_url
from runtime_secrets import get_secret

DBT_PROJECT_DIR = ELT_ROOT / "university_analytics"
dbt_project = DbtProject(project_dir=DBT_PROJECT_DIR)


def _open_frappe_client(base_url: str, *, timeout: int = 10) -> SharedFrappeClient:
    """Create an authenticated `SharedFrappeClient` bound to `base_url`."""
    return SharedFrappeClient(base_url, timeout=timeout)


def _duckdb_path() -> Path:
    raw = Path(os.getenv("DUCKDB_PATH", "data/university_lakehouse.duckdb"))
    return raw if raw.is_absolute() else (REPO_ROOT / raw).resolve()


@asset(group_name="bronze_ingestion")
def sis_and_external_bronze(context: AssetExecutionContext) -> str:
    """Route Bronze ingestion across synthetic reference extractors and campus ERP connectors."""
    from ingestion.connectors.router import load_connector_config, route_bronze_ingestion

    cfg = load_connector_config()
    result = route_bronze_ingestion(cfg, logger=context.log)
    context.log.info(
        f"Loaded Bronze schema '{result.raw_schema}' "
        f"(mode={result.source_mode}, erp={result.source_erp}, "
        f"target={result.ingestion_target}, tier={result.ingestion_tier})."
    )
    return result.as_asset_value()


class _EduOssDbtTranslator(DagsterDbtTranslator):
    """Map every dbt Bronze source across all ERPs onto `sis_and_external_bronze` so dbt never races dlt."""

    def get_asset_key(self, dbt_resource_props: dict[str, object]) -> AssetKey:
        if dbt_resource_props.get("resource_type") == "source":
            return AssetKey("sis_and_external_bronze")
        return super().get_asset_key(dbt_resource_props)


@dbt_assets(
    manifest=dbt_project.manifest_path,
    dagster_dbt_translator=_EduOssDbtTranslator(
        settings=DagsterDbtTranslatorSettings(enable_duplicate_source_asset_keys=True)
    ),
)
def university_analytics_dbt_assets(
    context: AssetExecutionContext, dbt: DbtCliResource
) -> Iterator[object]:
    """Stream dbt Core asset materializations after validating the Bronze schema contract gate."""
    from ingestion.bronze_contract_gate import validate_bronze_schema_contract
    from ingestion.connectors.router import build_dbt_cli_args, load_connector_config

    cfg = load_connector_config()
    report = validate_bronze_schema_contract(cfg)
    context.log.info(
        f"Bronze schema contract gate passed ({report.checked_tables} tables, "
        f"{report.checked_columns} columns)."
    )
    cli_args = build_dbt_cli_args(cfg)
    yield from dbt.cli(cli_args, context=context).stream()


def _existing_gold_tables(duckdb_path: Path) -> set[str]:
    """Return lowercase materialized table/view names present in ``main_gold``."""
    if not duckdb_path.exists():
        return set()
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        rows = con.execute(
            "SELECT LOWER(table_name) FROM information_schema.tables WHERE LOWER(table_schema) = 'main_gold';"
        ).fetchall()
        return {str(r[0]) for r in rows}
    finally:
        con.close()


@asset(
    group_name="gold_distribution",
    deps=[university_analytics_dbt_assets],
)
def gold_marts_to_minio_parquet(context: AssetExecutionContext) -> str:
    """Export materialized Gold marts from DuckDB to MinIO lakehouse-gold as Zstd Parquet."""
    import io
    import sys

    import pyarrow.parquet as pq

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    from runtime_secrets import get_minio_client

    duckdb_path = _duckdb_path()
    available_gold = _existing_gold_tables(duckdb_path)
    client = get_minio_client("gold-writer")
    bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)

    exported = 0
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        for mart in sorted(available_gold):
            table = con.sql(f'SELECT * FROM main_gold."{mart}"').to_arrow_table()
            buf = io.BytesIO()
            pq.write_table(table, buf, compression="zstd")
            data = buf.getvalue()
            buf.seek(0)
            client.put_object(
                bucket,
                f"marts/{mart}.parquet",
                buf,
                length=len(data),
                content_type="application/octet-stream",
            )
            exported += 1
            context.log.info(f"Exported main_gold.{mart} ({table.num_rows} rows) -> s3://{bucket}/marts/{mart}.parquet")
    finally:
        con.close()
    context.log.info(f"Exported {exported} materialized Gold marts to s3://{bucket}/marts/.")
    return "gold_exported"


@asset(
    group_name="ml_scoring",
    deps=[university_analytics_dbt_assets],
)
def ml_gateway_dfw_scoring(context: AssetExecutionContext) -> str:
    """Train/score L2-isolated XGBoost DFW bottleneck risk model with SHAP, calibration, and MLflow/MinIO logging."""
    duckdb_path = _duckdb_path()
    if "mart_course_bottlenecks" not in _existing_gold_tables(duckdb_path):
        context.log.info("Skipping ML gateway DFW scoring (main_gold.mart_course_bottlenecks not materialized in active tier).")
        return "ml_skipped:missing_tier2_mart"

    script = REPO_ROOT / "04-bi-and-analytics" / "ml" / "gateway_dfw_xgboost.py"
    mod = runpy.run_path(str(script))
    metrics = mod["run_gateway_dfw_pipeline"](
        duckdb_path=duckdb_path,
        write_to_duckdb=True,
        upload_to_minio=True,
    )
    context.log.info(
        f"XGBoost DFW scoring run={metrics.run_id} rows={metrics.row_count} "
        f"roc_auc={metrics.roc_auc} brier={metrics.brier_score} "
        f"dp_diff={metrics.demographic_parity_diff} mlflow={metrics.mlflow_logged} minio={metrics.minio_logged}"
    )
    return f"ml_scored:{metrics.run_id}"


@asset(
    group_name="bi_serving",
    deps=[university_analytics_dbt_assets, ml_gateway_dfw_scoring],
)
def bi_duckdb_snapshot(context: AssetExecutionContext) -> str:
    """Refresh read-only v1.4.0 DuckDB BI snapshot and warm Superset Redis cache."""
    bi_root = str(REPO_ROOT / "04-bi-and-analytics")
    if bi_root not in sys.path:
        sys.path.insert(0, bi_root)
    from superset.client import SupersetClient
    from superset.duckdb_snapshots import build_analyst_duckdb_snapshot, build_bi_duckdb_snapshot

    build_bi_duckdb_snapshot()
    context.log.info("Refreshed data/bi/university_lakehouse_bi.duckdb for Superset.")
    analyst_exported = build_analyst_duckdb_snapshot()
    context.log.info(
        f"Refreshed data/analyst/university_lakehouse_analyst.duckdb ({len(analyst_exported)} unit-record tables)."
    )

    stamp_path = REPO_ROOT / "data" / "bi" / ".snapshot_refreshed_at"
    stamp_path.write_text(datetime.now(UTC).isoformat() + "\n", encoding="utf-8")

    try:
        from scripts.statutory_vault import build_platform_status_from_lakehouse, write_platform_status

        status_summary = build_platform_status_from_lakehouse(_duckdb_path())
        status_file = write_platform_status(status_summary)
        context.log.info(f"Updated quiet platform status -> {status_file.name} ({status_summary.format_quiet_line()})")
    except (OSError, ValueError, RuntimeError) as exc:
        context.log.warning(f"Quiet platform status update skipped ({exc}).")

    sync_hook = os.getenv("EDUOSS_TABULARIS_SYNC_SCRIPT", "").strip()
    if sync_hook and Path(sync_hook).is_file():
        import subprocess

        try:
            subprocess.run([sync_hook], check=True, timeout=30)
            context.log.info(f"Synced Tabularis DuckDB mirrors via {sync_hook}.")
        except (OSError, subprocess.SubprocessError) as exc:
            context.log.warning(f"Tabularis mirror sync hook skipped ({exc}).")

    superset_url = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
    try:
        health = requests.get(f"{superset_url}/health", timeout=3)
        if health.ok:
            client = SupersetClient(
                superset_url,
                os.getenv("SUPERSET_USER", "admin"),
                get_secret("SUPERSET_PASSWORD", "admin"),
            )
            charts = client.session.get(f"{superset_url}/api/v1/chart/?q=(page_size:50)", timeout=10).json().get("result", [])
            warmed = 0
            for ch in charts:
                r = client.session.get(f"{superset_url}/api/v1/chart/{ch['id']}/data/", timeout=15)
                if r.ok:
                    warmed += 1
            context.log.info(f"Warmed Superset Redis cache for {warmed} charts.")
    except requests.RequestException as exc:
        context.log.warning(f"Superset cache warming skipped ({exc}).")
    return "bi_snapshot_refreshed"


@asset(
    group_name="data_governance",
    deps=[university_analytics_dbt_assets, ml_gateway_dfw_scoring, bi_duckdb_snapshot],
)
def openmetadata_governance_sync(context: AssetExecutionContext) -> str:
    """Sync dbt manifest, lineage, Superset dashboards, and dbt test results to OpenMetadata."""
    om_url = os.getenv("OPENMETADATA_API_URL", "http://localhost:8585/api/v1").rstrip("/")
    try:
        health = requests.get(f"{om_url}/system/version", timeout=5)
        health.raise_for_status()
    except requests.RequestException as exc:
        if os.getenv("OM_STRICT_SYNC", "false").lower() == "true":
            raise RuntimeError(f"OpenMetadata unreachable at {om_url}: {exc}") from exc
        context.log.warning(f"OpenMetadata unreachable at {om_url}; skipping sync ({exc}).")
        return "openmetadata_skipped"

    script = REPO_ROOT / "03-data-governance" / "scripts" / "load_openmetadata_governance.py"
    mod = runpy.run_path(str(script))
    mod["main"]()
    context.log.info("Synced lineage, Superset dashboards, dbt test results, and APIs to OpenMetadata.")
    return "openmetadata_synced"


@asset(
    group_name="statutory_reporting",
    deps=[university_analytics_dbt_assets],
)
def phase6_statutory_and_sem_exports(context: AssetExecutionContext) -> str:
    """Generate available State SLDS, SEM forecast, NSC ST3, and Evidence-as-Code, then archive to MinIO."""
    import sys

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    from runtime_secrets import get_minio_client

    available_gold = _existing_gold_tables(_duckdb_path())
    artifacts: list[Path] = []

    if "mart_ipeds_dcs_key_value_upload" in available_gold:
        pkg_mod = runpy.run_path(
            str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "exports" / "export_reporting_packages.py")
        )
        pkg_manifest_path = Path(pkg_mod["export_all_reporting_packages"](duckdb_path=_duckdb_path()))
        pkg_manifest = json.loads(pkg_manifest_path.read_text(encoding="utf-8"))
        for item in pkg_manifest.get("artifacts", []):
            fname = str(item.get("file") or "").strip()
            if fname:
                cand = pkg_manifest_path.parent / fname
                if cand.is_file():
                    artifacts.append(cand)
        artifacts.append(pkg_manifest_path)
    else:
        context.log.info("Skipping IPEDS DCS / national survey package export (mart_ipeds_dcs_key_value_upload absent).")

    if "mart_census_control_totals" in available_gold:
        slds_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "state_slds" / "state_slds_export.py"))
        artifacts.append(slds_mod["export_slds_pipe_delimited"]())
    else:
        context.log.info("Skipping State SLDS export (mart_census_control_totals absent).")

    if "mart_ipeds_retention" in available_gold and "mart_ipeds_gr_om_outcomes" in available_gold:
        sem_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "sem_forecast" / "sem_cohort_forecast.py"))
        nsc_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "nsc" / "nsc_studenttracker_exchange.py"))
        acc_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "dbt_marts" / "render_accreditation_matrix.py"))
        artifacts.append(sem_mod["main"]())
        artifacts.append(nsc_mod["generate_nsc_request_file"]())
        artifacts.append(nsc_mod["validate_nsc_return_file"]())
        acc_mod["main"]()
    else:
        context.log.info("Skipping Tier 2/3 SEM, NSC & Accreditation exports (prerequisite marts not materialized).")

    client = get_minio_client("gold-writer")
    bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
    for fpath in artifacts:
        client.fput_object(bucket, f"compliance/{fpath.name}", str(fpath))
        context.log.info(f"Archived {fpath.name} -> s3://{bucket}/compliance/{fpath.name}")

    from orchestration.metadata_drift_profiler import main as run_metadata_drift_profiler

    drift_path = run_metadata_drift_profiler()
    client.fput_object(bucket, f"compliance/{drift_path.name}", str(drift_path))
    context.log.info(f"Archived {drift_path.name} -> s3://{bucket}/compliance/{drift_path.name}")

    if artifacts:
        from scripts.statutory_vault import (
            build_platform_status_from_lakehouse,
            publish_statutory_filing_vault,
            write_platform_status,
        )

        status_summary = build_platform_status_from_lakehouse(_duckdb_path())
        term_code = os.getenv("EDUOSS_STATUTORY_TERM_CODE", "").strip() or status_summary.active_term_code or "current"
        cycle = os.getenv("EDUOSS_STATUTORY_CYCLE", "ipeds-statutory").strip() or "ipeds-statutory"
        vault_result = publish_statutory_filing_vault(
            cycle=cycle,
            term_code=term_code,
            artifact_paths=artifacts,
            snapshot_version=status_summary.snapshot_version,
            bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings"),
            minio_client=client,
            minio_public_url=os.getenv("MINIO_CONSOLE_URL", "/storage"),
        )
        write_platform_status(status_summary)
        context.log.info(
            f"Published statutory filing vault -> {vault_result['s3_prefix']} "
            f"({vault_result['artifact_count']} artifacts, reconciliation={vault_result['reconciliation_status']})."
        )
    return f"phase6_archived:{len(artifacts)}"


@asset(
    group_name="data_governance",
)
def quarterly_compliance_audit_report(context: AssetExecutionContext) -> str:
    """Generate quarterly FERPA, pg_roles/pgaudit, Sandbox, and EduAI compliance artifacts."""
    from scripts.compliance_audit_report import generate_compliance_report
    from scripts.runtime_secrets import get_minio_client

    json_path, md_path, report = generate_compliance_report()
    context.log.info(f"Generated compliance audit artifacts: {md_path.name}, {json_path.name}")
    try:
        from minio.error import S3Error

        client = get_minio_client("gold-writer")
        bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
        if client.bucket_exists(bucket):
            for fpath in (json_path, md_path):
                client.fput_object(bucket, f"compliance/audits/{fpath.name}", str(fpath))
    except (S3Error, OSError, ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        context.log.warning(f"MinIO archival of compliance audit skipped ({exc}).")
    eduai_summary = report.get("eduai_audit_summary")
    total_entries = eduai_summary.get("total_entries", 0) if isinstance(eduai_summary, dict) else 0
    return f"audit_generated:{total_entries}"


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

EDUOSS_TIMEZONE = os.getenv("EDUOSS_TIMEZONE", "America/New_York").strip() or "America/New_York"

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


@run_failure_sensor(
    default_status=DefaultSensorStatus.RUNNING,
)
def elt_failure_alert_sensor(context: RunFailureSensorContext) -> None:
    r"""Emit structured JSONL incident alert and optional webhook when any scheduled job fails."""
    alert = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "job_name": context.dagster_run.job_name,
        "run_id": context.dagster_run.run_id,
        "error": context.failure_event.message,
    }
    line = json.dumps(alert) + "\n"
    for alert_dir in (REPO_ROOT / "data" / "audit", REPO_ROOT / "logs"):
        alert_dir.mkdir(parents=True, exist_ok=True)
        alert_file = alert_dir / "dagster_failure_alerts.jsonl"
        with alert_file.open("a", encoding="utf-8") as fh:
            fh.write(line)
    context.log.error(f"ELT FAILURE ALERT recorded to data/audit/dagster_failure_alerts.jsonl: {alert}")

    alert_mode = os.getenv("ALERT_MODE", "live").strip().lower()
    if alert_mode == "shadow":
        context.log.info("ALERT_MODE=shadow active; skipping external webhook/SMTP/Frappe delivery.")
        return

    run_id_str = str(alert["run_id"])
    job_name_str = str(alert["job_name"])
    err_str = str(alert["error"]).strip()[:1500]
    brief_kwargs: dict[str, Any] = {
        "summary": f"Scheduled job {job_name_str} failed on run {run_id_str[:8]} at {alert['timestamp_utc']}.",
        "deliverable": (
            "Identify and resolve the failing step, then re-run the job so BI snapshots and "
            "Portal health status return to current."
        ),
        "details": (
            ("Pipeline job", job_name_str),
            ("Run ID", run_id_str[:8]),
            ("Timestamp (UTC)", str(alert["timestamp_utc"])),
        ),
        "code_label": "Failure excerpt",
        "code_excerpt": err_str,
        "links": (
            ("Dagster Run Log", resolve_service_url("dagster", f"/dagster/runs/{run_id_str}", context="ticket")),
            (
                "Cookbook Incident & Quarantine Triage",
                resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
            ),
        ),
    }

    smtp_host = os.getenv("SMTP_HOST", os.getenv("EMAIL_SMTP_HOST", "")).strip()
    mail_to = os.getenv("ALERT_EMAIL_TO", os.getenv("EMAIL_INTAKE_ADDRESS", "")).strip()
    if smtp_host and mail_to:
        import smtplib
        from email.message import EmailMessage

        smtp_port = int(os.getenv("SMTP_PORT", os.getenv("EMAIL_SMTP_PORT", "1025")) or "1025")
        use_tls = os.getenv("SMTP_USE_STARTTLS", os.getenv("EMAIL_SMTP_STARTTLS", "false")).strip().lower() in {"1", "true", "yes"}
        smtp_user = os.getenv("SMTP_USER", "").strip()
        smtp_pw = get_secret("EMAIL_SMTP_PASSWORD", "")
        email_brief_kwargs = {
            **brief_kwargs,
            "links": (
                ("Dagster Run Log", resolve_service_url("dagster", f"/dagster/runs/{run_id_str}", context="email")),
                (
                    "Cookbook Incident & Quarantine Triage",
                    resolve_service_url(
                        "cookbook",
                        "/cookbook/runbooks/incident-quarantine-and-drift-triage/",
                        context="email",
                    ),
                ),
            ),
        }
        msg = EmailMessage()
        msg["Subject"] = f"[edu-oss] Pipeline attention needed: {job_name_str} ({run_id_str[:8]})"
        msg["From"] = os.getenv("MAIL_FROM", mail_to)
        msg["To"] = mail_to
        msg.set_content(render_ticket_brief_text(**email_brief_kwargs))
        msg.add_alternative(render_ticket_brief_html(**email_brief_kwargs), subtype="html")
        try:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as client:
                if use_tls:
                    client.starttls()
                if smtp_user and smtp_pw:
                    client.login(smtp_user, smtp_pw)
                client.send_message(msg)
        except (OSError, smtplib.SMTPException) as exc:
            context.log.warning(f"SMTP failure alert skipped ({exc}).")

    webhook_url = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        try:
            requests.post(
                webhook_url,
                json={
                    "text": f"[edu-oss] Pipeline {job_name_str} (run {run_id_str[:8]}) needs review: {err_str[:400]}"
                },
                timeout=10,
            ).raise_for_status()
        except requests.RequestException as exc:
            context.log.warning(f"Failed to deliver alert webhook to {webhook_url}: {exc}")

    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        client.create_ticket(
            subject=f"[P1_Critical] Dagster Failure: {job_name_str} ({run_id_str[:8]})",
            description=render_ticket_brief_html(**brief_kwargs),
            priority="Urgent",
            agent_group="ir-core-analytics",
            ticket_type="Dashboard Access or Bug",
            raised_by="dagster-alerts@eduoss.local",
        )
    except (requests.RequestException, ValueError) as exc:
        context.log.warning(f"Frappe failure ticket skipped ({exc}).")


def evaluate_calendar_milestones(
    duckdb_path: Path,
    target_date: str | None = None,
) -> list[RunRequest] | SkipReason:
    """Inspect `dim_institutional_calendar` (or `dim_academic_calendar`) for census/midterm/EOT/R2T4 milestones and breaks."""
    if not duckdb_path.exists():
        return SkipReason("Lakehouse DuckDB not initialized yet.")
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        has_inst = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_institutional_calendar'"
        ).fetchone()
        use_inst = bool(has_inst and has_inst[0] > 0)
        tbl_name = "main_gold.dim_institutional_calendar" if use_inst else "main_gold.dim_academic_calendar"
        cols = (
            "career_code, term_code, is_census_day, is_midterm_day, is_eot_day, "
            "is_r2t4_60pct_day, is_campus_break_or_closure, CAST(calendar_date AS VARCHAR) AS milestone_date"
            if use_inst
            else "career_code, term_code, is_census_day, is_midterm_day, is_eot_day, "
            "FALSE AS is_r2t4_60pct_day, FALSE AS is_campus_break_or_closure, CAST(calendar_date AS VARCHAR) AS milestone_date"
        )
        cond = (
            "(is_census_day IS TRUE OR is_midterm_day IS TRUE OR is_eot_day IS TRUE OR is_r2t4_60pct_day IS TRUE)"
            if use_inst
            else "(is_census_day IS TRUE OR is_midterm_day IS TRUE OR is_eot_day IS TRUE)"
        )
        if target_date is not None:
            hits = con.execute(
                f"""
                SELECT {cols}
                FROM {tbl_name}
                WHERE calendar_date = CAST(? AS DATE)
                  AND {cond}
                ORDER BY term_code, career_code;
                """,
                [target_date],
            ).fetchall()
        else:
            hits = con.execute(
                f"""
                SELECT {cols}
                FROM {tbl_name}
                WHERE calendar_date = CURRENT_DATE
                  AND {cond}
                ORDER BY term_code, career_code;
                """
            ).fetchall()
    finally:
        con.close()

    if not hits:
        return SkipReason("No career census, midterm, EOT, or R2T4 60% milestone scheduled for today.")

    grouped: dict[tuple[str, str, str], tuple[list[str], bool]] = {}
    for career_code, term_code, is_census, is_midterm, is_eot, is_r2t4, is_brk, m_date in hits:
        for flag, m_type in (
            (is_census, "census"),
            (is_midterm, "midterm"),
            (is_eot, "eot"),
            (is_r2t4, "r2t4_60pct"),
        ):
            if flag:
                bucket, _brk_flag = grouped.setdefault((m_type, str(term_code), str(m_date)), ([], False))
                bucket.append(str(career_code))
                if is_brk:
                    grouped[(m_type, str(term_code), str(m_date))] = (bucket, True)

    requests_out: list[RunRequest] = []
    for (m_type, term_code, m_date), (careers, is_brk) in sorted(grouped.items()):
        careers_csv = ",".join(sorted(set(careers)))
        requests_out.append(
            RunRequest(
                run_key=f"milestone:{m_type}:{term_code}:{m_date}",
                tags={
                    "eduoss/milestone": m_type,
                    "eduoss/snapshot_type": "eot" if m_type == "r2t4_60pct" else m_type,
                    "eduoss/term_code": term_code,
                    "eduoss/careers": careers_csv,
                    "eduoss/milestone_date": m_date,
                    "eduoss/campus_break": "true" if is_brk else "false",
                },
            )
        )
    return requests_out


def evaluate_statutory_deadline_alerts(
    duckdb_path: Path,
    target_date: str | None = None,
    within_days: int = 7,
) -> list[dict[str, object]]:
    """Return statutory filing windows closing within `within_days` of `target_date` (or CURRENT_DATE)."""
    if not duckdb_path.exists():
        return []
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        has_ev = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'fct_institutional_planning_events'"
        ).fetchone()
        if not has_ev or has_ev[0] == 0:
            return []
        ref_expr = "CAST(? AS DATE)" if target_date is not None else "CURRENT_DATE"
        params = [target_date] if target_date is not None else []
        rows = con.execute(
            f"""
            SELECT event_id, event_name, event_owner, CAST(end_date AS VARCHAR),
                   (end_date - {ref_expr}) AS days_remaining, accreditation_ref
            FROM main_gold.fct_institutional_planning_events
            WHERE event_category = 'STATUTORY_FILING'
              AND end_date >= {ref_expr}
              AND (end_date - {ref_expr}) <= ?
            ORDER BY end_date, event_id;
            """,
            [*params, *params, *params, within_days],
        ).fetchall()
        return [
            {
                "event_id": r[0],
                "event_name": r[1],
                "event_owner": r[2],
                "end_date": r[3],
                "days_remaining": int(r[4]),
                "accreditation_ref": r[5],
            }
            for r in rows
        ]
    finally:
        con.close()


def evaluate_recurring_filing_epics(
    duckdb_path: Path,
    *,
    projects_db_path: Path | None = None,
    target_date: str | None = None,
    within_days: int = 30,
) -> list[dict[str, object]]:
    """Idempotently spawn `T - 30d` Recurring Filing Epics (`statutory_permanent`) from upcoming statutory deadlines (#301)."""
    upcoming = evaluate_statutory_deadline_alerts(duckdb_path, target_date=target_date, within_days=within_days)
    if not upcoming:
        return []
    bi_dir = str(REPO_ROOT / "04-bi-and-analytics")
    ai_dir = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
    for p in (bi_dir, ai_dir):
        if p not in sys.path:
            sys.path.insert(0, p)
    from ai_assistant.projects_store import ProjectsStore

    store = ProjectsStore(projects_db_path)
    spawned: list[dict[str, object]] = []
    for ev in upcoming:
        ev_id = str(ev.get("event_id") or "statutory")
        ev_name = str(ev.get("event_name") or ev_id)
        end_dt = str(ev.get("end_date") or "")[:10]
        if not end_dt:
            continue
        sop_id = "SOP-02" if any(k in ev_name.lower() for k in ("slds", "nsc", "state")) else "SOP-01"
        epic, created = store.ensure_calendar_recurring_epic(
            cycle_code=ev_id,
            term_code=end_dt[:4],
            window_open_date=end_dt,
            sop_id=sop_id,
        )
        if created:
            spawned.append({"epic_id": epic["epic_id"], "event_name": ev_name, "sop_id": sop_id})
    return spawned


@sensor(job=full_elt_job)
def academic_calendar_milestone_sensor() -> list[RunRequest] | SkipReason:
    """Trigger snapshot & reporting builds and idempotent T-30d Recurring Filing Epics from calendar milestones."""
    try:
        evaluate_recurring_filing_epics(_duckdb_path())
    except (OSError, ValueError, ImportError, duckdb.Error):
        pass
    return evaluate_calendar_milestones(_duckdb_path())


def evaluate_intraday_census_delta(
    duckdb_path: Path,
    target_date: str | None = None,
    now: datetime | None = None,
) -> list[RunRequest] | SkipReason:
    """Calendar-gate intra-day BI delta refreshes to Add/Drop or Census +/-3 days outside breaks/blackouts (#151)."""
    from ingestion.connectors.sql_sis import is_in_peak_blackout_window

    in_blackout, active_win = is_in_peak_blackout_window(now=now)
    if in_blackout:
        return SkipReason(f"Deferred intra-day census refresh during ERP blackout window ({active_win}).")
    if not duckdb_path.exists():
        return SkipReason("Lakehouse DuckDB not initialized yet.")

    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        has_inst = con.execute(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_institutional_calendar'"
        ).fetchone()
        if not has_inst or has_inst[0] == 0:
            return SkipReason("dim_institutional_calendar not materialized yet.")
        ref_expr = "CAST(? AS DATE)" if target_date is not None else "CURRENT_DATE"
        params = [target_date] if target_date is not None else []
        row = con.execute(
            f"""
            SELECT CAST(calendar_date AS VARCHAR), term_code, is_add_drop_window,
                   days_from_census, is_campus_break_or_closure, is_weekend
            FROM main_gold.dim_institutional_calendar
            WHERE calendar_date = {ref_expr}
              AND career_code IN ('UG', 'ALL')
            ORDER BY CASE WHEN career_code = 'UG' THEN 0 ELSE 1 END
            LIMIT 1;
            """,
            params,
        ).fetchone()
    finally:
        con.close()

    if not row:
        return SkipReason("No calendar row found for target date.")
    cal_dt, term_code, is_add_drop, days_from_census, is_break, is_wknd = row
    if is_break or is_wknd:
        return SkipReason(f"Deferred intra-day census refresh on weekend/campus break ({cal_dt}).")
    near_census = days_from_census is not None and abs(int(days_from_census)) <= 3
    if not (is_add_drop or near_census):
        return SkipReason(f"Outside Add/Drop or Census +/-3d window ({cal_dt}).")
    bucket_hr = (now or datetime.now(UTC)).strftime("%H")
    return [
        RunRequest(
            run_key=f"intraday-census:{cal_dt}:{bucket_hr}",
            tags={
                "eduoss/trigger": "intraday_census_calendar",
                "eduoss/term_code": str(term_code or ""),
                "eduoss/calendar_date": str(cal_dt),
            },
        )
    ]


@sensor(job=intraday_bi_refresh_job, minimum_interval_seconds=14400)
def intraday_census_calendar_sensor() -> list[RunRequest] | SkipReason:
    """Automatically schedule intra-day BI refreshes during Add/Drop & Census weeks outside breaks/blackouts."""
    return evaluate_intraday_census_delta(_duckdb_path())


def evaluate_quarantine_triage(
    duckdb_path: Path,
    cursor_raw: str | None = None,
    open_subjects: set[str] | None = None,
) -> tuple[str, list[dict[str, str]], str]:
    """Inspect quarantine views idempotently against cursor state and open Frappe ticket subjects."""
    prev_counts: dict[str, int] = {}
    if cursor_raw:
        try:
            loaded = json.loads(cursor_raw)
            if isinstance(loaded, dict):
                prev_counts = {str(k): int(v) for k, v in loaded.items()}
        except (ValueError, TypeError):
            prev_counts = {}

    if not duckdb_path.exists():
        return json.dumps(prev_counts, sort_keys=True), [], "Lakehouse DuckDB not initialized yet."

    con = duckdb.connect(str(duckdb_path), read_only=True)
    current_counts: dict[str, int] = {}
    try:
        for tbl, code in (
            ("main_quarantine.quarantine_unmapped_programs", "UNMAPPED_PROGRAM_CODE"),
            ("main_quarantine.quarantine_orphan_aid", "UNMAPPED_FUND_CODE"),
        ):
            try:
                row = con.execute(f"SELECT COUNT(*) FROM {tbl};").fetchone()
                cnt = int(row[0]) if row else 0
                if cnt > 0:
                    current_counts[code] = cnt
            except duckdb.Error:
                continue
    finally:
        con.close()

    next_cursor = json.dumps(current_counts, sort_keys=True)
    if not current_counts:
        return next_cursor, [], "Zero quarantined rows in main_quarantine."

    router_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "frappe_webhook_router.py"))
    route_alert = router_mod["route_quarantine_alert"]
    existing = open_subjects or set()
    tickets_to_create: list[dict[str, str]] = []
    for code, cnt in sorted(current_counts.items()):
        if prev_counts.get(code) == cnt:
            continue
        ticket = route_alert(code, f"Detected {cnt} quarantined records in DuckDB main_quarantine.")
        if ticket["subject"] in existing:
            continue
        steward_name = str(ticket.get("steward_title") or resolve_steward_title(str(ticket.get("assigned_steward") or "")))
        friendly_desc = render_ticket_brief_html(
            summary=(
                f"Overnight data quality checks quarantined {cnt} unmapped record(s) under {code} "
                "so official dashboards and statutory marts remain unaffected."
            ),
            deliverable=(
                "Confirm the authoritative crosswalk mapping for the unmapped source code(s) and "
                "re-run the pipeline to clear the quarantine table."
            ),
            details=(
                ("Assigned steward", steward_name),
                ("Quarantined rows", str(cnt)),
                ("Rule", code),
            ),
            links=(
                (
                    "Cookbook Incident & Quarantine Triage",
                    resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
                ),
                ("Dagster Automation", resolve_service_url("dagster", "/dagster/automation", context="ticket")),
                ("OpenMetadata Governance Catalog", resolve_service_url("governance", "/governance/", context="ticket")),
            ),
        )
        tickets_to_create.append(
            {
                "subject": str(ticket["subject"]),
                "description": friendly_desc,
                "priority": "High" if ticket["priority"] == "P2_Urgent" else "Medium",
                "agent_group": str(ticket["queue"]),
                "raised_by": "dagster-alerts@eduoss.local",
            }
        )

    if not tickets_to_create:
        return next_cursor, [], f"Quarantine findings already ticketed/tracked: {sorted(current_counts.items())}"
    return next_cursor, tickets_to_create, f"Opened Frappe Helpdesk tickets for quarantine findings: {sorted(current_counts.items())}"


@sensor(minimum_interval_seconds=3600)
def frappe_quarantine_triage_sensor(context: SensorEvaluationContext) -> SkipReason:
    """Idempotently open Frappe Helpdesk steward tickets if dbt quarantine_* tables contain new rows."""
    duckdb_path = _duckdb_path()
    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    open_subjects: set[str] = set()
    client: Any = None
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        for item in client.list_resource("HD Ticket", fields=["subject", "status"], limit_page_length=500):
            if str(item.get("status", "")) not in {"Resolved", "Closed"} and item.get("subject"):
                open_subjects.add(str(item["subject"]))
    except (requests.RequestException, ValueError):
        client = None

    next_cursor, tickets_to_create, reason = evaluate_quarantine_triage(
        duckdb_path=duckdb_path,
        cursor_raw=context.cursor,
        open_subjects=open_subjects,
    )
    if not tickets_to_create:
        context.update_cursor(next_cursor)
        return SkipReason(reason)
    if client is None:
        return SkipReason(f"Pending quarantine tickets ({len(tickets_to_create)}); Frappe unreachable.")

    try:
        for payload in tickets_to_create:
            client.post_resource("HD Ticket", payload)
    except requests.RequestException as exc:
        return SkipReason(f"Quarantine ticket creation failed ({exc}).")
    context.update_cursor(next_cursor)
    return SkipReason(reason)


def evaluate_intake_governance(
    tickets: list[dict[str, object]],
    *,
    attachments_by_ticket: dict[str, list[str]] | None = None,
    existing_comments_by_ticket: dict[str, list[str]] | None = None,
    duckdb_path: Path | None = None,
) -> list[dict[str, str]]:
    """Evaluate open Frappe HD Tickets for FERPA/GLBA intake risks and 30-day survey cooldown collisions."""
    email_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "configure_email.py"))
    survey_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "survey_calendar_guard.py"))
    assess_ferpa = email_mod["assess_inbound_email_ferpa_risk"]
    check_survey = survey_mod["check_survey_window_conflicts"]

    att_map = attachments_by_ticket or {}
    cmt_map = existing_comments_by_ticket or {}
    db_path = duckdb_path or _duckdb_path()
    comments_to_post: list[dict[str, str]] = []

    for ticket in tickets:
        tname = str(ticket.get("name") or "").strip()
        if not tname:
            continue
        status = str(ticket.get("status") or "").strip()
        if status in {"Resolved", "Closed"}:
            continue
        subj = str(ticket.get("subject") or "")
        desc = str(ticket.get("description") or "")
        prior_blob = "\n".join(cmt_map.get(tname, []))

        # 1. Inbound email / ticket FERPA & bulk-attachment screening
        if "[FERPA / GLBA INTAKE NOTICE]" not in prior_blob:
            risk = assess_ferpa(subj, desc, att_map.get(tname, ()))
            if bool(risk.get("flagged")) and str(risk.get("warning_banner") or ""):
                comments_to_post.append(
                    {
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        "content": str(risk["warning_banner"]),
                    }
                )

        # 2. Structured Campus Human-Subjects Survey 30-day cooldown & calendar blackout check
        ttype = str(ticket.get("ticket_type") or "").strip()
        s_date = str(ticket.get("custom_proposed_start_date") or "").strip()
        e_date = str(ticket.get("custom_proposed_end_date") or "").strip()
        if (
            ttype == "Campus Human-Subjects Survey"
            and s_date
            and e_date
            and "[SURVEY COOLDOWN / CALENDAR NOTICE]" not in prior_blob
        ):
            inst_code = str(ticket.get("custom_instrument_code") or "CAMPUS_SURVEY").strip() or "CAMPUS_SURVEY"
            try:
                res = check_survey(inst_code, s_date, e_date, duckdb_path=db_path)
            except ValueError as exc:
                comments_to_post.append(
                    {
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        "content": render_ticket_brief_html(
                            summary=(
                                f"Automated survey calendar screening could not parse the proposed window "
                                f"({s_date} to {e_date}): {exc}."
                            ),
                            deliverable="Reply with valid start and end dates in YYYY-MM-DD format so calendar screening can complete.",
                            closing="Reference: [SURVEY COOLDOWN / CALENDAR NOTICE]",
                        ),
                    }
                )
                continue
            conflicts = res.get("conflicts") or []
            if conflicts and isinstance(conflicts, list):
                conflict_details = [
                    (
                        str(c.get("conflict_type") or "Calendar overlap").replace("_", " ").title(),
                        f"{c.get('event_name')} ({c.get('window')})",
                    )
                    for c in conflicts
                    if isinstance(c, dict)
                ]
                comments_to_post.append(
                    {
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        "content": render_ticket_brief_html(
                            summary=(
                                f"The proposed {inst_code} survey window ({s_date} to {e_date}) overlaps with an "
                                "existing campus event or 30-day student survey cooldown period."
                            ),
                            deliverable=(
                                "Confirm revised launch dates or note whether an institutional exemption is requested "
                                "for Registrar and IR review."
                            ),
                            details=conflict_details,
                            links=(
                                (
                                    "Survey Governance & Cooldown Policy",
                                    resolve_service_url("cookbook", "/cookbook/governance/survey-governance-and-cooldown/", context="ticket"),
                                ),
                            ),
                            closing="Reference: [SURVEY COOLDOWN / CALENDAR NOTICE]",
                        ),
                    }
                )

    return comments_to_post


@sensor(minimum_interval_seconds=300)
def frappe_intake_governance_sensor(context: SensorEvaluationContext) -> SkipReason:
    """Screen open Frappe HD Tickets for FERPA intake risk and 30-day survey cooldown conflicts."""
    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        tickets = client.list_resource(
            "HD Ticket",
            fields=[
                "name",
                "subject",
                "description",
                "status",
                "ticket_type",
                "custom_instrument_code",
                "custom_proposed_start_date",
                "custom_proposed_end_date",
            ],
            filters=[["status", "not in", ["Resolved", "Closed"]]],
            limit_page_length=200,
        )
    except (requests.RequestException, ValueError) as exc:
        return SkipReason(f"Frappe unreachable for intake governance screening ({exc}).")

    if not tickets:
        return SkipReason("No open HD Tickets requiring intake governance screening.")

    attachments_by_ticket: dict[str, list[str]] = {}
    comments_by_ticket: dict[str, list[str]] = {}
    for t in tickets:
        tname = str(t.get("name") or "")
        if not tname:
            continue
        try:
            files = client.list_resource(
                "File",
                fields=["file_name"],
                filters=[["attached_to_doctype", "=", "HD Ticket"], ["attached_to_name", "=", tname]],
            )
            attachments_by_ticket[tname] = [str(r.get("file_name") or "") for r in files if r.get("file_name")]
            comments = client.list_resource(
                "Comment",
                fields=["content"],
                filters=[["reference_doctype", "=", "HD Ticket"], ["reference_name", "=", tname]],
            )
            comments_by_ticket[tname] = [str(r.get("content") or "") for r in comments if r.get("content")]
        except requests.RequestException:
            continue

    to_post = evaluate_intake_governance(
        tickets,
        attachments_by_ticket=attachments_by_ticket,
        existing_comments_by_ticket=comments_by_ticket,
        duckdb_path=_duckdb_path(),
    )
    if not to_post:
        return SkipReason("All open HD Tickets cleared FERPA & survey cooldown intake screening.")

    posted = 0
    for item in to_post:
        try:
            client.add_comment("HD Ticket", item["ticket_name"], item["content"])
            posted += 1
        except requests.RequestException:
            continue
    return SkipReason(f"Posted {posted} Frappe intake governance notice comment(s).")


@asset(
    group_name="retention_and_archival",
    description="Daily 7-day Kanban sweep moving untouched Closed Frappe tickets to warm Archived status.",
)
def daily_kanban_archive_sweep(context: AssetExecutionContext) -> dict[str, Any]:
    """Sweep `Closed` Frappe tickets untouched >= 7 days to warm `Archived` status (preserving 5 Kanban columns)."""
    from scripts.retention_engine import load_retention_policy, sweep_closed_tickets_to_archived

    policy = load_retention_policy()
    frappe_url = os.getenv("FRAPPE_URL", "").strip().rstrip("/")
    if not frappe_url:
        context.log.info("FRAPPE_URL unset; returning dry-run empty Kanban sweep summary.")
        return {"swept_count": 0, "eligible_count": 0, "dry_run": True}

    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    from frappe_client import SharedFrappeClient, resolve_frappe_secret

    client = SharedFrappeClient(
        frappe_url,
        os.getenv("FRAPPE_USER", "Administrator"),
        resolve_frappe_secret("FRAPPE_PASSWORD", "admin"),
        timeout=15,
    )
    rows = client.list_resource(
        "HD Ticket",
        fields=["name", "subject", "status", "modified", "resolution_date", "custom_closed_at"],
        filters=[["status", "=", "Closed"]],
        limit_page_length=500,
    )
    summary = sweep_closed_tickets_to_archived(
        rows,
        update_ticket_status=lambda tid, patch: client.session.put(
            f"{client.base_url}/api/resource/HD Ticket/{tid}",
            json=patch,
            timeout=15,
        ).raise_for_status(),
        policy=policy,
    )
    context.log.info(f"Daily Kanban sweep moved {summary['swept_count']} ticket(s) to Archived.")
    return summary


@asset(
    group_name="retention_and_archival",
    description="365-day Frappe warm Archive -> lossless DuckDB/Parquet SQL + MinIO WORM archive.",
)
def frappe_sql_archive_sweep(context: AssetExecutionContext) -> dict[str, Any]:
    """Sweep `Archived` Frappe tickets older than 365 days into `archive_itsm.*` with SHA-256 parity."""
    from scripts.retention_engine import (
        archive_warm_tickets_to_sql,
        build_minio_worm_uploader,
        load_retention_policy,
    )

    policy = load_retention_policy()
    frappe_url = os.getenv("FRAPPE_URL", "").strip().rstrip("/")
    if not frappe_url:
        return {"archived_ticket_count": 0, "parity_verified": True}

    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    from frappe_client import SharedFrappeClient, resolve_frappe_secret

    client = SharedFrappeClient(
        frappe_url,
        os.getenv("FRAPPE_USER", "Administrator"),
        resolve_frappe_secret("FRAPPE_PASSWORD", "admin"),
        timeout=15,
    )
    rows = client.list_resource(
        "HD Ticket",
        fields=[
            "name",
            "subject",
            "status",
            "ticket_type",
            "priority",
            "agent_group",
            "creation",
            "first_responded_on",
            "resolution_date",
            "total_hold_time",
            "agreement_status",
            "_user_tags",
            "custom_closed_at",
            "custom_term_code",
            "custom_epic_id",
            "custom_effort_band",
            "custom_work_category",
            "custom_retention_class",
            "custom_retain_until_fy",
            "custom_legal_hold",
            "custom_archived_to_sql_at",
        ],
        filters=[["status", "=", "Archived"]],
        limit_page_length=500,
    )
    summary = archive_warm_tickets_to_sql(
        rows,
        policy=policy,
        upload_worm_fn=build_minio_worm_uploader(policy.itsm_archive_bucket),
        stamp_frappe_fn=lambda tid, ts: client.session.put(
            f"{client.base_url}/api/resource/HD Ticket/{tid}",
            json={"custom_archived_to_sql_at": ts[:19].replace("T", " ")},
            timeout=15,
        ).raise_for_status(),
    )
    context.log.info(f"Archived {summary['archived_ticket_count']} warm ticket(s) to archive_itsm.*.")
    return summary


@asset(
    group_name="retention_and_archival",
    description="Annual FY-close Statutory Retention & Defensible Disposition Review Manifest (`report_only` default).",
)
def annual_retention_disposition_review(context: AssetExecutionContext) -> dict[str, Any]:
    """Generate annual FY-close Disposition Review Manifest honoring Legal Holds & GLBA 16 CFR 314.4(c)(6)(ii)."""
    from scripts.retention_engine import (
        DEFAULT_ITSM_ARCHIVE_DB,
        evaluate_disposition_manifest,
        load_retention_policy,
    )

    policy = load_retention_policy()
    records: list[dict[str, Any]] = []
    if DEFAULT_ITSM_ARCHIVE_DB.is_file():
        con = duckdb.connect(str(DEFAULT_ITSM_ARCHIVE_DB), read_only=True)
        try:
            rows = con.execute(
                "SELECT ticket_id, retention_class, closed_at, academic_term, owner_office, legal_hold FROM archive_itsm.tickets"
            ).fetchall()
            for tid, rcls, closed_at, term_c, office, lhold in rows:
                records.append(
                    {
                        "record_id": f"ticket:{tid}",
                        "record_class": str(rcls or "general_helpdesk_tickets"),
                        "anchor_date": str(closed_at or "")[:10],
                        "term_code": str(term_c or ""),
                        "owner_office": str(office or ""),
                        "legal_hold": bool(lhold),
                    }
                )
        finally:
            con.close()
    manifest = evaluate_disposition_manifest(records, policy=policy)
    out_dir = REPO_ROOT / "data" / "audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"disposition_review_{manifest.as_of_date}.json"
    out_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    context.log.info(
        f"Disposition review manifest written to {out_path} "
        f"(eligible={manifest.eligible_count}, held={manifest.held_count}, mode={manifest.disposition_mode})."
    )
    return manifest.model_dump()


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


_VENV_DBT = REPO_ROOT / ".venv" / ("Scripts" if os.name == "nt" else "bin") / ("dbt.exe" if os.name == "nt" else "dbt")
_DBT_EXECUTABLE = str(_VENV_DBT) if _VENV_DBT.exists() else "dbt"

defs = Definitions(
    assets=[
        sis_and_external_bronze,
        university_analytics_dbt_assets,
        ml_gateway_dfw_scoring,
        gold_marts_to_minio_parquet,
        bi_duckdb_snapshot,
        openmetadata_governance_sync,
        phase6_statutory_and_sem_exports,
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
    ],
    resources={"dbt": DbtCliResource(project_dir=os.fspath(DBT_PROJECT_DIR), dbt_executable=_DBT_EXECUTABLE)},
)
