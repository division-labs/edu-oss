"""Core Bronze-to-Gold ELT, ML scoring, BI snapshot, OpenMetadata, and statutory reporting Dagster assets."""

import json
import os
import runpy
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import requests
from dagster import AssetExecutionContext, AssetKey, asset
from dagster_dbt import DagsterDbtTranslator, DagsterDbtTranslatorSettings, DbtCliResource, dbt_assets

from orchestration.context import REPO_ROOT, _duckdb_path, _existing_gold_tables, dbt_project
from eduoss.core.clients import connect_duckdb, get_http_session
from eduoss.core.urls import resolve_internal_service_url
from eduoss.core.secrets import get_secret


@asset(group_name="bronze_ingestion")
def sis_and_external_bronze(context: AssetExecutionContext) -> str:
    """Route Bronze ingestion across reference extractors and campus connectors.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Serialized asset result identifier from the active connector route.
    """
    from ingestion.connectors.router import load_connector_config, route_bronze_ingestion

    # Load active connector configuration and dispatch Bronze extraction/loading.
    cfg = load_connector_config()
    result = route_bronze_ingestion(cfg, logger=context.log)
    # Log resolved schema, source mode, ERP adapter, and ingestion tier summary.
    context.log.info(
        f"Loaded Bronze schema '{result.raw_schema}' "
        # Record active mode, ERP adapter, ingestion target, and tier for run observability.
        f"(mode={result.source_mode}, erp={result.source_erp}, "
        f"target={result.ingestion_target}, tier={result.ingestion_tier})."
    )
    return result.as_asset_value()


class _EduOssDbtTranslator(DagsterDbtTranslator):
    """Map dbt Bronze sources onto `sis_and_external_bronze` or `public_enrichment_bronze` so dbt never races upstream loads."""

    def get_asset_key(self, dbt_resource_props: dict[str, object]) -> AssetKey:
        """Resolve a dbt resource node to its Dagster ``AssetKey``.

        Args:
            dbt_resource_props: Parsed dbt manifest properties for one resource.

        Returns:
            Corresponding Dagster ``AssetKey`` routing Bronze sources to upstream
            ingestion assets.
        """
        # Route dbt sources to public_enrichment_bronze or sis_and_external_bronze.
        if dbt_resource_props.get("resource_type") == "source":
            if dbt_resource_props.get("source_name") == "raw_public":
                return AssetKey("public_enrichment_bronze")
            # Default remaining Bronze sources to sis_and_external_bronze.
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
    """Stream dbt Core materializations after validating Bronze schema contracts.

    Args:
        context: Dagster asset execution context.
        dbt: Configured ``DbtCliResource`` runner.

    Yields:
        Dagster events streamed from the ``dbt build`` execution.
    """
    from ingestion.bronze_contract_gate import validate_bronze_schema_contract
    from ingestion.connectors.router import build_dbt_cli_args, load_connector_config

    # Enforce Bronze schema contract parity before invoking dbt Core models.
    cfg = load_connector_config()
    report = validate_bronze_schema_contract(cfg)
    # Log validated table and column counts prior to running dbt.
    context.log.info(
        f"Bronze schema contract gate passed ({report.checked_tables} tables, "
        f"{report.checked_columns} columns)."
    )
    # Build tier-scoped dbt CLI arguments and stream execution events.
    cli_args = build_dbt_cli_args(cfg)
    yield from dbt.cli(cli_args, context=context).stream()


@asset(
    group_name="gold_distribution",
    deps=[university_analytics_dbt_assets],
)
def gold_marts_to_minio_parquet(context: AssetExecutionContext) -> str:
    """Export materialized Gold marts from DuckDB to MinIO as Zstd Parquet.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Completion marker string ``"gold_exported"``.
    """
    import io

    import pyarrow.parquet as pq

    from eduoss.core.secrets import get_minio_client

    # Discover materialized Gold tables and initialize MinIO destination bucket.
    duckdb_path = _duckdb_path()
    available_gold = _existing_gold_tables(duckdb_path)
    # Connect to MinIO with gold-writer credentials and ensure bucket exists.
    client = get_minio_client("gold-writer")
    bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)

    # Open DuckDB read-only and stream each Gold mart into MinIO as Zstd Parquet.
    exported = 0
    con = connect_duckdb(duckdb_path, read_only=True)
    try:
        # Iterate sorted Gold marts so export ordering is deterministic.
        for mart in sorted(available_gold):
            # Serialize each Gold mart into an in-memory Zstd-compressed Parquet buffer.
            table = con.sql(f'SELECT * FROM main_gold."{mart}"').to_arrow_table()
            buf = io.BytesIO()
            # Write Arrow table with Zstd compression into buffer.
            pq.write_table(table, buf, compression="zstd")
            # Capture byte length and rewind buffer for MinIO streaming upload.
            data = buf.getvalue()
            buf.seek(0)
            # Upload Parquet bytes to the lakehouse-gold MinIO bucket.
            client.put_object(
                bucket,
                # Target marts/<mart>.parquet inside lakehouse-gold bucket.
                f"marts/{mart}.parquet",
                buf,
                # Provide exact stream byte size and binary content type.
                length=len(data),
                content_type="application/octet-stream",
            )
            exported += 1
            # Log exported table row count and MinIO destination URI.
            context.log.info(f"Exported main_gold.{mart} ({table.num_rows} rows) -> s3://{bucket}/marts/{mart}.parquet")
    finally:
        # Always close read-only DuckDB connection and log exported mart total.
        con.close()
    context.log.info(f"Exported {exported} materialized Gold marts to s3://{bucket}/marts/.")
    return "gold_exported"


@asset(
    group_name="ml_scoring",
    deps=[university_analytics_dbt_assets],
)
def ml_gateway_dfw_scoring(context: AssetExecutionContext) -> str:
    """Train/score L2-isolated XGBoost DFW bottleneck risk model with SHAP.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Run status string indicating skipped or completed scoring ``run_id``.
    """
    # Skip scoring cleanly when Tier 2 prerequisite mart is absent in active tier.
    duckdb_path = _duckdb_path()
    if "mart_course_bottlenecks" not in _existing_gold_tables(duckdb_path):
        context.log.info("Skipping ML gateway DFW scoring (main_gold.mart_course_bottlenecks not materialized in active tier).")
        return "ml_skipped:missing_tier2_mart"

    # Execute the standalone XGBoost DFW pipeline and persist DuckDB/MinIO/MLflow outputs.
    script = REPO_ROOT / "04-bi-and-analytics" / "ml" / "gateway_dfw_xgboost.py"
    mod = runpy.run_path(str(script))
    # Invoke run_gateway_dfw_pipeline with DuckDB and MinIO persistence enabled.
    metrics = mod["run_gateway_dfw_pipeline"](
        duckdb_path=duckdb_path,
        write_to_duckdb=True,
        upload_to_minio=True,
    )
    # Log evaluation metrics, fairness parity, and artifact publication flags.
    context.log.info(
        f"XGBoost DFW scoring run={metrics.run_id} rows={metrics.row_count} "
        # Report ROC-AUC, Brier calibration, Fairlearn parity diff, and artifact sink flags.
        f"roc_auc={metrics.roc_auc} brier={metrics.brier_score} "
        f"dp_diff={metrics.demographic_parity_diff} mlflow={metrics.mlflow_logged} minio={metrics.minio_logged}"
    )
    return f"ml_scored:{metrics.run_id}"


@asset(
    group_name="bi_serving",
    deps=[university_analytics_dbt_assets, ml_gateway_dfw_scoring],
)
def bi_duckdb_snapshot(context: AssetExecutionContext) -> str:
    """Refresh read-only DuckDB BI snapshot and warm Superset Redis cache.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Completion marker string ``"bi_snapshot_refreshed"``.
    """
    # Add BI analytics directory so Superset snapshot builders are importable.
    bi_root = str(REPO_ROOT / "04-bi-and-analytics")
    if bi_root not in sys.path:
        sys.path.insert(0, bi_root)
    from superset.client import SupersetClient
    # Import BI, Analyst, and workspace ML Parquet snapshot builders.
    from superset.duckdb_snapshots import (
        build_analyst_duckdb_snapshot,
        build_bi_duckdb_snapshot,
        materialize_workspace_sql_exports,
    )

    # Atomically rebuild read-only BI and Analyst DuckDB snapshots plus ML Parquet exports.
    build_bi_duckdb_snapshot()
    context.log.info("Refreshed data/bi/university_lakehouse_bi.duckdb for Superset.")
    analyst_exported = build_analyst_duckdb_snapshot()
    # Log unit-record analyst snapshot count and materialize pseudonymized Parquet exports.
    context.log.info(
        f"Refreshed data/analyst/university_lakehouse_analyst.duckdb ({len(analyst_exported)} unit-record tables)."
    )
    parquet_exports = materialize_workspace_sql_exports()
    if parquet_exports:
        # Log count of exported ML assessment Parquet files when present.
        context.log.info(
            f"Materialized {len(parquet_exports)} pseudonymized Parquet assessment extracts to data/exports/ml/."
        )

    # Record UTC refresh timestamp marker for Portal freshness indicators.
    stamp_path = REPO_ROOT / "data" / "bi" / ".snapshot_refreshed_at"
    stamp_path.write_text(datetime.now(UTC).isoformat() + "\n", encoding="utf-8")

    try:
        from eduoss.governance.statutory_vault import build_platform_status_from_lakehouse, write_platform_status

        # Update platform status JSON used by the Portal header and campus clock.
        status_summary = build_platform_status_from_lakehouse(_duckdb_path())
        status_file = write_platform_status(status_summary)
        # Log quiet platform status summary line for operator visibility.
        context.log.info(f"Updated quiet platform status -> {status_file.name} ({status_summary.format_quiet_line()})")
    except (OSError, ValueError, RuntimeError) as exc:
        context.log.warning(f"Quiet platform status update skipped ({exc}).")

    # Optionally invoke external Tabularis DuckDB mirror sync script when configured.
    sync_hook = os.getenv("EDUOSS_TABULARIS_SYNC_SCRIPT", "").strip()
    if sync_hook and Path(sync_hook).is_file():
        import subprocess

        # Run external mirror sync script with a 30-second safeguard timeout.
        try:
            subprocess.run([sync_hook], check=True, timeout=30)
            context.log.info(f"Synced Tabularis DuckDB mirrors via {sync_hook}.")
        except (OSError, subprocess.SubprocessError) as exc:
            context.log.warning(f"Tabularis mirror sync hook skipped ({exc}).")

    # Probe Superset health and pre-warm chart data endpoints in Redis if online.
    superset_url = resolve_internal_service_url("superset")
    try:
        health = get_http_session().get(f"{superset_url}/health", timeout=3)
        if health.ok:
            # Authenticate and request up to 50 chart definitions to warm query cache.
            client = SupersetClient(
                superset_url,
                os.getenv("SUPERSET_USER", "admin"),
                # Fetch Superset password through shared runtime_secrets helper.
                get_secret("SUPERSET_PASSWORD", "admin"),
            )
            charts = client.session.get(f"{superset_url}/api/v1/chart/?q=(page_size:50)", timeout=10).json().get("result", [])
            warmed = 0
            # Trigger chart data evaluation for each chart and count successes.
            for ch in charts:
                r = client.session.get(f"{superset_url}/api/v1/chart/{ch['id']}/data/", timeout=15)
                if r.ok:
                    warmed += 1
            # Log count of warmed charts or skip cleanly if Superset is unreachable.
            context.log.info(f"Warmed Superset Redis cache for {warmed} charts.")
    except requests.RequestException as exc:
        context.log.warning(f"Superset cache warming skipped ({exc}).")
    return "bi_snapshot_refreshed"


@asset(
    group_name="data_governance",
    deps=[university_analytics_dbt_assets, ml_gateway_dfw_scoring, bi_duckdb_snapshot],
)
def openmetadata_governance_sync(context: AssetExecutionContext) -> str:
    """Sync dbt manifest, lineage, dashboards, and test results to OpenMetadata.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Sync status string (``"openmetadata_synced"`` or ``"openmetadata_skipped"``).
    """
    # Check OpenMetadata API reachability; skip or raise depending on OM_STRICT_SYNC.
    om_url = resolve_internal_service_url("openmetadata_api")
    try:
        health = get_http_session().get(f"{om_url}/system/version", timeout=5)
        health.raise_for_status()
    # Handle unreachable OpenMetadata gracefully unless OM_STRICT_SYNC is enabled.
    except requests.RequestException as exc:
        if os.getenv("OM_STRICT_SYNC", "false").lower() == "true":
            raise RuntimeError(f"OpenMetadata unreachable at {om_url}: {exc}") from exc
        # Log warning and return skipped marker when OpenMetadata is offline.
        context.log.warning(f"OpenMetadata unreachable at {om_url}; skipping sync ({exc}).")
        return "openmetadata_skipped"

    # Run the OpenMetadata governance loader entrypoint and log completion.
    script = REPO_ROOT / "03-data-governance" / "scripts" / "load_openmetadata_governance.py"
    mod = runpy.run_path(str(script))
    mod["main"]()
    # Confirm sync completion in Dagster logs.
    context.log.info("Synced lineage, Superset dashboards, dbt test results, and APIs to OpenMetadata.")
    return "openmetadata_synced"


@asset(
    group_name="statutory_reporting",
    deps=[university_analytics_dbt_assets],
)
def phase6_statutory_and_sem_exports(context: AssetExecutionContext) -> str:
    """Generate State SLDS, SEM forecast, NSC ST3, and Evidence exports to MinIO.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Summary marker string containing the count of archived export artifacts.
    """
    from eduoss.core.secrets import get_minio_client

    # Inspect materialized Gold marts to determine which statutory packages can run.
    available_gold = _existing_gold_tables(_duckdb_path())
    artifacts: list[Path] = []

    if "mart_ipeds_dcs_key_value_upload" in available_gold:
        # Generate IPEDS DCS and national survey packages and collect artifact paths.
        pkg_mod = runpy.run_path(
            str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "exports" / "export_reporting_packages.py")
        )
        pkg_manifest_path = Path(pkg_mod["export_all_reporting_packages"](duckdb_path=_duckdb_path()))
        # Parse generated package manifest JSON to discover individual CSV/TXT artifacts.
        pkg_manifest = json.loads(pkg_manifest_path.read_text(encoding="utf-8"))
        for item in pkg_manifest.get("artifacts", []):
            # Resolve relative artifact filenames adjacent to the package manifest.
            fname = str(item.get("file") or "").strip()
            if fname:
                cand = pkg_manifest_path.parent / fname
                # Append existing artifact path to compliance upload queue.
                if cand.is_file():
                    artifacts.append(cand)
        artifacts.append(pkg_manifest_path)
    else:
        context.log.info("Skipping IPEDS DCS / national survey package export (mart_ipeds_dcs_key_value_upload absent).")

    # Generate pipe-delimited State SLDS submission when census control totals exist.
    if "mart_census_control_totals" in available_gold:
        slds_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "state_slds" / "state_slds_export.py"))
        # Append generated SLDS export path to compliance upload queue.
        artifacts.append(slds_mod["export_slds_pipe_delimited"]())
    else:
        context.log.info("Skipping State SLDS export (mart_census_control_totals absent).")

    if "mart_ipeds_retention" in available_gold and "mart_ipeds_gr_om_outcomes" in available_gold:
        # Run Tier 2/3 SEM cohort forecast, NSC StudentTracker exchange, and accreditation matrix.
        sem_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "sem_forecast" / "sem_cohort_forecast.py"))
        nsc_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "nsc" / "nsc_studenttracker_exchange.py"))
        # Load accreditation matrix renderer and execute SEM/NSC/accreditation generators.
        acc_mod = runpy.run_path(str(REPO_ROOT / "06-federal-reporting-accreditation-plan" / "dbt_marts" / "render_accreditation_matrix.py"))
        artifacts.append(sem_mod["main"]())
        # Append NSC request/return validation files and render accreditation evidence.
        artifacts.append(nsc_mod["generate_nsc_request_file"]())
        artifacts.append(nsc_mod["validate_nsc_return_file"]())
        acc_mod["main"]()
    else:
        context.log.info("Skipping Tier 2/3 SEM, NSC & Accreditation exports (prerequisite marts not materialized).")

    # Archive every generated compliance artifact to the MinIO Gold compliance prefix.
    client = get_minio_client("gold-writer")
    bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
    # Upload each compliance export artifact to MinIO.
    for fpath in artifacts:
        client.fput_object(bucket, f"compliance/{fpath.name}", str(fpath))
        context.log.info(f"Archived {fpath.name} -> s3://{bucket}/compliance/{fpath.name}")

    from orchestration.metadata_drift_profiler import main as run_metadata_drift_profiler

    # Run and archive the metadata drift profiler report alongside compliance artifacts.
    drift_path = run_metadata_drift_profiler()
    client.fput_object(bucket, f"compliance/{drift_path.name}", str(drift_path))
    # Log archived drift report location before assembling statutory vault.
    context.log.info(f"Archived {drift_path.name} -> s3://{bucket}/compliance/{drift_path.name}")

    if artifacts:
        from eduoss.governance.statutory_vault import (
            # Import statutory vault publisher and Portal status persistence helpers.
            build_platform_status_from_lakehouse,
            publish_statutory_filing_vault,
            write_platform_status,
        )

        # Publish immutable statutory filing vault bundle and refresh platform status.
        status_summary = build_platform_status_from_lakehouse(_duckdb_path())
        term_code = os.getenv("EDUOSS_STATUTORY_TERM_CODE", "").strip() or status_summary.active_term_code or "current"
        cycle = os.getenv("EDUOSS_STATUTORY_CYCLE", "ipeds-statutory").strip() or "ipeds-statutory"
        # Upload filing artifacts and manifest into the statutory vault bucket.
        vault_result = publish_statutory_filing_vault(
            cycle=cycle,
            term_code=term_code,
            artifact_paths=artifacts,
            # Stamp snapshot version and MinIO console links into the vault manifest.
            snapshot_version=status_summary.snapshot_version,
            bucket=os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings"),
            minio_client=client,
            minio_public_url=os.getenv("MINIO_CONSOLE_URL", "/storage"),
        )
        # Persist updated quiet platform status summary after vault publication.
        write_platform_status(status_summary)
        # Log statutory vault prefix, artifact count, and reconciliation status.
        context.log.info(
            f"Published statutory filing vault -> {vault_result['s3_prefix']} "
            f"({vault_result['artifact_count']} artifacts, reconciliation={vault_result['reconciliation_status']})."
        )
    return f"phase6_archived:{len(artifacts)}"


@asset(
    group_name="data_governance",
)
def quarterly_compliance_audit_report(context: AssetExecutionContext) -> str:
    """Generate quarterly FERPA, pg_roles/pgaudit, Sandbox, and EduAI audit artifacts.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Summary string containing the count of audited EduAI ledger entries.
    """
    from eduoss.governance.compliance_audit import generate_compliance_report
    from eduoss.core.secrets import get_minio_client

    # Render quarterly JSON and Markdown compliance reports on disk.
    json_path, md_path, report = generate_compliance_report()
    context.log.info(f"Generated compliance audit artifacts: {md_path.name}, {json_path.name}")
    try:
        from minio.error import S3Error

        # Best-effort upload of audit reports to the MinIO compliance/audits prefix.
        client = get_minio_client("gold-writer")
        bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
        # Upload JSON and Markdown reports when destination bucket exists.
        if client.bucket_exists(bucket):
            for fpath in (json_path, md_path):
                client.fput_object(bucket, f"compliance/audits/{fpath.name}", str(fpath))
    except (S3Error, OSError, ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        # Warn rather than fail when optional MinIO archival is unavailable.
        context.log.warning(f"MinIO archival of compliance audit skipped ({exc}).")
    # Return total EduAI audit log entries recorded in the generated report.
    eduai_summary = report.get("eduai_audit_summary")
    total_entries = eduai_summary.get("total_entries", 0) if isinstance(eduai_summary, dict) else 0
    return f"audit_generated:{total_entries}"


@asset(
    group_name="statutory_reporting",
    deps=[university_analytics_dbt_assets, ml_gateway_dfw_scoring],
)
def program_review_packets(context: AssetExecutionContext) -> str:
    """Render reproducible per-department Academic Program Review HTML/PDF packets.

    Args:
        context: Dagster asset execution context for structured logging.

    Returns:
        Summary marker string with the count of rendered department packets.
    """
    from eduoss.governance.program_review import generate_program_review_packets
    from eduoss.core.secrets import get_minio_client

    # Resolve output directory, optional MLflow summary path, and HTML-only toggle.
    output_dir = Path(os.getenv("EDUOSS_PROGRAM_REVIEW_DIR", str(REPO_ROOT / "data" / "program_reviews")))
    mlflow_summary_env = os.getenv("EDUOSS_MLFLOW_SUMMARY_JSON", "").strip()
    # Convert non-empty MLflow summary path string to Path and read HTML-only flag.
    mlflow_summary_path = Path(mlflow_summary_env) if mlflow_summary_env else None
    html_only = os.getenv("EDUOSS_PROGRAM_REVIEW_HTML_ONLY", "false").lower() == "true"

    # Generate HTML/PDF packets per department and load the resulting packet manifest.
    manifest_path = generate_program_review_packets(
        _duckdb_path(),
        output_dir,
        # Forward optional MLflow summary JSON and HTML-only rendering flag.
        mlflow_summary_path=mlflow_summary_path,
        html_only=html_only,
    )
    # Parse packet manifest JSON and log packet count and PDF status.
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    packet_count = int(manifest.get("packet_count", 0))
    # Log total rendered packets and output manifest location.
    context.log.info(
        f"Rendered {packet_count} Academic Program Review packets (pdf={manifest.get('pdf_rendered')}) -> {manifest_path}"
    )

    try:
        from minio.error import S3Error

        # Best-effort archive of manifest and rendered HTML/PDF packets to MinIO.
        client = get_minio_client("gold-writer")
        bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
        if client.bucket_exists(bucket):
            # Upload packet manifest JSON before iterating department artifacts.
            client.fput_object(bucket, f"compliance/program_reviews/{manifest_path.name}", str(manifest_path))
            for item in manifest.get("packets", []):
                # Upload each generated HTML and PDF file if present locally.
                for key in ("html_file", "pdf_file"):
                    rel = item.get(key)
                    if not rel:
                        continue
                    # Skip missing optional PDFs when html_only mode is enabled.
                    local_file = output_dir / str(rel)
                    if local_file.is_file():
                        client.fput_object(bucket, f"compliance/program_reviews/{rel}", str(local_file))
    except (S3Error, OSError, ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        # Warn rather than fail the asset when optional MinIO archival is offline.
        context.log.warning(f"MinIO archival of program review packets skipped ({exc}).")
    return f"program_reviews_rendered:{packet_count}"
