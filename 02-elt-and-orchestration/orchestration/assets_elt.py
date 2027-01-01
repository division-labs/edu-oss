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
    """Map dbt Bronze sources onto `sis_and_external_bronze` or `public_enrichment_bronze` so dbt never races upstream loads."""

    def get_asset_key(self, dbt_resource_props: dict[str, object]) -> AssetKey:
        if dbt_resource_props.get("resource_type") == "source":
            if dbt_resource_props.get("source_name") == "raw_public":
                return AssetKey("public_enrichment_bronze")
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


@asset(
    group_name="gold_distribution",
    deps=[university_analytics_dbt_assets],
)
def gold_marts_to_minio_parquet(context: AssetExecutionContext) -> str:
    """Export materialized Gold marts from DuckDB to MinIO lakehouse-gold as Zstd Parquet."""
    import io

    import pyarrow.parquet as pq

    from eduoss.core.secrets import get_minio_client

    duckdb_path = _duckdb_path()
    available_gold = _existing_gold_tables(duckdb_path)
    client = get_minio_client("gold-writer")
    bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)

    exported = 0
    con = connect_duckdb(duckdb_path, read_only=True)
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
    from superset.duckdb_snapshots import (
        build_analyst_duckdb_snapshot,
        build_bi_duckdb_snapshot,
        materialize_workspace_sql_exports,
    )

    build_bi_duckdb_snapshot()
    context.log.info("Refreshed data/bi/university_lakehouse_bi.duckdb for Superset.")
    analyst_exported = build_analyst_duckdb_snapshot()
    context.log.info(
        f"Refreshed data/analyst/university_lakehouse_analyst.duckdb ({len(analyst_exported)} unit-record tables)."
    )
    parquet_exports = materialize_workspace_sql_exports()
    if parquet_exports:
        context.log.info(
            f"Materialized {len(parquet_exports)} pseudonymized Parquet assessment extracts to data/exports/ml/."
        )

    stamp_path = REPO_ROOT / "data" / "bi" / ".snapshot_refreshed_at"
    stamp_path.write_text(datetime.now(UTC).isoformat() + "\n", encoding="utf-8")

    try:
        from eduoss.governance.statutory_vault import build_platform_status_from_lakehouse, write_platform_status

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

    superset_url = resolve_internal_service_url("superset")
    try:
        health = get_http_session().get(f"{superset_url}/health", timeout=3)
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
    om_url = resolve_internal_service_url("openmetadata_api")
    try:
        health = get_http_session().get(f"{om_url}/system/version", timeout=5)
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
    from eduoss.core.secrets import get_minio_client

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
        from eduoss.governance.statutory_vault import (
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
    from eduoss.governance.compliance_audit import generate_compliance_report
    from eduoss.core.secrets import get_minio_client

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


@asset(
    group_name="statutory_reporting",
    deps=[university_analytics_dbt_assets, ml_gateway_dfw_scoring],
)
def program_review_packets(context: AssetExecutionContext) -> str:
    """Render reproducible per-department Academic Program Review HTML/PDF packets and manifest."""
    from eduoss.governance.program_review import generate_program_review_packets
    from eduoss.core.secrets import get_minio_client

    output_dir = Path(os.getenv("EDUOSS_PROGRAM_REVIEW_DIR", str(REPO_ROOT / "data" / "program_reviews")))
    mlflow_summary_env = os.getenv("EDUOSS_MLFLOW_SUMMARY_JSON", "").strip()
    mlflow_summary_path = Path(mlflow_summary_env) if mlflow_summary_env else None
    html_only = os.getenv("EDUOSS_PROGRAM_REVIEW_HTML_ONLY", "false").lower() == "true"

    manifest_path = generate_program_review_packets(
        _duckdb_path(),
        output_dir,
        mlflow_summary_path=mlflow_summary_path,
        html_only=html_only,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    packet_count = int(manifest.get("packet_count", 0))
    context.log.info(
        f"Rendered {packet_count} Academic Program Review packets (pdf={manifest.get('pdf_rendered')}) -> {manifest_path}"
    )

    try:
        from minio.error import S3Error

        client = get_minio_client("gold-writer")
        bucket = os.getenv("MINIO_BUCKET_GOLD", "lakehouse-gold")
        if client.bucket_exists(bucket):
            client.fput_object(bucket, f"compliance/program_reviews/{manifest_path.name}", str(manifest_path))
            for item in manifest.get("packets", []):
                for key in ("html_file", "pdf_file"):
                    rel = item.get(key)
                    if not rel:
                        continue
                    local_file = output_dir / str(rel)
                    if local_file.is_file():
                        client.fput_object(bucket, f"compliance/program_reviews/{rel}", str(local_file))
    except (S3Error, OSError, ConnectionError, TimeoutError, ValueError, RuntimeError) as exc:
        context.log.warning(f"MinIO archival of program review packets skipped ({exc}).")
    return f"program_reviews_rendered:{packet_count}"
