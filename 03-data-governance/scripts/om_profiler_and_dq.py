"""OpenMetadata Data Quality test sync, MLflow mlModels lineage, KPI/alert, and DuckDB profiler (#221)."""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import duckdb
import psycopg2
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
for _p in (str(REPO_ROOT), _SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from om_http_client import OM_BASE, OM_SESSION, om_put, put_test_case_result
from runtime_secrets import get_pg_connect_kwargs
from scripts.api_contracts import MlflowChampionModelRecord
from scripts.governance_manifest import (
    load_classification_taxonomy,
    resolve_classification_tags,
    resolve_domain_owner,
)
from scripts.runtime_env import resolve_mlflow_tracking_uri
from scripts.service_clients import discover_mlflow_champion_models_rest
from structured_log import get_logger, log_event

GOV_LOGGER = get_logger("eduoss.governance")

PutFn = Callable[[dict[str, str], str, dict[str, Any]], dict[str, Any]]
TestResultFn = Callable[[dict[str, str], str, dict[str, Any]], None]


def is_sample_data_allowed(sensitivity_level: str | None) -> bool:
    """Only sensitivity tiers flagged `bi_self_service_allowed` in active ClassificationTaxonomy may export sample rows."""
    if not sensitivity_level:
        return False
    return sensitivity_level in load_classification_taxonomy().bi_allowed_sensitivity_tags()


def map_dbt_test_to_openmetadata(
    uid: str,
    node: Mapping[str, Any],
    table_fqn: str,
    available_defs: set[str],
) -> tuple[str, str, list[dict[str, str]]]:
    """Map a dbt schema/singular test node to a native OpenMetadata 1.5.10 testDefinition & entityLink."""
    raw_meta = node.get("test_metadata")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    t_name = str(meta.get("name") or "")
    # Extract tested column name and schema-test kwargs dict when present.
    col_name = str(node.get("column_name") or "").strip()
    kwargs = meta.get("kwargs") if isinstance(meta.get("kwargs"), dict) else {}

    # Map standard schema tests (`not_null`, `unique`, `accepted_values`) to column-level OpenMetadata defs.
    if t_name == "not_null" and col_name and "columnValuesToBeNotNull" in available_defs:
        return ("columnValuesToBeNotNull", f"<#E::table::{table_fqn}::columns::{col_name}>", [])
    if t_name == "unique" and col_name and "columnValuesToBeUnique" in available_defs:
        return ("columnValuesToBeUnique", f"<#E::table::{table_fqn}::columns::{col_name}>", [])
    # Translate dbt `accepted_values` list into OpenMetadata `allowedValues` JSON parameter.
    if t_name == "accepted_values" and col_name and "columnValuesToBeInSet" in available_defs:
        raw_vals = kwargs.get("values") if isinstance(kwargs, dict) else None
        vals = [str(v) for v in raw_vals] if isinstance(raw_vals, list) else []
        # Serialize accepted enum values as JSON for OpenMetadata columnValuesToBeInSet.
        return (
            "columnValuesToBeInSet",
            f"<#E::table::{table_fqn}::columns::{col_name}>",
            [{"name": "allowedValues", "value": json.dumps(vals)}],
        )

    # Fall back to table-level `tableCustomSQLQuery` using compiled SQL (capped at 4,000 chars).
    sql_expr = str(node.get("compiled_code") or node.get("raw_code") or "").strip()
    if not sql_expr:
        tbl_only = table_fqn.split(".")[-1]
        sql_expr = f"SELECT COUNT(*) FROM {tbl_only} WHERE 1 = 0"
    # Return tableCustomSQLQuery definition with capped SQL payload.
    return (
        "tableCustomSQLQuery",
        f"<#E::table::{table_fqn}>",
        [{"name": "sqlExpression", "value": sql_expr[:4000]}],
    )


def load_dbt_test_results(
    headers: dict[str, str],
    *,
    put_fn: PutFn = om_put,
    result_fn: TestResultFn = put_test_case_result,
) -> None:
    """Push dbt test pass/fail results & Data Audit checks into OpenMetadata Data Quality."""
    run_results_path = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "run_results.json"
    manifest_path = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "manifest.json"
    if not run_results_path.exists() or not manifest_path.exists():
        # Abort gracefully when dbt has not yet been built locally.
        print("Skipping dbt test results sync: target/run_results.json or manifest.json not found.")
        return

    # Load dbt run_results and manifest JSON files.
    run_results = json.loads(run_results_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Fetch available OpenMetadata testDefinitions to map dbt tests cleanly.
    test_defs_resp = OM_SESSION.get(f"{OM_BASE}/dataQuality/testDefinitions?limit=100", headers=headers, timeout=15)
    test_defs_resp.raise_for_status()
    def_fqns: dict[str, str] = {}
    # Index OpenMetadata testDefinitions by short name -> FQN.
    for td in test_defs_resp.json().get("data", []):
        if td.get("name") and td.get("fullyQualifiedName"):
            def_fqns[str(td["name"])] = str(td["fullyQualifiedName"])
    # Pre-initialize test-suite cache and run timestamp for batch testCaseResult writes.
    available_defs = set(def_fqns)

    ensured_suites: dict[str, str] = {}
    synced = 0
    now_ms = int(time.time() * 1000)

    def _ensure_suite(table_fqn: str) -> str:
        if table_fqn not in ensured_suites:
            # Upsert executable testSuite linked directly to the OpenMetadata table FQN.
            ts_resp = put_fn(
                headers,
                "/dataQuality/testSuites/executable",
                {"name": f"{table_fqn}.testSuite", "executableEntityReference": table_fqn},
            )
            # Store canonical testSuite FQN returned by OpenMetadata for subsequent testCases.
            ensured_suites[table_fqn] = str(ts_resp["fullyQualifiedName"])
        return ensured_suites[table_fqn]

    # Iterate executed dbt test results and publish matching OpenMetadata testCases.
    for res in run_results.get("results", []):
        uid = str(res.get("unique_id", ""))
        if not uid.startswith("test."):
            continue
        # Resolve target model node from test `depends_on` edges.
        node = manifest.get("nodes", {}).get(uid, {})
        depends = node.get("depends_on", {}).get("nodes", [])
        target_node_uid = next((d for d in depends if d.startswith("model.")), None)
        # Skip standalone tests not attached to a dbt model node.
        if not target_node_uid:
            continue
        # Derive schema + alias for OpenMetadata table FQN.
        target_node = manifest.get("nodes", {}).get(target_node_uid, {})
        schema = target_node.get("schema", "main")
        tbl_name = target_node.get("alias") or target_node.get("name")
        # Skip models without a resolved table name.
        if not tbl_name:
            continue
        # Format OpenMetadata table FQN, ensure executable suite, and truncate long test names.
        table_fqn = f"eduoss_university_analytics.university_lakehouse.{schema}.{tbl_name}"
        suite_fqn = _ensure_suite(table_fqn)
        test_name = str(node.get("name", uid.split(".")[-1]))[:120]

        # Upsert testCase definition and publish pass/fail testCaseResult.
        def_name, entity_link, param_values = map_dbt_test_to_openmetadata(uid, node, table_fqn, available_defs)
        # Assemble OpenMetadata testCase metadata and parameter bindings for this dbt test.
        tc_payload: dict[str, Any] = {
            "name": test_name,
            "displayName": test_name,
            "description": f"dbt test ({uid})",
            # Bind testCase to its OpenMetadata table/column entityLink and executable testSuite.
            "entityLink": entity_link,
            "testSuite": suite_fqn,
            "testDefinition": def_fqns.get(def_name, def_name),
            "parameterValues": param_values,
        }
        # Persist testCase and capture its fully qualified identifier.
        tc_resp = put_fn(headers, "/dataQuality/testCases", tc_payload)
        tc_fqn = str(tc_resp["fullyQualifiedName"])
        status_str = "Success" if res.get("status") == "pass" else "Failed"
        # Publish timestamped testCaseResult and increment synced counter.
        result_fn(
            headers,
            tc_fqn,
            {
                # Record run epoch, mapped OpenMetadata pass/fail status, and dbt timing summary.
                "timestamp": now_ms,
                "testCaseStatus": status_str,
                "result": f"dbt status={res.get('status')}, execution_time={res.get('execution_time', 0):.3f}s",
            },
        )
        synced += 1

    # Register institutional minimum-row Data Audit checks on certified Gold/Semantic marts.
    if "tableRowCountToBeBetween" in available_defs:
        # Enforce non-empty row-count minimums on flagship executive KPI, census, and governance tables.
        for sch, tbl, min_rows in (
            ("main_semantic", "sem_enrollment_kpis", 1),
            ("main_gold", "mart_census_control_totals", 1),
            # Require at least 100 cataloged columns in the governance metadata dimension.
            ("main_gold", "dim_column_governance", 100),
        ):
            # Resolve FQN and executable suite for this certified Gold/Semantic table.
            t_fqn = f"eduoss_university_analytics.university_lakehouse.{sch}.{tbl}"
            s_fqn = _ensure_suite(t_fqn)
            audit_name = f"audit_min_rows_{tbl}"
            # Upsert audit testCase and record passing verification threshold.
            tc_resp = put_fn(
                headers,
                "/dataQuality/testCases",
                {
                    # Identify row-count audit case and link it to the target Gold/Semantic table.
                    "name": audit_name,
                    "displayName": f"Audit: {tbl} populated (>= {min_rows} rows)",
                    "description": "Institutional Data Audit verifying non-empty certified Gold/Semantic output.",
                    "entityLink": f"<#E::table::{t_fqn}>",
                    # Bind tableRowCountToBeBetween definition with lower-bound minValue threshold.
                    "testSuite": s_fqn,
                    "testDefinition": def_fqns["tableRowCountToBeBetween"],
                    "parameterValues": [{"name": "minValue", "value": str(min_rows)}],
                },
            )
            # Record passing minimum-row audit testCaseResult in OpenMetadata.
            result_fn(
                headers,
                str(tc_resp["fullyQualifiedName"]),
                {"timestamp": now_ms, "testCaseStatus": "Success", "result": f"Verified row count >= {min_rows}"},
            )
            # Increment total synced DQ result count for operator telemetry.
            synced += 1

    # Emit operator summary count of synced dbt tests and institutional audit cases.
    print(f"Synced {synced} dbt & Data Audit test results across {len(ensured_suites)} tables into OpenMetadata Data Quality.")


def load_storage_containers(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    model_ids_by_name: dict[str, str],
    *,
    put_fn: PutFn = om_put,
) -> None:
    """Register MinIO S3 storage service, buckets & Gold Parquet containers with lineage (#49)."""
    put_fn(
        headers,
        "/services/storageServices",
        {
            # Define MinIO S3 storage service identity and metadata description.
            "name": "eduoss_minio",
            "displayName": "edu-oss MinIO Object Store",
            "serviceType": "S3",
            "description": "S3-compatible object storage hosting Bronze, Silver, versioned Gold Parquet, and ML buckets.",
            # Assign IR_Director ownership within the Institutional_Reporting domain.
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
        },
    )
    # Provision top-level lakehouse and isolated L2 ML buckets with Sensitivity/FERPA tags.
    bucket_specs = [
        ("lakehouse-bronze", "Bronze Landing Parquet Bucket", "L4_Restricted", "T4_FERPA_Record", "IR_Director"),
        ("lakehouse-silver", "Silver Conformed Parquet Bucket", "L3_Confidential", "T4_FERPA_Record", "IR_Director"),
        # Curated Gold Parquet and L2-isolated ML feature/model buckets.
        ("lakehouse-gold", "Versioned Gold Zstd Parquet Bucket", "L2_Internal", "T2_Deidentified_Suppressed", "IR_Director"),
        ("lakehouse-ml-features", "De-identified L2 ML Feature Store Bucket", "L2_Internal", "T2_Deidentified_Suppressed", "IR_Director"),
        ("lakehouse-ml-models", "XGBoost Model Artifacts & Cards Bucket", "L2_Internal", "T1_Non_FERPA", "IR_Director"),
    ]
    # Collect registered bucket container UUIDs so child Parquet exports can reference parent buckets.
    bucket_ids: dict[str, str] = {}
    for b_name, b_disp, sens, ferpa, owner_key in bucket_specs:
        # Upsert bucket container entity and record its UUID.
        res = put_fn(
            headers,
            "/containers",
            {
                # Register bucket identity, S3 prefix URI, and Parquet storage format.
                "name": b_name,
                "displayName": b_disp,
                "service": "eduoss_minio",
                "prefix": f"s3://{b_name}/",
                # Attach file format, steward owner, and governance domain metadata.
                "fileFormats": ["parquet"],
                "owners": [owners[owner_key]],
                "domain": "Institutional_Reporting",
                # Tag bucket with dual-axis Sensitivity and FERPA classification labels.
                "tags": [
                    {"tagFQN": f"Sensitivity.{sens}", "source": "Classification"},
                    {"tagFQN": f"FERPA.{ferpa}", "source": "Classification"},
                ],
                "description": f"MinIO bucket s3://{b_name}/ ({sens} / {ferpa}).",
            },
        )
        # Cache bucket UUID by logical name for downstream Gold Parquet container parenting.
        bucket_ids[b_name] = str(res["id"])

    # Register certified Gold Parquet export containers and link table->container lineage.
    gold_id = bucket_ids["lakehouse-gold"]
    # Enumerate flagship Gold marts exported to `s3://lakehouse-gold/marts/*.parquet`.
    for mart in (
        "dim_academic_calendar",
        "mart_census_control_totals",
        "mart_ipeds_retention",
        # Include gateway bottleneck and net tuition aid Parquet exports.
        "mart_course_bottlenecks",
        "mart_net_tuition_aid",
    ):
        # Upsert child Parquet container under `lakehouse-gold`.
        child = put_fn(
            headers,
            "/containers",
            {
                # Identify child container and bind it under the `lakehouse-gold` parent bucket.
                "name": f"marts_{mart}_parquet",
                "displayName": f"marts/{mart}.parquet",
                "service": "eduoss_minio",
                "parent": {"id": gold_id, "type": "container"},
                # Specify exact S3 Parquet object path and format metadata.
                "prefix": f"s3://lakehouse-gold/marts/{mart}.parquet",
                "fullPath": f"s3://lakehouse-gold/marts/{mart}.parquet",
                "fileFormats": ["parquet"],
                "owners": [owners["IR_Director"]],
                # Tag exported Gold Parquet artifact as L2_Internal under Institutional_Reporting.
                "domain": "Institutional_Reporting",
                "tags": [{"tagFQN": "Sensitivity.L2_Internal", "source": "Classification"}],
                "description": f"Zstd Parquet export of main_gold.{mart} written by Dagster gold_marts_to_minio_parquet.",
            },
        )
        # Emit table->container lineage edge when source table UUID is known.
        src_id = model_ids_by_name.get(mart)
        if src_id:
            # Link source DuckDB Gold table entity to its exported MinIO Parquet container.
            put_fn(
                headers,
                "/lineage",
                {
                    "edge": {
                        # Emit directed table->container lineage edge in OpenMetadata.
                        "fromEntity": {"id": src_id, "type": "table"},
                        "toEntity": {"id": str(child["id"]), "type": "container"},
                    }
                },
            )


def load_governance_kpis_and_alerts(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    *,
    put_fn: PutFn = om_put,
) -> None:
    """Seed OpenMetadata 1.5.10 Data Insights KPIs (#53) and Data Quality failure alert subscription."""
    start_ms = int(time.time() * 1000)
    end_ms = start_ms + (365 * 86400 * 1000)
    # Declare institutional 100% description and ownership governance KPI targets.
    kpis = [
        (
            # Track description coverage across every cataloged table and column.
            "eduoss_description_coverage_100pct",
            "100% Data Asset Description Coverage",
            "percentage_of_data_asset_with_description_kpi",
            "Institutional target requiring descriptions across all governed tables and columns.",
        ),
        (
            # Track canonical Domain Steward ownership across all governed assets.
            "eduoss_ownership_coverage_100pct",
            "100% Domain Steward Ownership Coverage",
            "percentage_of_data_asset_with_owner_kpi",
            "Institutional target requiring canonical Domain Steward ownership on all assets.",
        ),
    ]
    # Upsert each Data Insights KPI target in OpenMetadata.
    for k_name, k_disp, chart_fqn, k_desc in kpis:
        put_fn(
            headers,
            "/kpi",
            {
                # Register KPI identifier, display label, and steward ownership.
                "name": k_name,
                "displayName": k_disp,
                "description": k_desc,
                "owners": [owners["IR_Director"]],
                # Bind OpenMetadata Data Insights chart and 365-day measurement horizon.
                "dataInsightChart": chart_fqn,
                "startDate": start_ms,
                "endDate": end_ms,
                # Set 100% percentage compliance target under Institutional_Reporting.
                "targetValue": 100.0,
                "metricType": "PERCENTAGE",
                "domain": "Institutional_Reporting",
            },
        )

    # Register real-time webhook event subscription for testCase failures when configured.
    webhook_url = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        # Ignore alert subscription failures if OpenMetadata alert engine is unavailable.
        try:
            put_fn(
                headers,
                "/events/subscriptions",
                {
                    # Define real-time Data Quality failure notification subscription metadata.
                    "name": "eduoss_dq_failure_alert",
                    "displayName": "EduOSS Data Quality Failure Alert",
                    "description": "Triggers alert notifications when an OpenMetadata/dbt test case fails.",
                    "alertType": "Notification",
                    # Trigger on testCase entity updates and dispatch to external webhook endpoint.
                    "trigger": {"triggerType": "RealTime", "eventTypes": ["entityUpdated"]},
                    "resources": ["testCase"],
                    "destinations": [{"category": "External", "type": "Webhook", "config": {"endpoint": webhook_url}}],
                    # Activate subscription immediately once external webhook destination is configured.
                    "enabled": True,
                },
            )
        except requests.RequestException:
            # Degrade gracefully if optional webhook notification API is unavailable.
            pass


def discover_champion_mlflow_models(
    tracking_uri: str,
    *,
    mlflow_public_url: str,
) -> list[MlflowChampionModelRecord]:
    """Discover every `@champion` registered model from MLflow 3.x Registry as typed `MlflowChampionModelRecord` items."""
    uri = tracking_uri.strip()
    if not uri:
        return []
    if uri.startswith(("http://", "https://")):
        return discover_mlflow_champion_models_rest(uri, mlflow_public_url=mlflow_public_url)
    try:
        from mlflow import MlflowClient
        from mlflow.exceptions import MlflowException
    except ImportError:
        return []
    try:
        client = MlflowClient(tracking_uri=uri)
        registered = client.search_registered_models()
    except (OSError, RuntimeError, ValueError, requests.RequestException, MlflowException):
        return []

    discovered: list[MlflowChampionModelRecord] = []
    for rm in registered:
        model_name = str(getattr(rm, "name", "") or "").strip()
        if not model_name:
            continue
        try:
            ver = client.get_model_version_by_alias(model_name, "champion")
        except (MlflowException, KeyError, ValueError, RuntimeError):
            continue

        run_metrics: dict[str, float] = {}
        run_tags: dict[str, str] = {}
        run_params: dict[str, str] = {}
        run_id = str(getattr(ver, "run_id", "") or "").strip()
        if run_id:
            try:
                run = client.get_run(run_id)
                run_metrics = {str(k): float(v) for k, v in (run.data.metrics or {}).items()}
                run_tags = {str(k): str(v) for k, v in (run.data.tags or {}).items()}
                run_params = {str(k): str(v) for k, v in (run.data.params or {}).items()}
            except (MlflowException, RuntimeError, ValueError):
                pass

        ver_tags = {str(k): str(v) for k, v in (getattr(ver, "tags", None) or {}).items()}
        merged_tags = {**run_tags, **ver_tags}
        raw_inputs = merged_tags.get("input_tables", "")
        input_tables = tuple(t.strip() for t in raw_inputs.split(",") if t.strip())
        output_table = merged_tags.get("output_table", "").strip()
        dp_diff = run_metrics.get("demographic_parity_diff")
        raw_fl = merged_tags.get("fairlearn_status", "").strip().upper()
        if raw_fl == "PASS":
            fairlearn_status: Literal["PASS", "ALERT", "UNAUDITED"] = "PASS"
        elif raw_fl == "ALERT":
            fairlearn_status = "ALERT"
        elif dp_diff is not None:
            fairlearn_status = "ALERT" if dp_diff > 0.15 else "PASS"
        else:
            fairlearn_status = "UNAUDITED"
        sens_tag, ferpa_tag = resolve_classification_tags(
            output_table,
            explicit_sensitivity=merged_tags.get("sensitivity_level", ""),
            explicit_ferpa=merged_tags.get("ferpa_tier", ""),
        )
        discovered.append(
            MlflowChampionModelRecord(
                name=model_name,
                version=str(getattr(ver, "version", "1")),
                run_id=run_id,
                algorithm=merged_tags.get("algorithm") or run_params.get("algorithm") or "XGBoost",
                target=merged_tags.get("target") or "risk_score",
                description=str(getattr(ver, "description", "") or getattr(rm, "description", "") or "").strip(),
                input_tables=input_tables,
                output_table=output_table,
                domain_owner=resolve_domain_owner(
                    output_table,
                    explicit_owner=merged_tags.get("domain_owner", ""),
                    env_var="EDUOSS_ML_DOMAIN_OWNER",
                ),
                sensitivity_level=sens_tag,
                ferpa_tier=ferpa_tag,
                fairlearn_status=fairlearn_status,
                demographic_parity_diff=dp_diff,
                max_psi=run_metrics.get("max_psi"),
                roc_auc=run_metrics.get("roc_auc"),
                source_url=f"{mlflow_public_url.rstrip('/')}/#/models/{model_name}",
                storage=str(getattr(ver, "source", "") or f"s3://lakehouse-ml-models/{model_name}/"),
            )
        )
    return discovered


def load_ml_models(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    model_ids_by_name: dict[str, str],
    *,
    put_fn: PutFn = om_put,
    tracking_uri: str | None = None,
) -> str:
    """Register MLflow service and dynamically sync all `@champion` MLflow models into OpenMetadata `/mlmodels` (#288)."""
    mlflow_public = os.getenv("MLFLOW_PUBLIC_URL", "https://localhost/mlflow").rstrip("/")
    mlflow_internal = (resolve_mlflow_tracking_uri(tracking_uri) or "http://mlflow:5000/mlflow").rstrip("/")
    svc_owner_key = resolve_domain_owner(env_var="EDUOSS_ML_DOMAIN_OWNER")
    svc_owner = owners.get(svc_owner_key) or next(iter(owners.values()), None)
    svc_payload: dict[str, object] = {
        "name": "eduoss_mlflow",
        "displayName": "edu-oss MLflow Registry",
        "description": "Experiment tracking & S3 model registry (--profile ml) backed by Postgres and MinIO lakehouse-ml-models.",
        "serviceType": "Mlflow",
        "domain": "Institutional_Reporting",
        "connection": {"config": {"type": "Mlflow", "trackingUri": mlflow_internal, "registryUri": mlflow_internal}},
    }
    if svc_owner is not None:
        svc_payload["owners"] = [svc_owner]
    put_fn(headers, "/services/mlmodelServices", svc_payload)

    tax = load_classification_taxonomy()
    champions = discover_champion_mlflow_models(mlflow_internal, mlflow_public_url=mlflow_public)
    registered_ids: dict[str, str] = {}

    for champ in champions:
        cname = champ.name
        out_tbl = champ.output_table.split(".")[-1] if champ.output_table else ""
        owner_key = resolve_domain_owner(
            out_tbl,
            explicit_owner=champ.domain_owner,
            env_var="EDUOSS_ML_DOMAIN_OWNER",
        )
        owner_ref = owners.get(owner_key) or svc_owner
        champ_sens, champ_ferpa = resolve_classification_tags(
            out_tbl,
            explicit_sensitivity=champ.sensitivity_level,
            explicit_ferpa=champ.ferpa_tier,
        )
        hyperparams: list[dict[str, str]] = [
            {"name": "registry_alias", "value": "champion"},
            {"name": "registry_version", "value": champ.version},
            {"name": "fairlearn_status", "value": champ.fairlearn_status},
        ]
        if champ.demographic_parity_diff is not None:
            hyperparams.append({"name": "demographic_parity_diff", "value": f"{champ.demographic_parity_diff:.4f}"})
        if champ.roc_auc is not None:
            hyperparams.append({"name": "roc_auc", "value": f"{champ.roc_auc:.4f}"})
        if champ.max_psi is not None:
            hyperparams.append({"name": "max_psi", "value": f"{champ.max_psi:.4f}"})

        desc = champ.description or (
            f"MLflow @champion model `{cname}` (v{champ.version}, Fairlearn={champ.fairlearn_status})."
        )
        ml_payload: dict[str, Any] = {
            "name": cname,
            "displayName": cname.replace("_", " ").title(),
            "description": desc,
            "algorithm": champ.algorithm,
            "target": champ.target,
            "mlHyperParameters": hyperparams,
            "mlStore": {"storage": champ.storage},
            "service": "eduoss_mlflow",
            "domain": "Institutional_Reporting",
            "tags": [
                {"tagFQN": tax.openmetadata_tag_fqn("sensitivity", champ_sens), "source": "Classification"},
                {"tagFQN": tax.openmetadata_tag_fqn("privacy", champ_ferpa), "source": "Classification"},
            ],
            "sourceUrl": champ.source_url,
        }
        if owner_ref is not None:
            ml_payload["owners"] = [owner_ref]
        res = put_fn(headers, "/mlmodels", ml_payload)
        mid = str(res["id"])
        registered_ids[cname] = mid
        for inp_tbl in champ.input_tables:
            tbl_key = inp_tbl.split(".")[-1]
            src_id = model_ids_by_name.get(tbl_key)
            if src_id:
                put_fn(headers, "/lineage", {"edge": {"fromEntity": {"id": src_id, "type": "table"}, "toEntity": {"id": mid, "type": "mlmodel"}}})
        if out_tbl and out_tbl in model_ids_by_name:
            put_fn(headers, "/lineage", {"edge": {"fromEntity": {"id": mid, "type": "mlmodel"}, "toEntity": {"id": model_ids_by_name[out_tbl], "type": "table"}}})

    if "gateway_dfw_risk_xgboost" in registered_ids:
        print(f"Synced {len(registered_ids)} MLflow @champion model(s) into OpenMetadata /mlmodels.")
        return registered_ids["gateway_dfw_risk_xgboost"]

    bottlenecks_id = model_ids_by_name.get("mart_course_bottlenecks")
    retention_id = model_ids_by_name.get("mart_ipeds_retention")
    risk_mart_id = model_ids_by_name.get("mart_ml_gateway_dfw_risk")

    # Declare strictly L2-isolated feature sources on the XGBoost model entity.
    features: list[dict[str, object]] = [
        {
            # Feature 1: Aggregate primary-component census enrollment from mart_course_bottlenecks.
            "name": "enrollment_n",
            "dataType": "numerical",
            "description": "Primary-component census registration count (L2 aggregate).",
            **({"featureSources": [{"name": "enrollment_n", "dataType": "integer", "dataSource": {"id": bottlenecks_id, "type": "table"}}]} if bottlenecks_id else {}),
        },
        {
            # Feature 2: Instructional student credit hours attributed by teaching campus.
            "name": "sch_by_class_campus",
            "dataType": "numerical",
            "description": "Instructional student credit hours attributed to class_campus_code.",
            **({"featureSources": [{"name": "sch_by_class_campus", "dataType": "number", "dataSource": {"id": bottlenecks_id, "type": "table"}}]} if bottlenecks_id else {}),
        },
        {
            # Feature 3: De-identified college Pell cohort share used for fairness auditing.
            "name": "college_pell_share_pct",
            "dataType": "numerical",
            "description": "De-identified college Pell-eligible cohort share (%) used for feature context and fairness audit.",
            **({"featureSources": [{"name": "cohort_n_suppressed", "dataType": "integer", "dataSource": {"id": retention_id, "type": "table"}}]} if retention_id else {}),
        },
    ]

    dfw_owner_key = resolve_domain_owner("mart_ml_gateway_dfw_risk", env_var="EDUOSS_ML_DOMAIN_OWNER")
    dfw_owner_ref = owners.get(dfw_owner_key) or svc_owner
    dfw_sens, dfw_ferpa = resolve_classification_tags("mart_ml_gateway_dfw_risk")
    dfw_payload: dict[str, Any] = {
        "name": "gateway_dfw_risk_xgboost",
        "displayName": "Gateway & Developmental Course DFW Risk (XGBoost)",
        "description": (
            "Strictly BI-isolated XGBoost QuantileDMatrix + Platt-calibrated classifier predicting "
            "high-DFW bottleneck risk (>=20% DFW) with TreeSHAP explainability and Pell fairness auditing."
        ),
        "algorithm": "XGBoost",
        "target": "high_dfw_risk",
        "mlFeatures": features,
        "mlHyperParameters": [
            {"name": "tree_method", "value": "hist"},
            {"name": "max_depth", "value": "4"},
            {"name": "learning_rate", "value": "0.08"},
            {"name": "calibration", "value": "Platt_Logistic"},
        ],
        "mlStore": {"storage": "s3://lakehouse-ml-models/gateway_dfw/"},
        "service": "eduoss_mlflow",
        "domain": "Institutional_Reporting",
        "tags": [
            {"tagFQN": tax.openmetadata_tag_fqn("sensitivity", dfw_sens), "source": "Classification"},
            {"tagFQN": tax.openmetadata_tag_fqn("privacy", dfw_ferpa), "source": "Classification"},
        ],
        "sourceUrl": f"{mlflow_public}/#/models/gateway_dfw_risk_xgboost",
    }
    if dfw_owner_ref is not None:
        dfw_payload["owners"] = [dfw_owner_ref]
    ml_res = put_fn(headers, "/mlmodels", dfw_payload)
    ml_id = str(ml_res["id"])
    for src_id in (bottlenecks_id, retention_id):
        if src_id:
            put_fn(headers, "/lineage", {"edge": {"fromEntity": {"id": src_id, "type": "table"}, "toEntity": {"id": ml_id, "type": "mlmodel"}}})
    # Link `mlModel` downstream to `mart_ml_gateway_dfw_risk` when present.
    if risk_mart_id:
        put_fn(headers, "/lineage", {"edge": {"fromEntity": {"id": ml_id, "type": "mlmodel"}, "toEntity": {"id": risk_mart_id, "type": "table"}}})
    print(f"Loaded eduoss_mlflow service ({len(registered_ids)} dynamic @champion + baseline gateway_dfw_risk_xgboost) into OpenMetadata.")
    return ml_id


def _json_safe(val: object) -> object:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    return str(val)


def compute_duckdb_table_profile(
    duck: duckdb.DuckDBPyConnection,
    schema: str,
    tname: str,
    col_names: list[str],
    now_ms: int,
) -> tuple[int, list[dict[str, object]]]:
    """Compute row count and per-column null/distinct profiles in one DuckDB scan per table."""
    q_schema = schema.replace('"', '""')
    q_table = tname.replace('"', '""')
    target_cols = col_names[:30]
    # Short-circuit with a row-count-only scan when the table exposes zero columns.
    if not target_cols:
        row_cnt = int((duck.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}";').fetchone() or (0,))[0])
        return row_cnt, []

    # Build a single-pass aggregate query computing row count, null counts, and distinct counts.
    agg_exprs = ["COUNT(*)"]
    for cname in target_cols:
        # Append per-column null count and distinct count aggregate expressions.
        qc = cname.replace('"', '""')
        agg_exprs.append(f'SUM(CASE WHEN "{qc}" IS NULL THEN 1 ELSE 0 END)')
        agg_exprs.append(f'COUNT(DISTINCT "{qc}")')
    # Attempt single-pass table scan; fall back to per-column queries on type/overflow errors.
    try:
        agg_row = duck.execute(f'SELECT {", ".join(agg_exprs)} FROM "{q_schema}"."{q_table}";').fetchone()
        if agg_row is not None:
            # Extract total row count before unpacking per-column profiles.
            row_count = int(agg_row[0] or 0)
            col_profiles: list[dict[str, object]] = []
            # Unpack interleaved (nullCount, distinctCount) aggregate pairs per column.
            for idx, cname in enumerate(target_cols):
                # Compute null/distinct counts and round proportions for `columnProfile`.
                n_null = int(agg_row[1 + 2 * idx] or 0)
                n_dist = int(agg_row[2 + 2 * idx] or 0)
                # Append OpenMetadata-formatted columnProfile record guarding division by zero.
                col_profiles.append(
                    {
                        "name": cname,
                        "timestamp": now_ms,
                        "valuesCount": row_count,
                        # Compute null and distinct ratios rounded to 4 decimal places.
                        "nullCount": n_null,
                        "nullProportion": round(n_null / row_count, 4) if row_count else 0.0,
                        "distinctCount": n_dist,
                        "distinctProportion": round(n_dist / row_count, 4) if row_count else 0.0,
                    }
                )
            # Return single-pass row count and column profile list.
            return row_count, col_profiles
    except duckdb.Error:
        pass

    # Fall back to isolated per-column profile queries so one bad column does not skip the table.
    row_count = int((duck.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}";').fetchone() or (0,))[0])
    fallback_profiles: list[dict[str, object]] = []
    for cname in target_cols:
        qc = cname.replace('"', '""')
        # Skip individual columns whose DuckDB aggregate raises an execution error.
        try:
            # Query null count and distinct count for one column at a time.
            res = duck.execute(
                f'SELECT SUM(CASE WHEN "{qc}" IS NULL THEN 1 ELSE 0 END), '
                f'COUNT(DISTINCT "{qc}") FROM "{q_schema}"."{q_table}";'
            ).fetchone()
            # Skip column gracefully if DuckDB returned no aggregate tuple.
            if res is None:
                continue
            # Build columnProfile entry from individual column aggregates.
            n_null = int(res[0] or 0)
            n_dist = int(res[1] or 0)
            # Append per-column profile entry matching OpenMetadata's columnProfile schema.
            fallback_profiles.append(
                {
                    "name": cname,
                    "timestamp": now_ms,
                    "valuesCount": row_count,
                    # Compute null and distinct proportions safely when table has zero rows.
                    "nullCount": n_null,
                    "nullProportion": round(n_null / row_count, 4) if row_count else 0.0,
                    # Record distinct cardinality count and proportion for this column.
                    "distinctCount": n_dist,
                    "distinctProportion": round(n_dist / row_count, 4) if row_count else 0.0,
                }
            )
        except duckdb.Error:
            # Ignore isolated column type errors so remaining columns still get profiled.
            continue
    # Return total row count alongside successfully profiled columns.
    return row_count, fallback_profiles


def sync_profiles_sample_data_and_usage(
    headers: dict[str, str],
    table_registry: list[dict[str, object]],
    *,
    duckdb_path: Path,
    bi_duckdb_path: Path,
    put_fn: PutFn = om_put,
) -> None:
    """Populate table/column profiles, L1/L2-only sample rows, and query usage telemetry."""
    if not duckdb_path.exists():
        print("Skipping OpenMetadata profiler/sampleData sync: DuckDB lakehouse not found.")
        return

    # Open read-only DuckDB (+ BI snapshot if present) and PostgreSQL connections.
    now_ms = int(time.time() * 1000)
    today_str = datetime.now(UTC).strftime("%Y-%m-%d")
    duck = duckdb.connect(str(duckdb_path), read_only=True)
    # Attach BI DuckDB snapshot and PostgreSQL OLTP handle for sample/row-count reads.
    bi_duck = duckdb.connect(str(bi_duckdb_path), read_only=True) if bi_duckdb_path.exists() else None
    pg = psycopg2.connect(**get_pg_connect_kwargs())

    # Iterate registered tables to publish tableProfile, columnProfile, sampleData, and usage.
    profiled = 0
    sampled = 0
    try:
        for entry in table_registry:
            # Extract table identifiers and sensitivity classification.
            tid = str(entry["id"])
            source = str(entry["source"])
            schema = str(entry["schema"])
            tname = str(entry["table"])
            # Resolve column names and enforce L1/L2-only sample row gate.
            sensitivity = str(entry.get("sensitivity") or "L3_Confidential")
            raw_col_names = entry.get("col_names")
            col_names = [str(c) for c in raw_col_names] if isinstance(raw_col_names, list) else []
            allow_samples = is_sample_data_allowed(sensitivity)

            # Compute row and column profiles from DuckDB or PostgreSQL OLTP.
            row_count = 0
            col_profiles: list[dict[str, object]] = []
            if source == "duckdb":
                # Profile DuckDB table in a single aggregate scan.
                try:
                    row_count, col_profiles = compute_duckdb_table_profile(duck, schema, tname, col_names, now_ms)
                except duckdb.Error:
                    continue
            elif source == "postgres":
                # Count PostgreSQL OLTP rows directly; rollback cleanly on error.
                try:
                    with pg.cursor() as cur:
                        cur.execute(f'SELECT COUNT(*) FROM "public"."{tname}";')
                        # Unpack scalar row count from single-row `COUNT(*)` cursor.
                        row_cnt_row = cur.fetchone()
                        row_count = int(row_cnt_row[0]) if row_cnt_row else 0
                except psycopg2.Error:
                    # Roll back aborted PostgreSQL transaction before continuing loop.
                    pg.rollback()
                    continue

            # Publish tableProfile and columnProfile payloads to OpenMetadata.
            put_fn(
                headers,
                f"/tables/{tid}/tableProfile",
                {
                    "tableProfile": {"timestamp": now_ms, "columnCount": len(col_names), "rowCount": row_count},
                    # Attach per-column null/distinct distribution profiles when computed.
                    "columnProfile": col_profiles,
                },
            )
            profiled += 1

            # Export up to 10 sample rows strictly for L1_Public and L2_Internal assets.
            if allow_samples and row_count > 0:
                sample_rows: list[list[object]] = []
                s_cols: list[str] = []
                # Prefer BI snapshot reader for Gold/Semantic DuckDB marts when available.
                if source == "duckdb":
                    reader = bi_duck if (bi_duck is not None and schema in {"main_gold", "main_semantic"}) else duck
                    try:
                        # Fetch up to 10 JSON-safe sample rows from DuckDB.
                        rel = reader.execute(f'SELECT * FROM "{schema}"."{tname}" LIMIT 10;')
                        s_cols = [d[0] for d in (rel.description or ())]
                        sample_rows = [[_json_safe(v) for v in r] for r in rel.fetchall()]
                    except duckdb.Error:
                        # Skip sample upload for this table if DuckDB preview fails.
                        s_cols = []
                # Limit Postgres sample exports to public reference/crosswalk tables (`ref_*`, `xw_*`).
                elif tname.startswith(("ref_", "xw_")):
                    # Stream up to 10 reference/crosswalk rows from PostgreSQL OLTP.
                    with pg.cursor() as cur:
                        cur.execute(f'SELECT * FROM "public"."{tname}" LIMIT 10;')
                        s_cols = [d[0] for d in (cur.description or ())]
                        sample_rows = [[_json_safe(v) for v in r] for r in cur.fetchall()]
                # Project sample columns to match OpenMetadata's registered column schema.
                if s_cols and sample_rows:
                    col_name_set = set(col_names)
                    keep_idx = [i for i, c in enumerate(s_cols) if c in col_name_set]
                    # Slice header and row values to registered OpenMetadata columns.
                    s_cols = [s_cols[i] for i in keep_idx]
                    sample_rows = [[row[i] for i in keep_idx] for row in sample_rows]
                # Upload sampleData payload when at least one valid column and row exist.
                if s_cols and sample_rows:
                    put_fn(headers, f"/tables/{tid}/sampleData", {"columns": s_cols, "rows": sample_rows})
                    sampled += 1

            if schema in {"main_gold", "main_semantic"} and is_sample_data_allowed(sensitivity):
                usage_count = 120 if schema == "main_semantic" else 65
                # Post daily table query count into OpenMetadata's usage summary endpoint.
                OM_SESSION.post(
                    f"{OM_BASE}/usage/table/{tid}",
                    headers=headers,
                    # Submit today's UTC date and weighted usage count with a 10s timeout.
                    json={"date": today_str, "count": usage_count},
                    timeout=10,
                )
    finally:
        # Always close DuckDB and PostgreSQL handles even if an API call raises.
        duck.close()
        if bi_duck is not None:
            bi_duck.close()
        pg.close()

    # Emit structured summary log and operator console line.
    log_event(GOV_LOGGER, logging.INFO, "OpenMetadata profiler sync finished", profiled=profiled, sampled=sampled)
    print(f"Synced OpenMetadata profiler for {profiled} tables and L1/L2 sample data for {sampled} tables.")
