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
    """Resolve the active DuckDB lakehouse path relative to ``REPO_ROOT`` if relative.

    Returns:
        Absolute path to the DuckDB lakehouse file.
    """
    raw = Path(os.getenv("DUCKDB_PATH", "data/university_lakehouse.duckdb"))
    return raw if raw.is_absolute() else (REPO_ROOT / raw).resolve()


@asset(group_name="bronze_ingestion")
def sis_and_external_bronze(context: AssetExecutionContext) -> str:
    """Route Bronze ingestion across synthetic extractors and campus ERP connectors.

    Args:
        context: Dagster execution context providing structured run logging.

    Returns:
        Encoded asset summary string returned by ``IngestionResult.as_asset_value()``.
    """
    from ingestion.connectors.router import load_connector_config, route_bronze_ingestion

    # Load `SOURCE_MODE`/`SOURCE_ERP`/`INGESTION_TIER` config and execute matching extractor.
    cfg = load_connector_config()
    result = route_bronze_ingestion(cfg, logger=context.log)
    # Surface mode, ERP, target, and tier in Dagster run logs for auditability.
    context.log.info(
        # Log active mode, ERP, target, and progressive tier in Dagster UI.
        f"Loaded Bronze schema '{result.raw_schema}' "
        f"(mode={result.source_mode}, erp={result.source_erp}, "
        f"target={result.ingestion_target}, tier={result.ingestion_tier})."
    )
    return result.as_asset_value()


class _EduOssDbtTranslator(DagsterDbtTranslator):
    """Map every dbt Bronze source across all ERPs onto `sis_and_external_bronze` so dbt never races dlt."""

    def get_asset_key(self, dbt_resource_props: dict[str, object]) -> AssetKey:
        """Return the Dagster ``AssetKey`` for a dbt node, collapsing Bronze sources.

        Args:
            dbt_resource_props: Parsed dbt manifest properties dictionary for one node.

        Returns:
            ``AssetKey("sis_and_external_bronze")`` for every dbt ``source`` node so
            upstream lineage remains ERP-agnostic, or the default translator key.
        """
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
    """Stream dbt Core asset materializations after validating Bronze schema contracts.

    Runs ``validate_bronze_schema_contract`` as a fail-fast preflight before
    invoking ``dbt build`` via ``dagster-dbt`` so missing ERP columns surface
    immediately with remediation hints rather than mid-DAG SQL failures.

    Args:
        context: Dagster execution context for the dbt asset group.
        dbt: Configured ``DbtCliResource`` pointing at ``university_analytics``.

    Yields:
        ``dagster-dbt`` asset materialization and test check events.
    """
    from ingestion.bronze_contract_gate import validate_bronze_schema_contract
    from ingestion.connectors.router import build_dbt_cli_args, load_connector_config

    cfg = load_connector_config()
    # Assert every Bronze table/column referenced by active dbt models exists in DuckDB.
    report = validate_bronze_schema_contract(cfg)
    context.log.info(
        f"Bronze schema contract gate passed ({report.checked_tables} tables, "
        f"{report.checked_columns} columns)."
    )
    # Assemble `dbt build` args including `--select` / `--vars` for campus mode.
    cli_args = build_dbt_cli_args(cfg)
    # `.stream()` executes the dbt subprocess and yields Dagster AssetMaterialization
    # / AssetCheckResult events as each node finishes.
    yield from dbt.cli(cli_args, context=context).stream()


def _existing_gold_tables(duckdb_path: Path) -> set[str]:
    """Return lowercase materialized table/view names present in ``main_gold``.

    Args:
        duckdb_path: Filesystem path to the local DuckDB lakehouse database.

    Returns:
        Set of lowercase table/view names currently materialized in ``main_gold``.
    """
    # Return empty set cleanly when DuckDB has not been materialized yet.
    if not duckdb_path.exists():
        return set()
    # Open DuckDB read-only to avoid acquiring a writer lock during table discovery.
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Query information_schema for every table or view in `main_gold`.
        rows = con.execute(
            "SELECT LOWER(table_name) FROM information_schema.tables WHERE LOWER(table_schema) = 'main_gold';"
        ).fetchall()
        return {str(r[0]) for r in rows}
    finally:
        # Always release the read-only DuckDB file handle promptly.
        con.close()


@asset(
    group_name="gold_distribution",
    deps=[university_analytics_dbt_assets],
)
def gold_marts_to_minio_parquet(context: AssetExecutionContext) -> str:
    """Export materialized Gold marts from DuckDB to MinIO as Zstd Parquet via Arrow.

    Uses DuckDB's ``.to_arrow_table()`` zero-copy C++ export piped directly into
    ``pyarrow.parquet.write_table`` in an in-memory ``BytesIO`` buffer, avoiding
    Python tuple-by-tuple materialization. Higher-tier marts absent from the
    active DuckDB snapshot are skipped cleanly.

    Args:
        context: Dagster execution context for MinIO upload logging.

    Returns:
        Constant status marker ``"gold_exported"``.
    """
    # Import Arrow/Parquet writer lazily so Dagster code-server startup stays fast.
    import io
    import sys

    # `pyarrow.parquet` writes in-memory Zstd Parquet buffers without temp files.
    import pyarrow.parquet as pq

    # Import shared runtime secret helper for least-privilege MinIO credentials.
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    from runtime_secrets import get_minio_client

    # Discover all currently materialized Gold tables dynamically so custom marts export automatically.
    duckdb_path = _duckdb_path()
    available_gold = _existing_gold_tables(duckdb_path)
    # Use least-privilege `gold-writer` MinIO IAM credentials (never root admin).
    client = get_minio_client("gold-writer")
    bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
    # Ensure the destination Gold Parquet bucket exists before streaming uploads.
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)

    exported = 0
    # Open DuckDB read-only to stream each materialized Gold mart into Zstd Parquet buffers.
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        for mart in sorted(available_gold):
            # Zero-copy columnar export directly from DuckDB C++ buffers into PyArrow.
            table = con.sql(f'SELECT * FROM main_gold."{mart}"').to_arrow_table()
            # Serialize Zstd-compressed Parquet into memory and rewind BytesIO to byte 0.
            buf = io.BytesIO()
            pq.write_table(table, buf, compression="zstd")
            data = buf.getvalue()
            # Reset stream cursor to start so `put_object` reads the complete payload.
            buf.seek(0)
            # Upload Parquet snapshot under `marts/<mart>.parquet` in `lakehouse-gold`.
            client.put_object(
                bucket,
                f"marts/{mart}.parquet",
                buf,
                # Provide exact byte length required by MinIO S3 streaming upload API.
                length=len(data),
                content_type="application/octet-stream",
            )
            exported += 1
            # Log exported Gold row count and destination MinIO URI.
            context.log.info(f"Exported main_gold.{mart} ({table.num_rows} rows) -> s3://{bucket}/marts/{mart}.parquet")
    finally:
        # Release DuckDB read handle immediately after all mart uploads finish.
        con.close()
    context.log.info(f"Exported {exported} materialized Gold marts to s3://{bucket}/marts/.")
    return "gold_exported"


@asset(
    group_name="ml_scoring",
    deps=[university_analytics_dbt_assets],
)
def ml_gateway_dfw_scoring(context: AssetExecutionContext) -> str:
    """Train/score L2-isolated XGBoost DFW bottleneck risk model with SHAP & calibration.

    Note:
        Executes ``04-bi-and-analytics/ml/gateway_dfw_xgboost.py`` strictly
        against ``L2_Internal``/``L1_Public`` features and writes predictions
        back to Gold/MinIO/MLflow without ever touching ``L3``/``L4`` tables.
        Skips cleanly when ``mart_course_bottlenecks`` is absent for the active tier.

    Args:
        context: Dagster execution context.

    Returns:
        Run identifier string ``"ml_scored:<run_id>"`` or skip status marker.
    """
    duckdb_path = _duckdb_path()
    if "mart_course_bottlenecks" not in _existing_gold_tables(duckdb_path):
        context.log.info("Skipping ML gateway DFW scoring (main_gold.mart_course_bottlenecks not materialized in active tier).")
        return "ml_skipped:missing_tier2_mart"

    # Execute the ML scoring module via `runpy` so Dagster needs no package install of `04-bi-and-analytics`.
    script = REPO_ROOT / "04-bi-and-analytics" / "ml" / "gateway_dfw_xgboost.py"
    mod = runpy.run_path(str(script))
    # Train/score L2-only XGBoost DFW model and persist predictions to DuckDB + MinIO.
    metrics = mod["run_gateway_dfw_pipeline"](
        duckdb_path=duckdb_path,
        write_to_duckdb=True,
        upload_to_minio=True,
    )
    # Log ROC-AUC, Brier calibration, and demographic-parity fairness metrics in Dagster UI.
    context.log.info(
        # Surface model quality, fairness, and artifact-logging status in run metadata.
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
    """Refresh read-only DuckDB BI and Analyst snapshots and warm Superset Redis cache.

    Args:
        context: Dagster asset execution context providing structured logging.

    Returns:
        Summary status string reflecting whether Superset cache warm-up ran.
    """
    # Add Phase 4 root to sys.path so Superset client and snapshot helpers import cleanly.
    bi_root = str(REPO_ROOT / "04-bi-and-analytics")
    if bi_root not in sys.path:
        sys.path.insert(0, bi_root)
    # Import Superset snapshot builders and REST client lazily inside the Dagster asset.
    from superset.client import SupersetClient
    from superset.duckdb_snapshots import build_analyst_duckdb_snapshot, build_bi_duckdb_snapshot

    # Rebuild the L1/L2 BI snapshot for Superset and EduAI before refreshing Analyst storage.
    build_bi_duckdb_snapshot()
    context.log.info("Refreshed data/bi/university_lakehouse_bi.duckdb for Superset.")
    # Rebuild the restricted L1-L3 Analyst snapshot and log exported unit-record table count.
    analyst_exported = build_analyst_duckdb_snapshot()
    context.log.info(
        f"Refreshed data/analyst/university_lakehouse_analyst.duckdb ({len(analyst_exported)} unit-record tables)."
    )

    # Write monotonic refresh timestamp so Tabularis mirror watchers detect updated snapshots.
    stamp_path = REPO_ROOT / "data" / "bi" / ".snapshot_refreshed_at"
    stamp_path.write_text(datetime.now(UTC).isoformat() + "\n", encoding="utf-8")

    # Refresh quiet operational freshness metadata (`platform_status.json`) for Portal and EduAI.
    try:
        from scripts.statutory_vault import build_platform_status_from_lakehouse, write_platform_status

        # Compute latest snapshot version, active term, and reconciliation stamp from DuckDB.
        status_summary = build_platform_status_from_lakehouse(_duckdb_path())
        status_file = write_platform_status(status_summary)
        context.log.info(f"Updated quiet platform status -> {status_file.name} ({status_summary.format_quiet_line()})")
    except (OSError, ValueError, RuntimeError) as exc:
        # Non-fatal so freshness telemetry never blocks atomic BI snapshot promotion.
        context.log.warning(f"Quiet platform status update skipped ({exc}).")

    # Invoke optional host/container Tabularis mirror sync script if configured and present.
    sync_hook = os.getenv("EDUOSS_TABULARIS_SYNC_SCRIPT", "").strip()
    if sync_hook and Path(sync_hook).is_file():
        import subprocess

        try:
            # Execute the configured mirror sync script with a bounded timeout.
            subprocess.run([sync_hook], check=True, timeout=30)
            context.log.info(f"Synced Tabularis DuckDB mirrors via {sync_hook}.")
        except (OSError, subprocess.SubprocessError) as exc:
            # Log non-fatal sync warnings so BI snapshot publication still succeeds.
            context.log.warning(f"Tabularis mirror sync hook skipped ({exc}).")

    # Probe Superset health and pre-warm chart data endpoints into Redis cache.
    superset_url = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
    try:
        health = requests.get(f"{superset_url}/health", timeout=3)
        if health.ok:
            # SupersetClient handles JWT login + CSRF token handshake automatically.
            client = SupersetClient(
                superset_url,
                os.getenv("SUPERSET_USER", "admin"),
                get_secret("SUPERSET_PASSWORD", "admin"),
            )
            # Rison query `(page_size:50)` fetches up to 50 chart IDs in one REST call.
            charts = client.session.get(f"{superset_url}/api/v1/chart/?q=(page_size:50)", timeout=10).json().get("result", [])
            warmed = 0
            for ch in charts:
                # Requesting `/data/` forces Superset to execute and cache the chart query.
                r = client.session.get(f"{superset_url}/api/v1/chart/{ch['id']}/data/", timeout=15)
                if r.ok:
                    warmed += 1
            # Log count of Superset charts whose Redis cache entries were warmed.
            context.log.info(f"Warmed Superset Redis cache for {warmed} charts.")
    except requests.RequestException as exc:
        # Superset may be stopped in core-only dev runs; cache warming is best-effort.
        context.log.warning(f"Superset cache warming skipped ({exc}).")
    return "bi_snapshot_refreshed"


@asset(
    group_name="data_governance",
    deps=[university_analytics_dbt_assets, ml_gateway_dfw_scoring, bi_duckdb_snapshot],
)
def openmetadata_governance_sync(context: AssetExecutionContext) -> str:
    """Sync dbt manifest, lineage, Superset dashboards, and dbt tests to OpenMetadata.

    Args:
        context: Dagster execution context for logging.

    Returns:
        ``"openmetadata_synced"`` on completion, or ``"openmetadata_skipped"`` if
        OpenMetadata is unreachable and ``OM_STRICT_SYNC`` is not ``"true"``.

    Raises:
        RuntimeError: If OpenMetadata is unreachable and ``OM_STRICT_SYNC=true``.
    """
    # Probe OpenMetadata version endpoint first to verify service reachability.
    om_url = os.getenv("OPENMETADATA_API_URL", "http://localhost:8585/api/v1").rstrip("/")
    try:
        health = requests.get(f"{om_url}/system/version", timeout=5)
        health.raise_for_status()
    except requests.RequestException as exc:
        # Standup/production environments enable OM_STRICT_SYNC=true so governance
        # drift cannot silently pass when OpenMetadata is down.
        if os.getenv("OM_STRICT_SYNC", "false").lower() == "true":
            raise RuntimeError(f"OpenMetadata unreachable at {om_url}: {exc}") from exc
        context.log.warning(f"OpenMetadata unreachable at {om_url}; skipping sync ({exc}).")
        return "openmetadata_skipped"

    # Run `load_openmetadata_governance.py` to push dbt catalog, lineage, and tests.
    script = REPO_ROOT / "03-data-governance" / "scripts" / "load_openmetadata_governance.py"
    mod = runpy.run_path(str(script))
    mod["main"]()
    # Record successful catalog/lineage/test synchronization in Dagster asset logs.
    context.log.info("Synced lineage, Superset dashboards, dbt test results, and APIs to OpenMetadata.")
    return "openmetadata_synced"


@asset(
    group_name="statutory_reporting",
    deps=[university_analytics_dbt_assets],
)
def phase6_statutory_and_sem_exports(context: AssetExecutionContext) -> str:
    """Generate available Phase 6 statutory/SEM exports and archive them to MinIO.

    Produces State SLDS pipe-delimited files, 5-year SEM cohort forecasts,
    NSC StudentTracker 3.0 request/audit files, accreditation matrices, and
    MAD drift reports when prerequisite Gold marts exist, uploading each artifact
    to ``s3://<gold>/compliance/``.

    Args:
        context: Dagster execution context.

    Returns:
        Status marker ``"phase6_archived:<count>"``.
    """
    # Import MinIO client helper lazily to keep Dagster repository import fast.
    import sys

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    from runtime_secrets import get_minio_client

    # Inspect materialized Gold marts so Tier 2/3 compliance exports run only when prerequisites exist.
    available_gold = _existing_gold_tables(_duckdb_path())
    artifacts: list[Path] = []

    # Generate IPEDS DCS and national survey packages when the DCS upload mart is materialized.
    if "mart_ipeds_dcs_key_value_upload" in available_gold:
        pkg_mod = runpy.run_path(
            str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "exports" / "export_reporting_packages.py")
        )
        # Execute the package generator and read its emitted JSON artifact manifest.
        pkg_manifest_path = Path(pkg_mod["export_all_reporting_packages"](duckdb_path=_duckdb_path()))
        pkg_manifest = json.loads(pkg_manifest_path.read_text(encoding="utf-8"))
        # Collect every generated compliance file referenced by the manifest.
        for item in pkg_manifest.get("artifacts", []):
            fname = str(item.get("file") or "").strip()
            if fname:
                cand = pkg_manifest_path.parent / fname
                # Append only existing files so partial optional exports never abort archiving.
                if cand.is_file():
                    artifacts.append(cand)
        artifacts.append(pkg_manifest_path)
    else:
        context.log.info("Skipping IPEDS DCS / national survey package export (mart_ipeds_dcs_key_value_upload absent).")

    # Generate State SLDS pipe-delimited extract when census control totals are materialized.
    if "mart_census_control_totals" in available_gold:
        slds_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "state_slds" / "state_slds_export.py"))
        artifacts.append(slds_mod["export_slds_pipe_delimited"]())
    else:
        context.log.info("Skipping State SLDS export (mart_census_control_totals absent).")

    # Generate SEM forecast, NSC StudentTracker files, and accreditation matrix when retention & GR/OM exist.
    if "mart_ipeds_retention" in available_gold and "mart_ipeds_gr_om_outcomes" in available_gold:
        # Load Phase 6 statutory export scripts via runpy to avoid sys.path pollution.
        sem_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "sem_forecast" / "sem_cohort_forecast.py"))
        nsc_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "nsc" / "nsc_studenttracker_exchange.py"))
        acc_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "dbt_marts" / "render_accreditation_matrix.py"))
        # Execute SEM cohort forecast and NSC StudentTracker request/return validators.
        artifacts.append(sem_mod["main"]())
        artifacts.append(nsc_mod["generate_nsc_request_file"]())
        artifacts.append(nsc_mod["validate_nsc_return_file"]())
        # Refresh accreditation evidence matrix markdown alongside compliance files.
        acc_mod["main"]()
    else:
        context.log.info("Skipping Tier 2/3 SEM, NSC & Accreditation exports (prerequisite marts not materialized).")

    # Upload statutory/SEM exports to `lakehouse-gold/compliance/` using `gold-writer`.
    client = get_minio_client("gold-writer")
    bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
    for fpath in artifacts:
        # `fput_object` streams a local file path directly into MinIO S3 storage.
        client.fput_object(bucket, f"compliance/{fpath.name}", str(fpath))
        context.log.info(f"Archived {fpath.name} -> s3://{bucket}/compliance/{fpath.name}")

    # Run metadata-driven MAD drift profiler and archive `data_drift_profile.json`.
    from orchestration.metadata_drift_profiler import main as run_metadata_drift_profiler

    # Execute drift profiler and archive resulting JSON report to the Gold compliance prefix.
    drift_path = run_metadata_drift_profiler()
    client.fput_object(bucket, f"compliance/{drift_path.name}", str(drift_path))
    context.log.info(f"Archived {drift_path.name} -> s3://{bucket}/compliance/{drift_path.name}")

    # Publish immutable filing bundle to MinIO Statutory Vault when Phase 6 produced artifacts.
    if artifacts:
        # Import statutory vault publisher lazily to keep Dagster startup lightweight.
        from scripts.statutory_vault import (
            build_platform_status_from_lakehouse,
            publish_statutory_filing_vault,
            write_platform_status,
        )

        # Derive term, cycle, and snapshot version from DuckDB and environment overrides.
        status_summary = build_platform_status_from_lakehouse(_duckdb_path())
        term_code = os.getenv("EDUOSS_STATUTORY_TERM_CODE", "").strip() or status_summary.active_term_code or "current"
        cycle = os.getenv("EDUOSS_STATUTORY_CYCLE", "ipeds-statutory").strip() or "ipeds-statutory"
        # Stream artifacts and SHA-256 manifest into the dedicated statutory filing bucket.
        vault_result = publish_statutory_filing_vault(
            cycle=cycle,
            term_code=term_code,
            artifact_paths=artifacts,
            # Stamp the active snapshot version for audit lineage back to DuckDB.
            snapshot_version=status_summary.snapshot_version,
            bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings"),
            minio_client=client,
            minio_public_url=os.getenv("MINIO_CONSOLE_URL", "/storage"),
        )
        # Refresh quiet platform freshness status and emit summary telemetry.
        write_platform_status(status_summary)
        # Log the published S3 prefix, file count, and reconciliation state to Dagster.
        context.log.info(
            f"Published statutory filing vault -> {vault_result['s3_prefix']} "
            f"({vault_result['artifact_count']} artifacts, reconciliation={vault_result['reconciliation_status']})."
        )
    return f"phase6_archived:{len(artifacts)}"


@asset(
    group_name="data_governance",
)
def quarterly_compliance_audit_report(context: AssetExecutionContext) -> str:
    """Generate quarterly FERPA, pg_roles/pgaudit, Sandbox, and EduAI compliance artifacts.

    Args:
        context: Dagster asset execution context providing structured logging.

    Returns:
        Summary string embedding the count of audited EduAI ledger entries.
    """
    # Import compliance audit generator and MinIO client lazily to isolate asset load time.
    from scripts.compliance_audit_report import generate_compliance_report
    from scripts.runtime_secrets import get_minio_client

    # Generate JSON and Markdown compliance evidence locally before optional S3 archival.
    json_path, md_path, report = generate_compliance_report()
    context.log.info(f"Generated compliance audit artifacts: {md_path.name}, {json_path.name}")
    # Archive audit JSON/Markdown to `lakehouse-gold` when MinIO is running.
    try:
        from minio.error import S3Error

        # Acquire gold-writer MinIO client and verify bucket existence before uploading.
        client = get_minio_client("gold-writer")
        bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
        if client.bucket_exists(bucket):
            # Upload both machine-readable JSON and human-readable Markdown audit evidence.
            for fpath in (json_path, md_path):
                client.fput_object(bucket, f"compliance/audits/{fpath.name}", str(fpath))
    except (S3Error, OSError, ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        context.log.warning(f"MinIO archival of compliance audit skipped ({exc}).")
    # Return concise asset status token summarizing audited EduAI ledger volume.
    eduai_summary = report.get("eduai_audit_summary")
    total_entries = eduai_summary.get("total_entries", 0) if isinstance(eduai_summary, dict) else 0
    return f"audit_generated:{total_entries}"


# Serialize DuckDB-writing jobs (`max_concurrent_runs: "1"`) because DuckDB
# allows only a single read-write process lock on `university_lakehouse.duckdb`.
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
    """Emit structured JSONL incident alert and optional notifications on scheduled job failure.

    Appends every job failure to shared ``data/audit/dagster_failure_alerts.jsonl``
    and ``logs/dagster_failure_alerts.jsonl``. When ``ALERT_MODE`` is ``live``
    (not ``shadow``), also dispatches SMTP email, Slack/Teams webhook, and a
    ``P1_Critical`` Frappe Helpdesk ticket.

    Args:
        context: Dagster run-failure context carrying ``dagster_run`` and
            ``failure_event`` metadata.
    """
    # Always persist a local JSONL incident record regardless of `ALERT_MODE`.
    alert = {
        # Timestamp, job name, run ID, and exception message for structured triage.
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "job_name": context.dagster_run.job_name,
        "run_id": context.dagster_run.run_id,
        "error": context.failure_event.message,
    }
    # Write failure details into shared `data/audit/` (read by Portal) and local `logs/`.
    line = json.dumps(alert) + "\n"
    for alert_dir in (REPO_ROOT / "data" / "audit", REPO_ROOT / "logs"):
        alert_dir.mkdir(parents=True, exist_ok=True)
        alert_file = alert_dir / "dagster_failure_alerts.jsonl"
        # Append single-line JSONL record so Portal and log shippers can tail failures safely.
        with alert_file.open("a", encoding="utf-8") as fh:
            fh.write(line)
    context.log.error(f"ELT FAILURE ALERT recorded to data/audit/dagster_failure_alerts.jsonl: {alert}")

    alert_mode = os.getenv("ALERT_MODE", "live").strip().lower()
    # INVARIANT: In pilot/shadow mode, log locally without paging campus SMTP/helpdesk.
    if alert_mode == "shadow":
        context.log.info("ALERT_MODE=shadow active; skipping external webhook/SMTP/Frappe delivery.")
        return

    # Assemble shared deliverable-first incident brief reused across SMTP email and Frappe ticket.
    run_id_str = str(alert["run_id"])
    job_name_str = str(alert["job_name"])
    # Continue building structured Frappe ticket payload and metadata fields.
    err_str = str(alert["error"]).strip()[:1500]
    brief_kwargs: dict[str, Any] = {
        "summary": f"Scheduled job {job_name_str} failed on run {run_id_str[:8]} at {alert['timestamp_utc']}.",
        # State exact engineering recovery outcome needed to restore BI and Portal health.
        "deliverable": (
            "Identify and resolve the failing step, then re-run the job so BI snapshots and "
            "Portal health status return to current."
        ),
        # Include pipeline metadata and bounded diagnostic failure excerpt.
        "details": (
            ("Pipeline job", job_name_str),
            ("Run ID", run_id_str[:8]),
            ("Timestamp (UTC)", str(alert["timestamp_utc"])),
        ),
        # Attach ticket-context run log and triage runbook links via service_urls.py.
        "code_label": "Failure excerpt",
        "code_excerpt": err_str,
        "links": (
            ("Dagster Run Log", resolve_service_url("dagster", f"/dagster/runs/{run_id_str}", context="ticket")),
            # Link the Cookbook quarantine and incident triage SOP.
            (
                "Cookbook Incident & Quarantine Triage",
                resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
            ),
        ),
    }

    # Optionally dispatch multipart plain-text + HTML SMTP email when relay env vars are set.
    smtp_host = os.getenv("SMTP_HOST", os.getenv("EMAIL_SMTP_HOST", "")).strip()
    mail_to = os.getenv("ALERT_EMAIL_TO", os.getenv("EMAIL_INTAKE_ADDRESS", "")).strip()
    if smtp_host and mail_to:
        # Lazy-import stdlib SMTP helpers only when email alerting is enabled.
        import smtplib
        from email.message import EmailMessage

        # Parse Mailpit/campus SMTP port, STARTTLS flag, and optional auth credentials.
        smtp_port = int(os.getenv("SMTP_PORT", os.getenv("EMAIL_SMTP_PORT", "1025")) or "1025")
        use_tls = os.getenv("SMTP_USE_STARTTLS", os.getenv("EMAIL_SMTP_STARTTLS", "false")).strip().lower() in {"1", "true", "yes"}
        smtp_user = os.getenv("SMTP_USER", "").strip()
        smtp_pw = get_secret("EMAIL_SMTP_PASSWORD", "")
        # Resolve absolute HTTPS email-context links so external mail clients can open them directly.
        email_brief_kwargs = {
            **brief_kwargs,
            "links": (
                ("Dagster Run Log", resolve_service_url("dagster", f"/dagster/runs/{run_id_str}", context="email")),
                # Include absolute Cookbook triage SOP link for SMTP alerts.
                (
                    "Cookbook Incident & Quarantine Triage",
                    # Resolve via email context so the Cookbook link is always absolute HTTPS.
                    resolve_service_url(
                        "cookbook",
                        "/cookbook/runbooks/incident-quarantine-and-drift-triage/",
                        context="email",
                    ),
                ),
            ),
        }
        # Build RFC 5322 multipart text/plain + text/html email alert.
        msg = EmailMessage()
        msg["Subject"] = f"[edu-oss] Pipeline attention needed: {job_name_str} ({run_id_str[:8]})"
        msg["From"] = os.getenv("MAIL_FROM", mail_to)
        msg["To"] = mail_to
        # Attach both plain-text and TipTap HTML alternatives.
        msg.set_content(render_ticket_brief_text(**email_brief_kwargs))
        msg.add_alternative(render_ticket_brief_html(**email_brief_kwargs), subtype="html")
        try:
            # Open SMTP connection, upgrade to STARTTLS if configured, and send alert.
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as client:
                if use_tls:
                    client.starttls()
                # Authenticate only when both SMTP username and password are supplied.
                if smtp_user and smtp_pw:
                    client.login(smtp_user, smtp_pw)
                client.send_message(msg)
        # Never block Slack/Frappe delivery if SMTP relay is misconfigured or down.
        except (OSError, smtplib.SMTPException) as exc:
            context.log.warning(f"SMTP failure alert skipped ({exc}).")

    # Optional Slack/Teams incoming webhook notification.
    webhook_url = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        # Dispatch Slack/Teams-compatible JSON `{"text": ...}` payload with 10s timeout.
        try:
            # Post short alert summary so operators see failing job name and run ID.
            requests.post(
                webhook_url,
                # Format concise job/run summary for Slack or Teams channels.
                json={
                    "text": f"[edu-oss] Pipeline {job_name_str} (run {run_id_str[:8]}) needs review: {err_str[:400]}"
                # Continue building structured Frappe ticket payload and metadata fields.
                },
                timeout=10,
            ).raise_for_status()
        except requests.RequestException as exc:
            # Never raise from webhook failure so Frappe ticket creation still runs.
            context.log.warning(f"Failed to deliver alert webhook to {webhook_url}: {exc}")

    # File a `P1_Critical` / `Urgent` incident ticket in Frappe Helpdesk.
    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    try:
        # Open authenticated `SharedFrappeClient` and file P1 Dagster failure ticket.
        client = _open_frappe_client(frappe_url, timeout=10)
        client.create_ticket(
            subject=f"[P1_Critical] Dagster Failure: {job_name_str} ({run_id_str[:8]})",
            # Render deliverable-first TipTap HTML brief with root-relative links.
            description=render_ticket_brief_html(**brief_kwargs),
            priority="Urgent",
            # Continue building structured Frappe ticket payload and metadata fields.
            agent_group="ir-core-analytics",
            ticket_type="Dashboard Access or Bug",
            raised_by="dagster-alerts@eduoss.local",
        )
    # Warn rather than crashing the failure sensor when Frappe is unreachable.
    except (requests.RequestException, ValueError) as exc:
        context.log.warning(f"Frappe failure ticket skipped ({exc}).")


def evaluate_calendar_milestones(
    duckdb_path: Path,
    target_date: str | None = None,
) -> list[RunRequest] | SkipReason:
    """Inspect institutional calendar tables for census, midterm, EOT, and R2T4 milestones.

    Groups matching careers by ``(milestone_type, term_code, milestone_date)``
    so each milestone fires one deterministic ``RunRequest`` keyed by date.

    Args:
        duckdb_path: Path to ``university_lakehouse.duckdb``.
        target_date: Optional ISO date ``YYYY-MM-DD`` override (defaults to
            DuckDB ``CURRENT_DATE``).

    Returns:
        List of Dagster ``RunRequest`` objects with ``eduoss/*`` tags, or a
        ``SkipReason`` when no milestone falls on the target date.
    """
    if not duckdb_path.exists():
        return SkipReason("Lakehouse DuckDB not initialized yet.")
    # Open DuckDB read-only to inspect institutional or academic calendar milestone flags.
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Prefer `dim_institutional_calendar` (includes R2T4 60% & break flags) when built.
        has_inst = con.execute(
            # Probe DuckDB catalog to check whether `dim_institutional_calendar` exists.
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_institutional_calendar'"
        ).fetchone()
        # Select `dim_institutional_calendar` when present, else legacy `dim_academic_calendar`.
        use_inst = bool(has_inst and has_inst[0] > 0)
        tbl_name = "main_gold.dim_institutional_calendar" if use_inst else "main_gold.dim_academic_calendar"
        # Fall back cleanly to `FALSE` constants when querying legacy `dim_academic_calendar`.
        cols = (
            # Full institutional calendar includes R2T4 60% and campus break flags.
            "career_code, term_code, is_census_day, is_midterm_day, is_eot_day, "
            "is_r2t4_60pct_day, is_campus_break_or_closure, CAST(calendar_date AS VARCHAR) AS milestone_date"
            if use_inst
            # Legacy academic calendar emits FALSE stubs for R2T4 and break booleans.
            else "career_code, term_code, is_census_day, is_midterm_day, is_eot_day, "
            # Alias missing columns as FALSE so downstream tuple unpacking stays uniform.
            "FALSE AS is_r2t4_60pct_day, FALSE AS is_campus_break_or_closure, CAST(calendar_date AS VARCHAR) AS milestone_date"
        )
        # Filter only rows where at least one reporting milestone boolean is TRUE.
        cond = (
            # Include R2T4 60% day predicate only when `dim_institutional_calendar` exists.
            "(is_census_day IS TRUE OR is_midterm_day IS TRUE OR is_eot_day IS TRUE OR is_r2t4_60pct_day IS TRUE)"
            if use_inst
            else "(is_census_day IS TRUE OR is_midterm_day IS TRUE OR is_eot_day IS TRUE)"
        )
        # Parameterize `target_date` if provided; otherwise evaluate DuckDB `CURRENT_DATE`.
        if target_date is not None:
            # Query milestone flags for the explicit `target_date` test/backfill override.
            hits = con.execute(
                f"""
                SELECT {cols}
                FROM {tbl_name}
                WHERE calendar_date = CAST(? AS DATE)
                  AND {cond}
                ORDER BY term_code, career_code;
                """,
                # Bind `target_date` ISO string parameter safely via `?`.
                [target_date],
            ).fetchall()
        else:
            # Production sensor ticks omit `target_date` and query live DuckDB `CURRENT_DATE`.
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
        # Always close DuckDB read connection before returning RunRequests.
        con.close()

    if not hits:
        return SkipReason("No career census, midterm, EOT, or R2T4 60% milestone scheduled for today.")

    # Coalesce multiple careers hitting the same `(milestone_type, term, date)` into one run.
    grouped: dict[tuple[str, str, str], tuple[list[str], bool]] = {}
    for career_code, term_code, is_census, is_midterm, is_eot, is_r2t4, is_brk, m_date in hits:
        # Expand each milestone boolean flag into its canonical `m_type` tag.
        for flag, m_type in (
            # Map calendar boolean columns to Dagster `eduoss/milestone` tag names.
            (is_census, "census"),
            (is_midterm, "midterm"),
            # Map end-of-term and federal R2T4 60% checkpoints to milestone tags.
            (is_eot, "eot"),
            (is_r2t4, "r2t4_60pct"),
        ):
            # Only group active milestone flags; track whether any row falls on a break.
            if flag:
                # Track career list and whether any matching calendar row falls on a break.
                bucket, _brk_flag = grouped.setdefault((m_type, str(term_code), str(m_date)), ([], False))
                bucket.append(str(career_code))
                # Mark group as campus-break if any matching career calendar row is a closure.
                if is_brk:
                    grouped[(m_type, str(term_code), str(m_date))] = (bucket, True)

    requests_out: list[RunRequest] = []
    # Emit one deterministic `RunRequest` per milestone keyed by `run_key` for idempotency.
    for (m_type, term_code, m_date), (careers, is_brk) in sorted(grouped.items()):
        careers_csv = ",".join(sorted(set(careers)))
        # Build RunRequest with unique `milestone:...` run_key and tag payload.
        requests_out.append(
            RunRequest(
                # Deterministic run_key prevents duplicate Dagster runs per milestone date.
                run_key=f"milestone:{m_type}:{term_code}:{m_date}",
                # Attach `eduoss/*` tags so downstream assets/audits see milestone context.
                tags={
                    # Canonical milestone identifier (`census`, `midterm`, `eot`, `r2t4_60pct`).
                    "eduoss/milestone": m_type,
                    # Alias `r2t4_60pct` to `eot` snapshot_type for statutory archiver parity.
                    "eduoss/snapshot_type": "eot" if m_type == "r2t4_60pct" else m_type,
                    "eduoss/term_code": term_code,
                    # Record affected career codes, milestone date, and break override flag.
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
    """Return statutory filing windows closing within ``within_days`` of a date.

    Args:
        duckdb_path: Path to ``university_lakehouse.duckdb``.
        target_date: Optional ISO date ``YYYY-MM-DD``; defaults to ``CURRENT_DATE``.
        within_days: Inclusive lookahead horizon in calendar days.

    Returns:
        List of dicts describing upcoming statutory filing deadlines ordered by
        ``end_date`` and ``event_id``.
    """
    if not duckdb_path.exists():
        return []
    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Guard against unbuilt Gold planning events table before querying deadlines.
        has_ev = con.execute(
            # Check `information_schema` so uninitialized databases return `[]` safely.
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'fct_institutional_planning_events'"
        ).fetchone()
        # Return empty deadline list when Gold planning table has not been built yet.
        if not has_ev or has_ev[0] == 0:
            return []
        # Repeat `target_date` parameter three times matching the three `{ref_expr}` placeholders.
        ref_expr = "CAST(? AS DATE)" if target_date is not None else "CURRENT_DATE"
        params = [target_date] if target_date is not None else []
        # Query statutory filing deadlines closing within `[ref_expr, ref_expr + within_days]`.
        rows = con.execute(
            # Compute `days_remaining` relative to `ref_expr` inside DuckDB SQL.
            f"""
            SELECT event_id, event_name, event_owner, CAST(end_date AS VARCHAR),
                   (end_date - {ref_expr}) AS days_remaining, accreditation_ref
            FROM main_gold.fct_institutional_planning_events
            WHERE event_category = 'STATUTORY_FILING'
              AND end_date >= {ref_expr}
              AND (end_date - {ref_expr}) <= ?
            ORDER BY end_date, event_id;
            """,
            # Bind optional `target_date` three times plus lookahead `within_days`.
            [*params, *params, *params, within_days],
        ).fetchall()
        # Materialize query tuples into JSON-ready statutory alert dictionaries.
        return [
            {
                # Map event identifier, display title, and responsible steward owner.
                "event_id": r[0],
                "event_name": r[1],
                "event_owner": r[2],
                # Include formatted deadline date, countdown days, and HLC/IPEDS reference.
                "end_date": r[3],
                "days_remaining": int(r[4]),
                "accreditation_ref": r[5],
            }
            # Convert each DuckDB row tuple into a serialized deadline alert object.
            for r in rows
        ]
    finally:
        # Release DuckDB read handle after querying statutory filing window.
        con.close()


def evaluate_recurring_filing_epics(
    duckdb_path: Path,
    *,
    projects_db_path: Path | None = None,
    target_date: str | None = None,
    within_days: int = 30,
) -> list[dict[str, object]]:
    """Idempotently spawn T-30d Recurring Filing Epics from upcoming statutory deadlines.

    Args:
        duckdb_path: Path to the unified DuckDB lakehouse file.
        projects_db_path: Optional override path to the Projects SQLite WAL store.
        target_date: Optional ISO date string overriding ``CURRENT_DATE``.
        within_days: Lookahead window in days before statutory submission deadlines.

    Returns:
        List of newly spawned Epic metadata dicts (empty when none are due).
    """
    # Query upcoming statutory deadlines inside the lookahead window.
    upcoming = evaluate_statutory_deadline_alerts(duckdb_path, target_date=target_date, within_days=within_days)
    if not upcoming:
        return []
    # Add Phase 4 assistant directories so ProjectsStore resolves inside Dagster workers.
    bi_dir = str(REPO_ROOT / "04-bi-and-analytics")
    ai_dir = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
    for p in (bi_dir, ai_dir):
        if p not in sys.path:
            # Prepend missing directory to sys.path before importing ProjectsStore.
            sys.path.insert(0, p)
    from ai_assistant.projects_store import ProjectsStore

    # Open the Projects store and collect newly created recurring filing Epics.
    store = ProjectsStore(projects_db_path)
    spawned: list[dict[str, object]] = []
    for ev in upcoming:
        # Extract stable event slug, human label, and deadline date.
        ev_id = str(ev.get("event_id") or "statutory")
        ev_name = str(ev.get("event_name") or ev_id)
        end_dt = str(ev.get("end_date") or "")[:10]
        # Skip incomplete calendar milestones lacking a target deadline date.
        if not end_dt:
            continue
        # Map SLDS/NSC events to SOP-02 and IPEDS/federal cycles to SOP-01.
        sop_id = "SOP-02" if any(k in ev_name.lower() for k in ("slds", "nsc", "state")) else "SOP-01"
        # Idempotently create or reuse the recurring filing Epic for this term window.
        epic, created = store.ensure_calendar_recurring_epic(
            cycle_code=ev_id,
            # Pass deadline year and window date alongside SOP-01 or SOP-02 template ID.
            term_code=end_dt[:4],
            window_open_date=end_dt,
            sop_id=sop_id,
        )
        # Record only newly created Epics for observability logging.
        if created:
            spawned.append({"epic_id": epic["epic_id"], "event_name": ev_name, "sop_id": sop_id})
    return spawned


@sensor(job=full_elt_job)
def academic_calendar_milestone_sensor() -> list[RunRequest] | SkipReason:
    """Trigger snapshot & reporting builds and idempotent T-30d Recurring Filing Epics.

    Returns:
        List of Dagster ``RunRequest`` objects when milestones fire, or a ``SkipReason``.
    """
    # Best-effort spawn of upcoming T-30d statutory Epics before evaluating build triggers.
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
    """Gate intra-day BI delta refreshes to Add/Drop or Census +/-3 days.

    Defers automatically during configured Server 1 ERP peak blackout windows,
    weekends, or campus breaks/closures so daytime OLTP and holidays stay quiet.

    Args:
        duckdb_path: Path to ``university_lakehouse.duckdb``.
        target_date: Optional ISO date override (defaults to ``CURRENT_DATE``).
        now: Optional UTC/local timestamp override used for blackout & run-key
            hour bucketing in tests.

    Returns:
        Single-element ``RunRequest`` list when active, or ``SkipReason`` when
        deferred or out of window.
    """
    from ingestion.connectors.sql_sis import is_in_peak_blackout_window

    # Check Server 1 ERP blackout windows before querying DuckDB calendar state.
    in_blackout, active_win = is_in_peak_blackout_window(now=now)
    if in_blackout:
        return SkipReason(f"Deferred intra-day census refresh during ERP blackout window ({active_win}).")
    # Exit early before opening DuckDB when lakehouse file has not been created yet.
    if not duckdb_path.exists():
        return SkipReason("Lakehouse DuckDB not initialized yet.")

    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        # Ensure `dim_institutional_calendar` exists before probing Add/Drop/Census flags.
        has_inst = con.execute(
            # Guard query until dbt builds `main_gold.dim_institutional_calendar`.
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = 'main_gold' AND table_name = 'dim_institutional_calendar'"
        ).fetchone()
        # Skip gracefully if `dim_institutional_calendar` has not materialized yet.
        if not has_inst or has_inst[0] == 0:
            return SkipReason("dim_institutional_calendar not materialized yet.")
        # Use parameterized date when testing; otherwise evaluate DuckDB `CURRENT_DATE`.
        ref_expr = "CAST(? AS DATE)" if target_date is not None else "CURRENT_DATE"
        params = [target_date] if target_date is not None else []
        # Prefer `UG` career calendar row (falling back to `ALL`) for campus-wide window gating.
        row = con.execute(
            # Fetch Add/Drop, census distance, break, and weekend flags for `ref_expr`.
            f"""
            SELECT CAST(calendar_date AS VARCHAR), term_code, is_add_drop_window,
                   days_from_census, is_campus_break_or_closure, is_weekend
            FROM main_gold.dim_institutional_calendar
            WHERE calendar_date = {ref_expr}
              AND career_code IN ('UG', 'ALL')
            ORDER BY CASE WHEN career_code = 'UG' THEN 0 ELSE 1 END
            LIMIT 1;
            """,
            # Bind optional `target_date` string when evaluating test/backfill dates.
            params,
        ).fetchone()
    finally:
        # Release DuckDB read handle immediately after probing today's calendar row.
        con.close()

    # Skip cleanly if no institutional calendar record matches the requested date.
    if not row:
        return SkipReason("No calendar row found for target date.")
    cal_dt, term_code, is_add_drop, days_from_census, is_break, is_wknd = row
    # Defer intra-day BI refreshes on weekends and official campus closures.
    if is_break or is_wknd:
        return SkipReason(f"Deferred intra-day census refresh on weekend/campus break ({cal_dt}).")
    # Trigger only during Add/Drop or within +/- 3 calendar days of Census Day.
    near_census = days_from_census is not None and abs(int(days_from_census)) <= 3
    if not (is_add_drop or near_census):
        return SkipReason(f"Outside Add/Drop or Census +/-3d window ({cal_dt}).")
    # Bucket `run_key` by hour so multiple 4-hour sensor ticks in one day remain distinct.
    bucket_hr = (now or datetime.now(UTC)).strftime("%H")
    return [
        # Request an `intraday_bi_refresh_job` run tagged with trigger & calendar date.
        RunRequest(
            run_key=f"intraday-census:{cal_dt}:{bucket_hr}",
            # Tag run with trigger source, active term, and calendar date for auditability.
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
    """Compute idempotent Frappe ticket payloads for ``main_quarantine`` exceptions.

    Compares current row counts in quarantine views against the persisted
    Dagster sensor cursor and existing open ticket subjects so repeated sensor
    ticks never file duplicate steward tickets.

    Args:
        duckdb_path: Path to ``university_lakehouse.duckdb``.
        cursor_raw: JSON string from ``context.cursor`` mapping anomaly codes to
            last-seen row counts.
        open_subjects: Set of active (non-Resolved/Closed) Frappe ticket
            subjects used to prevent duplicate ticket creation across restarts.

    Returns:
        Tuple ``(next_cursor_json, tickets_to_create, status_reason)``.
    """
    # Parse prior per-anomaly quarantine counts from persisted Dagster sensor cursor.
    prev_counts: dict[str, int] = {}
    if cursor_raw:
        try:
            # Deserialize JSON cursor dictionary mapping anomaly codes to prior counts.
            loaded = json.loads(cursor_raw)
            if isinstance(loaded, dict):
                prev_counts = {str(k): int(v) for k, v in loaded.items()}
        except (ValueError, TypeError):
            # Ignore corrupt/legacy non-JSON cursor payloads safely.
            prev_counts = {}

    if not duckdb_path.exists():
        return json.dumps(prev_counts, sort_keys=True), [], "Lakehouse DuckDB not initialized yet."

    con = duckdb.connect(str(duckdb_path), read_only=True)
    # Collect non-zero row counts keyed by quarantine anomaly code.
    current_counts: dict[str, int] = {}
    try:
        # Count unmapped program/fund exceptions across dbt's `main_quarantine` views.
        for tbl, code in (
            # Map quarantine view names to canonical steward triage anomaly codes.
            ("main_quarantine.quarantine_unmapped_programs", "UNMAPPED_PROGRAM_CODE"),
            ("main_quarantine.quarantine_orphan_aid", "UNMAPPED_FUND_CODE"),
        ):
            # Probe each quarantine view individually so partial dbt builds still triage.
            try:
                # Count quarantined rows; skip empty (`0`) tables cleanly.
                row = con.execute(f"SELECT COUNT(*) FROM {tbl};").fetchone()
                cnt = int(row[0]) if row else 0
                # Record non-zero quarantine counts keyed by anomaly code.
                if cnt > 0:
                    current_counts[code] = cnt
            except duckdb.Error:
                # Ignore views absent in lower ingestion tiers or partial builds.
                continue
    finally:
        con.close()

    # Persist canonical sorted JSON cursor and exit early if zero anomalies remain.
    next_cursor = json.dumps(current_counts, sort_keys=True)
    if not current_counts:
        return next_cursor, [], "Zero quarantined rows in main_quarantine."

    # Load `frappe_webhook_router.py` via `runpy` to map anomaly codes to steward queues.
    router_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "frappe_webhook_router.py"))
    route_alert = router_mod["route_quarantine_alert"]
    # Snapshot existing open Frappe subjects and prepare incremental ticket payloads.
    existing = open_subjects or set()
    tickets_to_create: list[dict[str, str]] = []
    for code, cnt in sorted(current_counts.items()):
        # Skip anomaly codes whose row count has not changed since the last tick.
        if prev_counts.get(code) == cnt:
            continue
        # Resolve steward queue and ticket subject from `frappe_webhook_router.py`.
        ticket = route_alert(code, f"Detected {cnt} quarantined records in DuckDB main_quarantine.")
        # Also skip if an open Frappe ticket with the exact same subject already exists.
        if ticket["subject"] in existing:
            continue
        # Resolve declarative steward display title from `intake_schemas.yaml`.
        steward_name = str(ticket.get("steward_title") or resolve_steward_title(str(ticket.get("assigned_steward") or "")))
        friendly_desc = render_ticket_brief_html(
            # Continue building structured Frappe ticket payload and metadata fields.
            summary=(
                f"Overnight data quality checks quarantined {cnt} unmapped record(s) under {code} "
                "so official dashboards and statutory marts remain unaffected."
            ),
            # State the exact crosswalk mapping deliverable needed from the steward.
            deliverable=(
                "Confirm the authoritative crosswalk mapping for the unmapped source code(s) and "
                "re-run the pipeline to clear the quarantine table."
            ),
            # Attach assigned steward title, quarantined count, and rule identifier.
            details=(
                ("Assigned steward", steward_name),
                ("Quarantined rows", str(cnt)),
                ("Rule", code),
            ),
            # Provide ticket-context links to Cookbook triage, Dagster, and OpenMetadata.
            links=(
                (
                    "Cookbook Incident & Quarantine Triage",
                    resolve_service_url("cookbook", "/cookbook/runbooks/incident-quarantine-and-drift-triage/", context="ticket"),
                ),
                # Link Dagster sensors and the OpenMetadata governance catalog.
                ("Dagster Automation", resolve_service_url("dagster", "/dagster/automation", context="ticket")),
                ("OpenMetadata Governance Catalog", resolve_service_url("governance", "/governance/", context="ticket")),
            ),
        )
        tickets_to_create.append(
            {
                # Deduplicated subject, diagnostic count body, SLA priority, and steward queue.
                "subject": str(ticket["subject"]),
                "description": friendly_desc,
                "priority": "High" if ticket["priority"] == "P2_Urgent" else "Medium",
                # Target Frappe Helpdesk `agent_group` and automated sender address.
                "agent_group": str(ticket["queue"]),
                "raised_by": "dagster-alerts@eduoss.local",
            }
        )

    # Return early when every non-zero anomaly already matches cursor or open tickets.
    if not tickets_to_create:
        return next_cursor, [], f"Quarantine findings already ticketed/tracked: {sorted(current_counts.items())}"
    return next_cursor, tickets_to_create, f"Opened Frappe Helpdesk tickets for quarantine findings: {sorted(current_counts.items())}"


@sensor(minimum_interval_seconds=3600)
def frappe_quarantine_triage_sensor(context: SensorEvaluationContext) -> SkipReason:
    """Idempotently open Frappe Helpdesk steward tickets for ``quarantine_*`` rows.

    Reads currently open ticket subjects from Frappe and reconciles against the
    persisted Dagster cursor so each anomaly count change opens at most one
    steward ticket, and advances the cursor only after ticket POST succeeds.

    Args:
        context: Dagster sensor context holding the persisted ``cursor`` string.

    Returns:
        Dagster ``SkipReason`` explaining how many tickets were created or why
        the tick was a no-op (this sensor creates Frappe tickets directly rather
        than launching a Dagster job).
    """
    # Resolve lakehouse path, Frappe base URL, and currently open ticket subjects.
    duckdb_path = _duckdb_path()
    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    open_subjects: set[str] = set()
    client: Any = None
    # Query open `HD Ticket` subjects via `SharedFrappeClient` to avoid duplicate alerts.
    try:
        client = _open_frappe_client(frappe_url, timeout=10)
        for item in client.list_resource("HD Ticket", fields=["subject", "status"], limit_page_length=500):
            # Track only active (unresolved/open) ticket subjects for idempotency.
            if str(item.get("status", "")) not in {"Resolved", "Closed"} and item.get("subject"):
                open_subjects.add(str(item["subject"]))
    except (requests.RequestException, ValueError):
        client = None

    # Compute incremental quarantine tickets relative to persisted Dagster cursor.
    next_cursor, tickets_to_create, reason = evaluate_quarantine_triage(
        # Pass lakehouse path, persisted cursor JSON, and active ticket subjects.
        duckdb_path=duckdb_path,
        cursor_raw=context.cursor,
        open_subjects=open_subjects,
    )
    if not tickets_to_create:
        # Advance cursor when counts dropped back to zero or were already tracked.
        context.update_cursor(next_cursor)
        return SkipReason(reason)
    if client is None:
        return SkipReason(f"Pending quarantine tickets ({len(tickets_to_create)}); Frappe unreachable.")

    # POST each pending quarantine ticket before advancing the persisted cursor.
    try:
        # Create each new `HD Ticket` via authenticated Frappe REST session.
        for payload in tickets_to_create:
            client.post_resource("HD Ticket", payload)
    except requests.RequestException as exc:
        # Preserve cursor on HTTP error so the next sensor tick retries creation.
        return SkipReason(f"Quarantine ticket creation failed ({exc}).")
    context.update_cursor(next_cursor)
    return SkipReason(reason)


# Resolve `.venv/bin/dbt` (or `.venv/Scripts/dbt.exe` on Windows) so `dagster dev`
# works even when launched from outside an activated virtualenv.
def evaluate_intake_governance(
    tickets: list[dict[str, object]],
    *,
    attachments_by_ticket: dict[str, list[str]] | None = None,
    existing_comments_by_ticket: dict[str, list[str]] | None = None,
    duckdb_path: Path | None = None,
) -> list[dict[str, str]]:
    """Evaluate open Frappe HD Tickets for FERPA/GLBA intake risks and 30-day survey cooldown collisions.

    Args:
        tickets: Open ``HD Ticket`` dictionaries fetched from Frappe Desk.
        attachments_by_ticket: Optional mapping of ticket ID -> attached filenames.
        existing_comments_by_ticket: Optional mapping of ticket ID -> prior comment strings for idempotency.
        duckdb_path: Optional override path to the DuckDB lakehouse containing survey calendars.

    Returns:
        List of comment payloads ready to POST to Frappe ``/api/resource/Comment``.
    """
    # Dynamically load ticketing FERPA risk and survey-calendar helpers without path coupling.
    email_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "configure_email.py"))
    survey_mod = runpy.run_path(str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing" / "survey_calendar_guard.py"))
    assess_ferpa = email_mod["assess_inbound_email_ferpa_risk"]
    check_survey = survey_mod["check_survey_window_conflicts"]

    # Normalize optional lookup maps and target DuckDB path before iterating open tickets.
    att_map = attachments_by_ticket or {}
    cmt_map = existing_comments_by_ticket or {}
    db_path = duckdb_path or _duckdb_path()
    comments_to_post: list[dict[str, str]] = []

    # Screen each open ticket for FERPA/GLBA risk and Campus Survey cooldown conflicts.
    for ticket in tickets:
        # Skip unnamed tickets so Frappe API calls never target an empty resource key.
        tname = str(ticket.get("name") or "").strip()
        if not tname:
            continue
        # Skip already-resolved or closed tickets to avoid noisy retroactive comments.
        status = str(ticket.get("status") or "").strip()
        if status in {"Resolved", "Closed"}:
            continue
        # Concatenate existing comments once per ticket to guarantee idempotent notice posting.
        subj = str(ticket.get("subject") or "")
        desc = str(ticket.get("description") or "")
        prior_blob = "\n".join(cmt_map.get(tname, []))

        # 1. Inbound email / ticket FERPA & bulk-attachment screening
        if "[FERPA / GLBA INTAKE NOTICE]" not in prior_blob:
            risk = assess_ferpa(subj, desc, att_map.get(tname, ()))
            # Emit a stewardship notice comment whenever PII keywords or risky bulk attachments appear.
            if bool(risk.get("flagged")) and str(risk.get("warning_banner") or ""):
                comments_to_post.append(
                    {
                        # Target the flagged ticket with the standardized FERPA/GLBA warning banner.
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        "content": str(risk["warning_banner"]),
                    }
                )

        # 2. Structured Campus Human-Subjects Survey 30-day cooldown & calendar blackout check
        ttype = str(ticket.get("ticket_type") or "").strip()
        s_date = str(ticket.get("custom_proposed_start_date") or "").strip()
        e_date = str(ticket.get("custom_proposed_end_date") or "").strip()
        # Run cooldown collision checks only for human-subjects surveys with populated date bounds.
        if (
            ttype == "Campus Human-Subjects Survey"
            and s_date
            and e_date
            # Skip tickets that already received a cooldown/calendar notice comment.
            and "[SURVEY COOLDOWN / CALENDAR NOTICE]" not in prior_blob
        ):
            # Resolve optional survey instrument code defaulting to generic `CAMPUS_SURVEY`.
            inst_code = str(ticket.get("custom_instrument_code") or "CAMPUS_SURVEY").strip() or "CAMPUS_SURVEY"
            # Catch inverted or malformed date windows and surface actionable guidance on the ticket.
            try:
                res = check_survey(inst_code, s_date, e_date, duckdb_path=db_path)
            except ValueError as exc:
                # Notify requester/steward when proposed survey window dates fail validation.
                comments_to_post.append(
                    {
                        # Post invalid-date guidance directly onto the Frappe ticket thread.
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        # Render clean TipTap HTML noting the unparseable date window.
                        "content": render_ticket_brief_html(
                            summary=(
                                f"Automated survey calendar screening could not parse the proposed window "
                                f"({s_date} to {e_date}): {exc}."
                            ),
                            # Request YYYY-MM-DD dates and include quiet idempotency marker.
                            deliverable="Reply with valid start and end dates in YYYY-MM-DD format so calendar screening can complete.",
                            closing="Reference: [SURVEY COOLDOWN / CALENDAR NOTICE]",
                        ),
                    }
                )
                continue
            # Format any overlapping institutional survey or 30-day cooldown violations as a bulleted comment.
            conflicts = res.get("conflicts") or []
            if conflicts and isinstance(conflicts, list):
                # Convert raw conflict records into readable (type, event + window) pairs.
                conflict_details = [
                    (
                        str(c.get("conflict_type") or "Calendar overlap").replace("_", " ").title(),
                        f"{c.get('event_name')} ({c.get('window')})",
                    )
                    # Skip non-dict rows defensively when iterating conflict records.
                    for c in conflicts
                    if isinstance(c, dict)
                ]
                # Queue a single consolidated cooldown notice for Frappe Desk posting.
                comments_to_post.append(
                    {
                        # Attach bulleted conflict list to the open survey ticket.
                        "ticket_name": tname,
                        "comment_type": "Comment",
                        # Render TipTap HTML conflict brief with calm deliverable and policy link.
                        "content": render_ticket_brief_html(
                            summary=(
                                f"The proposed {inst_code} survey window ({s_date} to {e_date}) overlaps with an "
                                "existing campus event or 30-day student survey cooldown period."
                            ),
                            # State required steward/requester decision on alternate dates or exemption.
                            deliverable=(
                                "Confirm revised launch dates or note whether an institutional exemption is requested "
                                "for Registrar and IR review."
                            ),
                            # Attach conflict list, survey policy link, and quiet reference marker.
                            details=conflict_details,
                            links=(
                                (
                                    "Survey Governance & Cooldown Policy",
                                    resolve_service_url("cookbook", "/cookbook/governance/survey-governance-and-cooldown/", context="ticket"),
                                ),
                            ),
                            # Quiet idempotency reference marker prevents duplicate cooldown comments.
                            closing="Reference: [SURVEY COOLDOWN / CALENDAR NOTICE]",
                        ),
                    }
                )

    # Return all queued FERPA and survey-cooldown comments for posting.
    return comments_to_post


@sensor(minimum_interval_seconds=300)
def frappe_intake_governance_sensor(context: SensorEvaluationContext) -> SkipReason:
    """Screen open Frappe HD Tickets for FERPA intake risk and 30-day survey cooldown conflicts.

    Args:
        context: Dagster sensor evaluation context.

    Returns:
        ``SkipReason`` summarizing how many governance notice comments were posted.
    """
    # Authenticate with Frappe Desk REST API and fetch active unresolved tickets for screening.
    frappe_url = os.getenv("FRAPPE_URL", "http://127.0.0.1:8089").rstrip("/")
    try:
        # Open authenticated `SharedFrappeClient` and list open tickets with survey custom fields.
        client = _open_frappe_client(frappe_url, timeout=10)
        tickets = client.list_resource(
            "HD Ticket",
            fields=[
                # Project standard intake metadata alongside Campus Survey custom fields.
                "name",
                "subject",
                "description",
                "status",
                # Include ticket category and custom IRB/cooldown window date fields.
                "ticket_type",
                "custom_instrument_code",
                "custom_proposed_start_date",
                "custom_proposed_end_date",
            ],
            # Exclude closed/resolved tickets and bound page size cleanly.
            filters=[["status", "not in", ["Resolved", "Closed"]]],
            limit_page_length=200,
        )
    except (requests.RequestException, ValueError) as exc:
        return SkipReason(f"Frappe unreachable for intake governance screening ({exc}).")

    # Exit early when no open tickets need FERPA or survey cooldown screening.
    if not tickets:
        return SkipReason("No open HD Tickets requiring intake governance screening.")

    # Gather attached filenames and prior comments per open ticket for idempotent evaluation.
    attachments_by_ticket: dict[str, list[str]] = {}
    comments_by_ticket: dict[str, list[str]] = {}
    for t in tickets:
        # Skip malformed ticket rows missing a primary `name` key.
        tname = str(t.get("name") or "")
        if not tname:
            continue
        # Query Frappe File & Comment doctypes per ticket, skipping transient network hiccups gracefully.
        try:
            files = client.list_resource(
                "File",
                fields=["file_name"],
                filters=[["attached_to_doctype", "=", "HD Ticket"], ["attached_to_name", "=", tname]],
            )
            # Extract non-empty attached filenames for bulk-CSV FERPA screening.
            attachments_by_ticket[tname] = [str(r.get("file_name") or "") for r in files if r.get("file_name")]
            # Fetch existing ticket comments so governance notices post idempotently once.
            comments = client.list_resource(
                "Comment",
                fields=["content"],
                filters=[["reference_doctype", "=", "HD Ticket"], ["reference_name", "=", tname]],
            )
            # Store existing comment bodies keyed by ticket ID.
            comments_by_ticket[tname] = [str(r.get("content") or "") for r in comments if r.get("content")]
        except requests.RequestException:
            continue

    # Run pure-Python intake governance evaluator across collected tickets, attachments, and comments.
    to_post = evaluate_intake_governance(
        tickets,
        attachments_by_ticket=attachments_by_ticket,
        # Supply prior comments and DuckDB lakehouse path for idempotency & cooldown lookup.
        existing_comments_by_ticket=comments_by_ticket,
        duckdb_path=_duckdb_path(),
    )
    # Exit early when all open tickets pass FERPA & survey cooldown checks.
    if not to_post:
        return SkipReason("All open HD Tickets cleared FERPA & survey cooldown intake screening.")

    # Post each generated governance notice comment back to its Frappe HD Ticket.
    posted = 0
    for item in to_post:
        try:
            # Attach comment via shared `SharedFrappeClient.add_comment` and count successes.
            client.add_comment("HD Ticket", item["ticket_name"], item["content"])
            posted += 1
        except requests.RequestException:
            continue
    # Return Dagster sensor summary indicating total governance comments posted.
    return SkipReason(f"Posted {posted} Frappe intake governance notice comment(s).")


@asset(
    group_name="retention_and_archival",
    description="Daily 7-day Kanban sweep moving untouched Closed Frappe tickets to warm Archived status.",
)
def daily_kanban_archive_sweep(context: AssetExecutionContext) -> dict[str, Any]:
    """Sweep ``Closed`` Frappe tickets untouched >= 7 days to warm ``Archived`` status.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Summary dictionary with swept and eligible ticket counts.
    """
    # Load declarative retention policy and exit cleanly if Frappe is disabled.
    from scripts.retention_engine import load_retention_policy, sweep_closed_tickets_to_archived

    policy = load_retention_policy()
    frappe_url = os.getenv("FRAPPE_URL", "").strip().rstrip("/")
    # Skip live Frappe REST calls when FRAPPE_URL is unset (dry-run mode).
    if not frappe_url:
        context.log.info("FRAPPE_URL unset; returning dry-run empty Kanban sweep summary.")
        return {"swept_count": 0, "eligible_count": 0, "dry_run": True}

    # Resolve shared Frappe HTTP client and authenticate with runtime credentials.
    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    from frappe_client import SharedFrappeClient, resolve_frappe_secret

    # Initialize authenticated Frappe REST session for reading and updating HD Tickets.
    client = SharedFrappeClient(
        frappe_url,
        os.getenv("FRAPPE_USER", "Administrator"),
        # Resolve Frappe password from secret files or environment with dev fallback.
        resolve_frappe_secret("FRAPPE_PASSWORD", "admin"),
        timeout=15,
    )
    # Fetch all Closed tickets with close/resolution timestamps for 7-day age checks.
    rows = client.list_resource(
        "HD Ticket",
        fields=["name", "subject", "status", "modified", "resolution_date", "custom_closed_at"],
        # Restrict query strictly to Closed tickets eligible for 7-day sweep.
        filters=[["status", "=", "Closed"]],
        limit_page_length=500,
    )
    # Transition untouched tickets to warm Archived while preserving the 5 Kanban columns.
    summary = sweep_closed_tickets_to_archived(
        rows,
        # Apply status=Archived patch via Frappe REST API for each eligible ticket.
        update_ticket_status=lambda tid, patch: client.session.put(
            f"{client.base_url}/api/resource/HD Ticket/{tid}",
            # Transmit status transition payload with a 15-second HTTP timeout.
            json=patch,
            timeout=15,
        ).raise_for_status(),
        # Honor configured kanban_sweep_after_days from retention_policy.json.
        policy=policy,
    )
    context.log.info(f"Daily Kanban sweep moved {summary['swept_count']} ticket(s) to Archived.")
    return summary


@asset(
    group_name="retention_and_archival",
    description="365-day Frappe warm Archive -> lossless DuckDB/Parquet SQL + MinIO WORM archive.",
)
def frappe_sql_archive_sweep(context: AssetExecutionContext) -> dict[str, Any]:
    """Sweep ``Archived`` Frappe tickets older than 365 days into ``archive_itsm.*``.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Summary dictionary with archived ticket counts and SHA-256 parity status.
    """
    # Load retention engine helpers and skip gracefully when Frappe is unconfigured.
    from scripts.retention_engine import (
        archive_warm_tickets_to_sql,
        build_minio_worm_uploader,
        load_retention_policy,
    )

    # Return an empty verified summary when FRAPPE_URL is not configured.
    policy = load_retention_policy()
    frappe_url = os.getenv("FRAPPE_URL", "").strip().rstrip("/")
    if not frappe_url:
        return {"archived_ticket_count": 0, "parity_verified": True}

    # Import shared Frappe client for authenticated warm-archive queries.
    ticketing_dir = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
    if ticketing_dir not in sys.path:
        sys.path.insert(0, ticketing_dir)
    from frappe_client import SharedFrappeClient, resolve_frappe_secret

    # Authenticate against Frappe REST API using resolved secret credentials.
    client = SharedFrappeClient(
        frappe_url,
        os.getenv("FRAPPE_USER", "Administrator"),
        # Resolve Frappe password from secret files or environment with dev fallback.
        resolve_frappe_secret("FRAPPE_PASSWORD", "admin"),
        timeout=15,
    )
    # Fetch warm Archived tickets with full flow, effort, and retention metadata.
    rows = client.list_resource(
        "HD Ticket",
        fields=[
            # Core Frappe ticket identity, status, priority, and queue fields.
            "name",
            "subject",
            "status",
            "ticket_type",
            # Priority, steward team, and lifecycle timestamps for SLA flow metrics.
            "priority",
            "agent_group",
            "creation",
            "first_responded_on",
            # Resolution, hold duration, SLA fulfillment, and user tag fields.
            "resolution_date",
            "total_hold_time",
            "agreement_status",
            "_user_tags",
            # Custom Projects, capacity sizing, and academic term linkage fields.
            "custom_closed_at",
            "custom_term_code",
            "custom_epic_id",
            "custom_effort_band",
            # Custom work category, statutory retention class, Legal Hold, and SQL archive stamps.
            "custom_work_category",
            "custom_retention_class",
            "custom_retain_until_fy",
            # Capture Legal Hold and prior SQL archive stamp to ensure idempotent archival.
            "custom_legal_hold",
            "custom_archived_to_sql_at",
        ],
        # Query only warm Archived tickets (never active Kanban tickets).
        filters=[["status", "=", "Archived"]],
        limit_page_length=500,
    )
    # Export aged tickets to DuckDB/Parquet + MinIO WORM and stamp Frappe only after SHA-256 parity.
    summary = archive_warm_tickets_to_sql(
        rows,
        policy=policy,
        upload_worm_fn=build_minio_worm_uploader(policy.itsm_archive_bucket),
        # Record SQL archive UTC timestamp back on each verified Frappe ticket.
        stamp_frappe_fn=lambda tid, ts: client.session.put(
            f"{client.base_url}/api/resource/HD Ticket/{tid}",
            # Convert ISO-8601 UTC timestamp to MariaDB/Frappe Datetime format.
            json={"custom_archived_to_sql_at": ts[:19].replace("T", " ")},
            timeout=15,
        ).raise_for_status(),
    )
    # Emit Dagster execution metric log and return archive summary.
    context.log.info(f"Archived {summary['archived_ticket_count']} warm ticket(s) to archive_itsm.*.")
    return summary


@asset(
    group_name="retention_and_archival",
    description="Annual FY-close Statutory Retention & Defensible Disposition Review Manifest (`report_only` default).",
)
def annual_retention_disposition_review(context: AssetExecutionContext) -> dict[str, Any]:
    """Generate annual FY-close Disposition Review Manifest honoring Legal Holds and GLBA.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Serialized ``DispositionReviewManifest`` dictionary.
    """
    # Load declarative retention policy and inspect the cold ITSM SQL archive if present.
    from scripts.retention_engine import (
        DEFAULT_ITSM_ARCHIVE_DB,
        evaluate_disposition_manifest,
        load_retention_policy,
    )

    # Start with an empty candidate list if the cold archive DuckDB has not been created yet.
    policy = load_retention_policy()
    records: list[dict[str, Any]] = []
    if DEFAULT_ITSM_ARCHIVE_DB.is_file():
        # Open the cold archive read-only and extract statutory evaluation attributes.
        con = duckdb.connect(str(DEFAULT_ITSM_ARCHIVE_DB), read_only=True)
        try:
            rows = con.execute(
                "SELECT ticket_id, retention_class, closed_at, academic_term, owner_office, legal_hold FROM archive_itsm.tickets"
            ).fetchall()
            # Map each cold archived ticket into the canonical disposition candidate dict.
            for tid, rcls, closed_at, term_c, office, lhold in rows:
                records.append(
                    {
                        "record_id": f"ticket:{tid}",
                        "record_class": str(rcls or "general_helpdesk_tickets"),
                        # Preserve close date, term, office, and per-record Legal Hold flag.
                        "anchor_date": str(closed_at or "")[:10],
                        "term_code": str(term_c or ""),
                        "owner_office": str(office or ""),
                        "legal_hold": bool(lhold),
                    }
                )
        finally:
            # Always release read-only DuckDB file lock after scanning archive rows.
            con.close()
    # Evaluate statutory retention floors, Legal Holds, and archival appraisal candidates.
    manifest = evaluate_disposition_manifest(records, policy=policy)
    out_dir = REPO_ROOT / "data" / "audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    # Persist immutable Disposition Review Manifest JSON for dual-control counsel review.
    out_path = out_dir / f"disposition_review_{manifest.as_of_date}.json"
    out_path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
    # Log disposition counts and policy mode for Dagster run visibility.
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

# Register all Dagster assets, jobs, schedules, sensors, and dbt CLI resource.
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
