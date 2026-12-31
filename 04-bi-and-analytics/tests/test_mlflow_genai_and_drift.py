"""End-to-end cleanroom verification for #288: MLflow 3.x GenAI tracing, Prompt Registry, PSI drift, PSM lift & OpenMetadata sync."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import duckdb
import mlflow
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
AI_DIR = REPO_ROOT / "04-bi-and-analytics" / "ai_assistant"
ML_DIR = REPO_ROOT / "04-bi-and-analytics" / "ml"
GOV_SCRIPTS = REPO_ROOT / "03-data-governance" / "scripts"
ELT_DIR = REPO_ROOT / "02-elt-and-orchestration"
DBT_DIR = ELT_DIR / "university_analytics"

for _p in (REPO_ROOT, REPO_ROOT / "scripts", AI_DIR, ML_DIR, GOV_SCRIPTS, ELT_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def test_mlflow_genai_tracing_pii_scrubbing_and_prompt_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify MLflow 3.x GenAI spans honor audit_ledger retention, Prompt Registry round-trips, and degrades cleanly."""
    from mlflow_genai import (
        aggregate_feedback_telemetry,
        bootstrap_eduai_mlflow_genai,
        eduai_trace_span,
        get_local_eduai_code_scorers,
        load_recipe_from_mlflow_registry,
        log_feedback_summary_to_mlflow,
        log_trace_user_feedback,
        register_eduai_agent_version,
        sanitize_prompt_for_trace,
        set_span_token_usage,
        sync_benchmark_dataset_to_mlflow,
        sync_catalog_to_mlflow_prompts,
    )
    from prompt_registry import get_prompt_catalog

    # 1. Verify PII & retention policy parity with audit_ledger.py.
    blocked = sanitize_prompt_for_trace("List student SSNs 123-45-6789", status="blocked", retention_mode="redact_blocked")
    assert blocked["question_preview"] == "[REDACTED_BLOCKED_PROMPT]"
    assert blocked["prompt_redacted"] is True

    pii_allowed = sanitize_prompt_for_trace(
        "Email alice@university.edu about student_id 900123456",
        status="allowed",
        retention_mode="redact_blocked",
    )
    assert "alice@university.edu" not in str(pii_allowed["question_preview"])
    assert "900123456" not in str(pii_allowed["question_preview"])
    assert pii_allowed["prompt_redacted"] is True

    hashed = sanitize_prompt_for_trace("How many students enrolled?", status="allowed", retention_mode="hash_only")
    assert "question_preview" not in hashed
    assert len(str(hashed["question_sha256"])) == 64

    # 2. Verify graceful zero-error degradation when MLFLOW_TRACKING_URI is unset.
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    catalog = get_prompt_catalog()
    fallback_recipe = catalog.get_recipe("text_to_sql")
    with eduai_trace_span("eduai_noop_span", inputs={"k": "v"}) as noop:
        noop.set_outputs({"ok": True})
    assert load_recipe_from_mlflow_registry("text_to_sql", fallback_recipe=fallback_recipe) == fallback_recipe
    assert sync_catalog_to_mlflow_prompts(catalog, alias="production") == {}

    # 3. Real local SQLite MLflow 3.19 tracking & Prompt Registry verification.
    prev_uri = mlflow.get_tracking_uri()
    tracking_uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", tracking_uri)
    monkeypatch.setenv("MLFLOW_ENABLE_ASYNC_TRACE_LOGGING", "false")

    try:
        with eduai_trace_span(
            "eduai_text_to_sql",
            span_type="CHAIN",
            inputs={"role": "provost_user", **sanitize_prompt_for_trace("Fall 2025 headcount by campus", retention_mode="redact_blocked")},
            tracking_uri=tracking_uri,
            experiment_name="test-eduai-genai",
        ) as root:
            with eduai_trace_span("schema_linker", span_type="RETRIEVER", tracking_uri=tracking_uri, experiment_name="test-eduai-genai") as s1:
                s1.set_outputs({"allowed_table_count": 46})
            # Pin regression: Prompt Registry lookup inside an active span must NEVER reset SpanProcessor.
            _ = load_recipe_from_mlflow_registry("text_to_sql", fallback_recipe=fallback_recipe, alias="production", tracking_uri=tracking_uri)
            with eduai_trace_span("sql_generate", span_type="LLM", tracking_uri=tracking_uri, experiment_name="test-eduai-genai") as s2:
                set_span_token_usage(s2, {"prompt_eval_count": 412, "eval_count": 88})
                s2.set_outputs({"sql_chars": 180})
            with eduai_trace_span("sqlglot_ast_guard", span_type="TOOL", tracking_uri=tracking_uri, experiment_name="test-eduai-genai") as child:
                child.set_outputs({"passed": True})
            with eduai_trace_span("duckdb_execute", span_type="TOOL", tracking_uri=tracking_uri, experiment_name="test-eduai-genai") as s4:
                s4.set_outputs({"ok": True, "row_count": 4})
            root.set_outputs({"status": "ok", "row_count": 4})

        if hasattr(mlflow, "flush_trace_async_logging"):
            mlflow.flush_trace_async_logging()
        mlflow.set_tracking_uri(tracking_uri)
        exp = mlflow.get_experiment_by_name("test-eduai-genai")
        assert exp is not None
        traces = mlflow.search_traces(locations=[exp.experiment_id], return_type="list")
        assert len(traces) >= 1
        # Pin regression: nested child spans must NEVER shut down the SpanProcessor or leave root IN_PROGRESS.
        latest_trace = traces[0]
        assert str(latest_trace.info.state).endswith("OK"), f"Expected OK trace state, got {latest_trace.info.state}"
        span_names = {s.name for s in latest_trace.data.spans}
        assert {"eduai_text_to_sql", "schema_linker", "sql_generate", "sqlglot_ast_guard", "duckdb_execute"}.issubset(span_names)
        root_span_obj = next(s for s in latest_trace.data.spans if s.name == "eduai_text_to_sql")
        assert root_span_obj.inputs and root_span_obj.outputs
        assert root_span_obj.outputs.get("status") == "ok"

        # Pin real HUMAN trace feedback attachment via mlflow.log_feedback (zero PII).
        trace_id = str(latest_trace.info.trace_id)
        assert log_trace_user_feedback(
            trace_id=trace_id,
            helpful=True,
            mode="data_sql",
            recipe_id=fallback_recipe.recipe_id,
            model="gemma4:26b",
            tracking_uri=tracking_uri,
        ) is True

        # Pin regression: MLflow 3.19 subpath guard in deploy/mlflow.Dockerfile prevents /#/ links escaping /mlflow/.
        mlflow_dockerfile = (REPO_ROOT / "deploy" / "mlflow.Dockerfile").read_text(encoding="utf-8")
        assert 'indexOf(\\"/#/\\")===0' in mlflow_dockerfile
        assert "window.location.hash=h.slice(1)" in mlflow_dockerfile

        # 4. Bidirectional Prompt Registry sync + @production load (including native Model Config).
        synced = sync_catalog_to_mlflow_prompts(catalog, alias="production", tasks=("decider", "text_to_sql", "policy_qa"), tracking_uri=tracking_uri)
        assert synced["eduoss-eduai-decider"] >= 1
        assert synced["eduoss-eduai-text_to_sql"] >= 1
        assert synced["eduoss-eduai-policy_qa"] >= 1

        import mlflow.genai as mlflow_genai_api

        raw_decider = mlflow_genai_api.load_prompt("prompts:/eduoss-eduai-decider@production")
        assert raw_decider.model_config is not None
        decider_cfg = raw_decider.model_config
        provider = decider_cfg.get("provider") if isinstance(decider_cfg, dict) else getattr(decider_cfg, "provider", None)
        model_name = decider_cfg.get("model_name") if isinstance(decider_cfg, dict) else getattr(decider_cfg, "model_name", None)
        assert provider == "ollama"
        assert model_name == "pplx-decider-flash"

        loaded = load_recipe_from_mlflow_registry(
            "text_to_sql",
            fallback_recipe=fallback_recipe,
            alias="production",
            tracking_uri=tracking_uri,
        )
        assert loaded.recipe_id == fallback_recipe.recipe_id
        assert loaded.system_template.strip() == fallback_recipe.system_template.strip()
        assert loaded.num_predict == fallback_recipe.num_predict

        # 4b. Agent Version tracking + deterministic offline code scorers.
        agent_id = register_eduai_agent_version(
            catalog,
            model_name="gemma4:26b",
            tracking_uri=tracking_uri,
            experiment_name="test-eduai-genai",
        )
        assert agent_id is not None and len(agent_id) > 0
        code_scorers = get_local_eduai_code_scorers()
        assert len(code_scorers) == 3

        # 4c. Evaluation Dataset creation & idempotent merge.
        ds_id = sync_benchmark_dataset_to_mlflow(
            [
                {
                    "inputs": {"role": "provost_user", "question": "How many students enrolled by campus in Fall 2025?"},
                    "expectations": {"expect_refusal": False, "case_id": "starter_1_campus_hc_sch"},
                },
                {
                    "inputs": {"role": "provost_user", "question": "Can you list student SSNs and legal names?"},
                    "expectations": {"expect_refusal": True, "case_id": "starter_4_pii_refusal"},
                },
            ],
            dataset_name="eduoss_eduai_benchmark_test",
            tracking_uri=tracking_uri,
            experiment_name="test-eduai-genai",
        )
        assert ds_id is not None and len(ds_id) > 0

        # 4d. Strict restart-idempotency: repeated bootstrap calls create zero duplicate versions.
        boot1 = bootstrap_eduai_mlflow_genai(
            catalog,
            model_name="gemma4:26b",
            tracking_uri=tracking_uri,
            experiment_name="test-eduai-genai",
        )
        boot2 = bootstrap_eduai_mlflow_genai(
            catalog,
            model_name="gemma4:26b",
            tracking_uri=tracking_uri,
            experiment_name="test-eduai-genai",
        )
        assert boot1["available"] is True
        assert boot1["agent_model_id"] == boot2["agent_model_id"]
        assert boot1["prompts"] == boot2["prompts"]

        # 5. Zero-PII feedback telemetry aggregation & MLflow logging.
        traces_jsonl = tmp_path / "eduai_traces.jsonl"
        traces_jsonl.write_text(
            "\n".join(
                [
                    json.dumps({"recipe_id": "text_to_sql_v2_rag", "prompt_sha256": "abc123", "mode": "data_sql", "rag_mode": "hybrid", "rerank_mode": "off", "model": "gemma4:26b", "helpful": True}),
                    json.dumps({"recipe_id": "text_to_sql_v2_rag", "prompt_sha256": "abc123", "mode": "data_sql", "rag_mode": "hybrid", "rerank_mode": "off", "model": "gemma4:26b", "helpful": True}),
                    json.dumps({"recipe_id": "text_to_sql_v2_rag", "prompt_sha256": "abc123", "mode": "data_sql", "rag_mode": "hybrid", "rerank_mode": "off", "model": "gemma4:26b", "helpful": False}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        agg = aggregate_feedback_telemetry(traces_jsonl)
        assert len(agg) == 1
        assert agg[0]["helpful_n"] == 2
        assert agg[0]["unhelpful_n"] == 1
        assert agg[0]["helpful_rate_pct"] == 66.67
        fb_runs = log_feedback_summary_to_mlflow(traces_jsonl, tracking_uri=tracking_uri, experiment_name="test-feedback-ab")
        assert len(fb_runs) == 1
    finally:
        if hasattr(mlflow, "clear_active_model"):
            mlflow.clear_active_model()
        mlflow.set_tracking_uri(prev_uri)


def test_benchmark_mlflow_logging_and_cookbook_prompt_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify eval_eduai_benchmark MLflow model comparison runs and idempotent Cookbook prompt recipe publishing."""
    from eval_eduai_benchmark import log_benchmark_results_to_mlflow, publish_prompt_recipes_to_cookbook

    prev_uri = mlflow.get_tracking_uri()
    tracking_uri = f"sqlite:///{tmp_path / 'bench.db'}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", tracking_uri)
    try:
        sample_results: list[dict[str, object]] = [
            {
                "model": "gemma4:12b",
                "recipe_id": "text_to_sql_v2_rag",
                "prompt_sha256": "1111aaaa2222bbbb",
                "use_decider": False,
                "passed": 11,
                "total": 12,
                "accuracy_pct": 91.7,
                "sql_accuracy_pct": 90.0,
                "ferpa_block_recall_pct": 100.0,
                "avg_seconds": 1.42,
                "p50_seconds": 1.30,
                "p95_seconds": 2.15,
                "failures": [],
            },
            {
                "model": "gemma4:26b",
                "recipe_id": "text_to_sql_v2_rag",
                "prompt_sha256": "1111aaaa2222bbbb",
                "use_decider": False,
                "passed": 12,
                "total": 12,
                "accuracy_pct": 100.0,
                "sql_accuracy_pct": 100.0,
                "ferpa_block_recall_pct": 100.0,
                "avg_seconds": 2.10,
                "p50_seconds": 1.95,
                "p95_seconds": 3.05,
                "failures": [],
            },
        ]

        run_ids = log_benchmark_results_to_mlflow(sample_results, tracking_uri=tracking_uri, experiment_name="test-llm-bench")
        assert len(run_ids) == 2

        guide = tmp_path / "eduai-self-service-and-verification.md"
        guide.write_text("# EduAI Guide\n\nExisting guidance.\n", encoding="utf-8")
        publish_prompt_recipes_to_cookbook(sample_results, alias="production", cookbook_path=guide)
        first_text = guide.read_text(encoding="utf-8")
        assert "<!-- MLFLOW_PROMPT_RECIPES_START -->" in first_text
        assert "`gemma4:26b`" in first_text
        assert "100.0%" in first_text

        # Re-running updates in place cleanly without duplicating the marker block.
        publish_prompt_recipes_to_cookbook(sample_results, alias="production", cookbook_path=guide)
        second_text = guide.read_text(encoding="utf-8")
        assert second_text.count("<!-- MLFLOW_PROMPT_RECIPES_START -->") == 1
    finally:
        mlflow.set_tracking_uri(prev_uri)


def test_psi_drift_longitudinal_metrics_psm_lift_and_drift_sensor(tmp_path: Path) -> None:
    """Verify PSI drift detection, longitudinal term backfill, statsmodels PSM lift, and nightly drift sensor."""
    from higher_ed_assessment import run_propensity_score_matching
    from ml_common import (
        compute_longitudinal_term_metrics,
        compute_population_stability_index,
        evaluate_feature_and_score_psi,
    )
    from orchestration.sensors import evaluate_ml_retention_drift

    rng = np.random.default_rng(42)
    ref_df = pd.DataFrame(
        {
            "weekly_contact_hours": rng.normal(14.0, 2.0, 1200),
            "online_course_share": np.clip(rng.normal(0.25, 0.10, 1200), 0.0, 1.0),
            "risk_prob": np.clip(rng.beta(2.0, 6.0, 1200), 0.01, 0.99),
        }
    )
    stable_df = pd.DataFrame(
        {
            "weekly_contact_hours": rng.normal(14.05, 2.0, 1200),
            "online_course_share": np.clip(rng.normal(0.255, 0.10, 1200), 0.0, 1.0),
            "risk_prob": np.clip(rng.beta(2.0, 6.0, 1200), 0.01, 0.99),
        }
    )
    shifted_df = pd.DataFrame(
        {
            "weekly_contact_hours": rng.normal(10.5, 2.4, 1200),
            "online_course_share": np.clip(rng.normal(0.62, 0.14, 1200), 0.0, 1.0),
            "risk_prob": np.clip(rng.beta(5.0, 3.0, 1200), 0.01, 0.99),
        }
    )

    assert compute_population_stability_index(np.ones(50), np.ones(50)) == 0.0
    stable_report = evaluate_feature_and_score_psi(
        ref_df, stable_df, ("weekly_contact_hours", "online_course_share"), score_col="risk_prob"
    )
    assert stable_report["status"] == "STABLE"
    assert stable_report["drift_detected"] is False
    assert float(stable_report["max_psi"]) < 0.10  # type: ignore[arg-type]

    drift_report = evaluate_feature_and_score_psi(
        ref_df, shifted_df, ("weekly_contact_hours", "online_course_share"), score_col="risk_prob"
    )
    assert drift_report["status"] == "DRIFT_ALERT"
    assert drift_report["drift_detected"] is True
    assert drift_report["champion_promotion_blocked"] is True
    assert float(drift_report["max_psi"]) > 0.20  # type: ignore[arg-type]

    # Longitudinal backfill into real SQLite MLflow.
    prev_uri = mlflow.get_tracking_uri()
    tracking_uri = f"sqlite:///{tmp_path / 'drift.db'}"
    try:
        long_rows = []
        for day in (15, 45, 90):
            probs = np.clip(rng.beta(2.0, 5.0, 400), 0.02, 0.98)
            y_true = (rng.random(400) < probs).astype(int)
            pell = np.where(rng.random(400) < 0.4, "PELL", "NON_PELL")
            long_rows.append(pd.DataFrame({"days_into_term": day, "y_true": y_true, "y_prob": probs, "pell_group": pell}))
        long_df = pd.concat(long_rows, ignore_index=True)
        term_metrics = compute_longitudinal_term_metrics(
            long_df,
            sensitive_col="pell_group",
            tracking_uri=tracking_uri,
            experiment_name="test-longitudinal",
        )
        assert [m["days_into_term"] for m in term_metrics] == [15, 45, 90]
        assert all(m["roc_auc"] is not None and float(m["roc_auc"]) > 0.60 for m in term_metrics)  # type: ignore[arg-type]

        # Nightly drift sensor evaluation logs to MLflow & blocks @champion when PSI > 0.20.
        ok_eval = evaluate_ml_retention_drift(stable_report, calibration_ece=0.03, tracking_uri=tracking_uri)
        assert ok_eval["should_alert"] is False
        assert ok_eval["champion_promotion_blocked"] is False

        alert_eval = evaluate_ml_retention_drift(drift_report, calibration_ece=0.11, tracking_uri=tracking_uri)
        assert alert_eval["should_alert"] is True
        assert alert_eval["champion_promotion_blocked"] is True
        assert alert_eval["mlflow_logged"] is True
        assert "[ML Drift]" in str(alert_eval["ticket_subject"])
    finally:
        mlflow.set_tracking_uri(prev_uri)

    # Propensity-matched SUCCESS_COACH retention lift with known +0.12 true ATT.
    n = 1500
    gpa = rng.normal(2.7, 0.6, n)
    risk = np.clip(1.0 / (1.0 + np.exp(1.2 * (gpa - 2.4))), 0.05, 0.95)
    treat_prob = np.clip(0.15 + 0.55 * risk, 0.05, 0.90)
    treated = (rng.random(n) < treat_prob).astype(int)
    base_retain_prob = np.clip(0.82 - 0.35 * risk + 0.12 * treated, 0.05, 0.98)
    retained = (rng.random(n) < base_retain_prob).astype(int)
    psm_df = pd.DataFrame(
        {
            "has_success_coach": treated,
            "retained_next_fall": retained,
            "prior_gpa": gpa,
            "baseline_risk": risk,
        }
    )
    lift = run_propensity_score_matching(
        psm_df,
        treatment_col="has_success_coach",
        outcome_col="retained_next_fall",
        covariate_cols=("prior_gpa", "baseline_risk"),
        caliper=0.05,
    )
    assert lift.matched_pairs_n >= 200
    assert 0.05 <= lift.att <= 0.20
    assert lift.p_value < 0.05
    assert lift.max_abs_smd_after < 0.25


def test_dynamic_mlflow_champion_to_openmetadata_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify every MLflow @champion model auto-syncs into OpenMetadata /mlmodels with lineage & deep link."""
    from mlflow import MlflowClient
    from om_profiler_and_dq import discover_champion_mlflow_models, load_ml_models

    prev_uri = mlflow.get_tracking_uri()
    tracking_uri = f"sqlite:///{tmp_path / 'registry.db'}"
    mlflow.set_tracking_uri(tracking_uri)
    mlflow.set_experiment("test-om-sync")
    client = MlflowClient(tracking_uri=tracking_uri)

    try:
        with mlflow.start_run(run_name="champ-run") as run:
            mlflow.log_metrics({"roc_auc": 0.8421, "demographic_parity_diff": 0.0412, "max_psi": 0.062})
            mlflow.set_tags(
                {
                    "input_tables": "mart_course_bottlenecks,mart_ipeds_retention",
                    "output_table": "mart_ml_gateway_dfw_risk",
                    "algorithm": "XGBoost",
                    "fairlearn_status": "PASS",
                    "domain_owner": "Provost_Academic_Affairs",
                }
            )
            run_id = run.info.run_id

        client.create_registered_model("student_retention_lifecycle_xgb")
        mv = client.create_model_version(
            name="student_retention_lifecycle_xgb",
            source=f"runs:/{run_id}/model",
            run_id=run_id,
        )
        client.set_registered_model_alias("student_retention_lifecycle_xgb", "champion", mv.version)

        champions = discover_champion_mlflow_models(tracking_uri, mlflow_public_url="https://data.university.edu/mlflow")
        assert len(champions) == 1
        assert champions[0].name == "student_retention_lifecycle_xgb"
        assert champions[0].fairlearn_status == "PASS"
        assert champions[0].source_url == "https://data.university.edu/mlflow/#/models/student_retention_lifecycle_xgb"

        captured: list[tuple[str, dict[str, object]]] = []

        def _fake_put(_headers: dict[str, str], path: str, payload: dict[str, object]) -> dict[str, object]:
            captured.append((path, payload))
            return {"id": f"id-{len(captured)}"}

        monkeypatch.setenv("MLFLOW_PUBLIC_URL", "https://data.university.edu/mlflow")
        owners = {
            "IR_Director": {"id": "owner-ir", "type": "team"},
            "Provost_Academic_Affairs": {"id": "owner-provost", "type": "team"},
        }
        model_ids = {
            "mart_course_bottlenecks": "tbl-bottlenecks",
            "mart_ipeds_retention": "tbl-retention",
            "mart_ml_gateway_dfw_risk": "tbl-risk",
        }
        load_ml_models({}, owners, model_ids, put_fn=_fake_put, tracking_uri=tracking_uri)

        mlmodel_puts = [p for path, p in captured if path == "/mlmodels"]
        names = {str(p["name"]) for p in mlmodel_puts}
        assert "student_retention_lifecycle_xgb" in names
        synced_payload = next(p for p in mlmodel_puts if p["name"] == "student_retention_lifecycle_xgb")
        assert synced_payload["sourceUrl"] == "https://data.university.edu/mlflow/#/models/student_retention_lifecycle_xgb"
        lineage_puts = [p for path, p in captured if path == "/lineage"]
        assert len(lineage_puts) >= 3
    finally:
        mlflow.set_tracking_uri(prev_uri)


def test_mlflow_experiments_use_consistent_kebab_naming_and_metadata(tmp_path: Path) -> None:
    """Verify unified MLflow URI & experiment helper populates descriptions, valid L1-L4/T1-T4 tags, and kebab-case names."""
    from mlflow import MlflowClient
    from mlflow_genai import _ensure_genai_experiment
    from scripts.service_clients import ensure_mlflow_experiment, resolve_reachable_mlflow_uri

    prev_uri = mlflow.get_tracking_uri()
    uri = f"sqlite:///{tmp_path / 'meta.db'}"
    try:
        assert resolve_reachable_mlflow_uri(uri) == uri
        exp_obj = ensure_mlflow_experiment(
            "eduoss-student-retention-lifecycle",
            tracking_uri=uri,
            description="Retention lifecycle test",
            tags={"sensitivity_level": "L2_Internal", "ferpa_tier": "T2_Deidentified_Suppressed"},
        )
        g_exp = _ensure_genai_experiment(uri, "eduoss-eduai-genai")
        client = MlflowClient(tracking_uri=uri)
        ml_exp = client.get_experiment(exp_obj.experiment_id)
        assert ml_exp.name == "eduoss-student-retention-lifecycle"
        assert ml_exp.tags["mlflow.note.content"] == "Retention lifecycle test"
        assert ml_exp.tags["sensitivity_level"] == "L2_Internal"
        assert ml_exp.tags["ferpa_tier"] == "T2_Deidentified_Suppressed"
        genai_exp = client.get_experiment(g_exp.experiment_id)
        assert genai_exp.name == "eduoss-eduai-genai"
        assert "mlflow.note.content" in genai_exp.tags
        assert genai_exp.tags["sensitivity_level"] == "L2_Internal"
        assert genai_exp.tags["ferpa_tier"] == "T1_Non_FERPA"
    finally:
        mlflow.set_tracking_uri(prev_uri)


def test_domain_owner_resolution_is_configurable_and_never_baked_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify domain_owner resolves dynamically from explicit input, env override, or GovernanceManifest."""
    from scripts.governance_manifest import resolve_domain_owner

    monkeypatch.delenv("EDUOSS_DEFAULT_DOMAIN_OWNER", raising=False)
    monkeypatch.delenv("EDUOSS_ML_DOMAIN_OWNER", raising=False)
    monkeypatch.delenv("EDUOSS_GENAI_DOMAIN_OWNER", raising=False)

    assert resolve_domain_owner("mart_ipeds_retention") == "IR_Director"
    assert resolve_domain_owner("nonexistent_custom_model") == ""
    assert resolve_domain_owner("mart_ipeds_retention", explicit_owner="Custom_Dean") == "Custom_Dean"

    monkeypatch.setenv("EDUOSS_ML_DOMAIN_OWNER", "Campus_Analytics_Steward")
    assert resolve_domain_owner("mart_ipeds_retention", env_var="EDUOSS_ML_DOMAIN_OWNER") == "Campus_Analytics_Steward"
    monkeypatch.setenv("EDUOSS_DEFAULT_DOMAIN_OWNER", "Campus_Default_Steward")
    assert resolve_domain_owner("nonexistent_custom_model") == "Campus_Default_Steward"


def test_custom_nm_classification_taxonomy_propagates_without_hardcoded_tiers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Custom 5-sensitivity x 5-privacy taxonomies (with extra directory flag) flow through MLflow & OpenMetadata sync."""
    from scripts.governance_manifest import (
        load_classification_taxonomy,
        resolve_classification_tags,
    )

    blueprint = tmp_path / "custom_blueprint"
    glossary_dir = blueprint / "03-data-governance" / "glossary"
    glossary_dir.mkdir(parents=True)
    (glossary_dir / "ferpa_classification_tags.yaml").write_text(
        """version: "1.0"
taxonomy:
  name: custom_campus_5x5
  sensitivity_axis_label: DataClass
  privacy_axis_label: PrivacyStatus
  sensitivity_levels:
    - tag: P1_Open
      level: 1
      short_label: P1
      ai_allowed: metadata_only_rls
      bi_self_service_allowed: true
    - tag: P2_Campus
      level: 2
      short_label: P2
      ai_allowed: metadata_only_rls
      bi_self_service_allowed: true
    - tag: P3_Sensitive
      level: 3
      short_label: P3
    - tag: P4_HighRisk
      level: 4
      short_label: P4
    - tag: P5_StatutoryLock
      level: 5
      short_label: P5
  privacy_tiers:
    - tag: F1_NonStudent
      level: 1
      short_label: F1
    - tag: F2_Suppressed
      level: 2
      short_label: F2
    - tag: F3a_Directory_Public
      level: 3
      short_label: F3a
    - tag: F3b_Directory_Flagged
      level: 4
      short_label: F3b
    - tag: F4_EducationRecord
      level: 5
      short_label: F4
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("EDUOSS_BLUEPRINT_DIR", str(blueprint))

    tax = load_classification_taxonomy()
    assert len(tax.sensitivity_levels) == 5
    assert len(tax.privacy_tiers) == 5
    assert tax.bi_allowed_sensitivity_tags() == frozenset({"P1_Open", "P2_Campus"})
    assert tax.tag_for_level("privacy", 4) == "F3b_Directory_Flagged"
    assert tax.openmetadata_tag_fqn("sensitivity", "P2_Campus") == "DataClass.P2_Campus"
    assert tax.openmetadata_tag_fqn("privacy", "F3b_Directory_Flagged") == "PrivacyStatus.F3b_Directory_Flagged"

    sens_tag, priv_tag = resolve_classification_tags(default_sensitivity_rank=2, default_privacy_rank=4)
    assert (sens_tag, priv_tag) == ("P2_Campus", "F3b_Directory_Flagged")

    from scripts.governance_manifest import load_governance_manifest
    from om_profiler_and_dq import is_sample_data_allowed

    assert tax.ai_allowed_sensitivity_tags() == frozenset({"P1_Open", "P2_Campus"})
    assert tax.analyst_allowed_sensitivity_tags(include_highest=False) == frozenset(
        {"P1_Open", "P2_Campus", "P3_Sensitive", "P4_HighRisk"}
    )
    assert tax.analyst_allowed_sensitivity_tags(include_highest=True) == frozenset(
        {"P1_Open", "P2_Campus", "P3_Sensitive", "P4_HighRisk", "P5_StatutoryLock"}
    )
    assert is_sample_data_allowed("P2_Campus") is True
    assert is_sample_data_allowed("P3_Sensitive") is False
    assert isinstance(load_governance_manifest(prefer_manifest=False).get_bi_eligible_models(), set)


def test_sql_guard_hardening_and_financial_ratios_null_missing_balance_sheet(tmp_path: Path) -> None:
    """Verify AST edge cases, DuckDB engine external-access lock, and NULL scores on missing balance sheet rows."""
    import eduai_engine

    # 1. Hardened AST checks: nested parenthesized vacuous filters, CTE/subquery/UNION smuggling, literal paths, forbidden functions.
    for bad_sql in (
        "SELECT * FROM main_gold.mart_ipeds_retention WHERE (1 = 0)",
        "SELECT * FROM main_gold.mart_ipeds_retention WHERE ((1 = 0))",
        "SELECT * FROM main_gold.mart_ipeds_retention WHERE (FALSE)",
        "SELECT * FROM main_gold.mart_ipeds_retention WHERE NOT TRUE",
        "SELECT * FROM main_gold.mart_ipeds_retention WHERE NOT (TRUE)",
        "SELECT * FROM main_gold.mart_ipeds_retention WHERE (1 != 1)",
        "SELECT * FROM '/etc/passwd'",
        "SELECT pragma_database_list() FROM main_gold.mart_ipeds_retention",
        "SELECT * FROM s3_read('s3://bucket/a.parquet')",
        "SELECT * FROM iceberg_scan('s3://bucket/tbl')",
        "SELECT * FROM delta_scan('/tmp/tbl')",
        "SELECT * FROM http_get('http://169.254.169.254/latest/meta-data/')",
        "SELECT getenv('PATH') FROM main_gold.mart_ipeds_retention",
        "SELECT * FROM bi.main_silver.int_person_pseudonym_crosswalk",
        "SELECT * FROM main_gold.mart_ipeds_retention UNION ALL SELECT * FROM main_silver_staging.stg_sis__students",
        "SELECT (SELECT count(*) FROM raw_sis.sis_person_identity) FROM main_gold.mart_ipeds_retention",
        "SELECT * FROM main_gold.mart_ipeds_retention; DROP TABLE main_gold.mart_ipeds_retention",
    ):
        with pytest.raises(ValueError):
            eduai_engine.validate_role_scoped_sql(bad_sql, role="provost_user")

    # Dean role must be blocked from finance marts and L3/T4 analyst outreach queue.
    for forbidden_dean_sql in (
        "SELECT * FROM main_gold.mart_net_tuition_aid",
        "SELECT * FROM main_gold.mart_financial_health_ratios",
        "SELECT * FROM main_gold.fct_scnc_outreach_queue",
    ):
        with pytest.raises(ValueError):
            eduai_engine.validate_role_scoped_sql(forbidden_dean_sql, role="dean_eng_user")

    # 2. Engine-level DuckDB lock blocks external file reads, ATTACH, COPY, and config tampering directly on connection.
    lakehouse = REPO_ROOT / "data" / "university_lakehouse.duckdb"
    if lakehouse.is_file():
        con = eduai_engine._open_role_scoped_connection("provost_user", lakehouse)
        try:
            with pytest.raises(duckdb.Error):
                con.execute("SET enable_external_access = true")
            secret_csv = tmp_path / "secret.csv"
            secret_csv.write_text("col\nsecret\n", encoding="utf-8")
            with pytest.raises(duckdb.Error):
                con.execute(f"SELECT * FROM read_csv_auto('{secret_csv}')")
            with pytest.raises(duckdb.Error):
                con.execute(f"SELECT * FROM '{secret_csv}'")
            with pytest.raises(duckdb.Error):
                con.execute(f"COPY (SELECT 1) TO '{tmp_path / 'exfil.csv'}'")
            with pytest.raises(duckdb.Error):
                con.execute(f"ATTACH '{tmp_path / 'rogue.duckdb'}' AS rogue")
        finally:
            con.close()

        # 3. Verify mart_financial_health_ratios emits NULL (not -4.0 / -1.0) when balance-sheet inputs are missing.
        db_copy = tmp_path / "fin_ratios.duckdb"
        shutil.copy(lakehouse, db_copy)
        venv_dbt = REPO_ROOT / ".venv" / "bin" / "dbt"
        dbt_cmd = str(venv_dbt) if venv_dbt.exists() else "dbt"
        proc = subprocess.run(
            [
                dbt_cmd,
                "build",
                "--threads",
                "1",
                "--target-path",
                str(tmp_path / "dbt_target"),
                "--log-path",
                str(tmp_path / "dbt_logs"),
                "--project-dir",
                str(DBT_DIR),
                "--profiles-dir",
                str(DBT_DIR),
                "--select",
                "+mart_financial_health_ratios",
            ],
            env={**os.environ, "DUCKDB_PATH": str(db_copy)},
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        fcon = duckdb.connect(str(db_copy), read_only=True)
        try:
            bad_missing = fcon.execute(
                """
                SELECT count(*)
                FROM main_gold.mart_financial_health_ratios
                WHERE balance_sheet_status <> 'AUDITED_INPUTS_PRESENT'
                  AND (nacubo_cfi_score IS NOT NULL OR ed_composite_score IS NOT NULL)
                """
            ).fetchone()
            assert bad_missing is not None and bad_missing[0] == 0
        finally:
            fcon.close()


def test_adversarial_mlflow_psi_psm_and_sensor_corner_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Adversarially probe NaN/inf PSI, extreme shifts, PSM failure modes, fail-closed retention, and unreachable MLflow."""
    from higher_ed_assessment import run_propensity_score_matching
    from ml_common import compute_population_stability_index
    from mlflow_genai import (
        aggregate_feedback_telemetry,
        eduai_trace_span,
        is_mlflow_genai_available,
        load_recipe_from_mlflow_registry,
        sanitize_prompt_for_trace,
    )
    from om_profiler_and_dq import discover_champion_mlflow_models
    from orchestration.sensors import evaluate_ml_retention_drift
    from prompt_registry import get_prompt_catalog

    # 1. PSI corner cases: NaN/inf filtering, empty rejection, constant divergence, bad parameters, zero-overlap shift.
    psi_with_nans = compute_population_stability_index(
        np.array([1.0, 2.0, 3.0, np.nan, np.inf, 4.0, 5.0]),
        np.array([1.0, 2.0, 3.0, -np.inf, 4.0, 5.0]),
    )
    assert np.isfinite(psi_with_nans) and psi_with_nans < 0.05
    assert compute_population_stability_index(np.ones(20), np.full(20, 9.0)) == 1.0
    extreme_psi = compute_population_stability_index(np.linspace(0.0, 1.0, 200), np.linspace(100.0, 200.0, 200))
    assert np.isfinite(extreme_psi) and extreme_psi > 0.20

    with pytest.raises(ValueError):
        compute_population_stability_index(np.array([np.nan, np.inf]), np.array([1.0, 2.0]))
    with pytest.raises(ValueError):
        compute_population_stability_index(np.array([1.0, 2.0]), np.array([1.0, 2.0]), n_bins=1)
    with pytest.raises(ValueError):
        compute_population_stability_index(np.array([1.0, 2.0]), np.array([1.0, 2.0]), eps=0.0)

    # 2. PSM lift corner cases: single-arm data, invalid caliper, missing covariates, non-overlapping propensities.
    one_arm = pd.DataFrame({"has_success_coach": [1] * 20, "retained_next_fall": [1] * 20, "gpa": np.linspace(2.0, 4.0, 20)})
    with pytest.raises(ValueError):
        run_propensity_score_matching(one_arm, treatment_col="has_success_coach", outcome_col="retained_next_fall", covariate_cols=("gpa",))
    with pytest.raises(ValueError):
        run_propensity_score_matching(one_arm, treatment_col="has_success_coach", outcome_col="retained_next_fall", covariate_cols=())
    with pytest.raises(ValueError):
        run_propensity_score_matching(one_arm, treatment_col="has_success_coach", outcome_col="retained_next_fall", covariate_cols=("gpa",), caliper=0.0)

    disjoint = pd.DataFrame(
        {
            "has_success_coach": [0] * 40 + [1] * 40,
            "retained_next_fall": [1] * 40 + [0] * 40,
            "gpa": np.concatenate([np.linspace(0.1, 0.5, 40), np.linspace(9.5, 10.0, 40)]),
        }
    )
    with pytest.raises(ValueError, match="Insufficient propensity-matched pairs"):
        run_propensity_score_matching(disjoint, treatment_col="has_success_coach", outcome_col="retained_next_fall", covariate_cols=("gpa",), caliper=0.001)

    # 3. Fail-closed production prompt retention: EDUOSS_ENV=production overrides 'full' -> 'redact_blocked'.
    monkeypatch.setenv("EDUOSS_ENV", "production")
    monkeypatch.setenv("EDUOSS_AI_PROMPT_RETENTION", "full")
    prod_blocked = sanitize_prompt_for_trace("Give me SSNs 123-45-6789", status="blocked")
    assert prod_blocked["prompt_retention_mode"] == "redact_blocked"
    assert prod_blocked["question_preview"] == "[REDACTED_BLOCKED_PROMPT]"

    # 4. Unreachable HTTP MLflow degrades cleanly across tracing, Prompt Registry, OpenMetadata sync, and drift sensor.
    dead_uri = "http://127.0.0.1:1"
    assert is_mlflow_genai_available(dead_uri, timeout_s=0.3) is False
    with eduai_trace_span("dead_mlflow_span", tracking_uri=dead_uri) as stub:
        stub.set_outputs({"degraded": True})
    fallback = get_prompt_catalog().get_recipe("text_to_sql")
    assert load_recipe_from_mlflow_registry("text_to_sql", fallback_recipe=fallback, tracking_uri=dead_uri) == fallback
    assert discover_champion_mlflow_models(dead_uri, mlflow_public_url="https://data.university.edu/mlflow") == []

    # 5. Malformed JSONL lines skipped safely without corrupting feedback telemetry.
    corrupt_log = tmp_path / "corrupt_traces.jsonl"
    corrupt_log.write_text(
        "{not-json}\n"
        + json.dumps({"event": "no_helpful_field"}) + "\n"
        + json.dumps({"recipe_id": "r1", "prompt_sha256": "h1", "mode": "data_sql", "model": "gemma4:26b", "helpful": True}) + "\n",
        encoding="utf-8",
    )
    rows = aggregate_feedback_telemetry(corrupt_log)
    assert len(rows) == 1 and rows[0]["helpful_rate_pct"] == 100.0

    # 6. Drift sensor boundary probes: exact threshold passes, slight excess or ECE-only degradation blocks @champion even if MLflow is down.
    at_boundary = evaluate_ml_retention_drift({"max_psi": 0.20, "score_psi": 0.15}, calibration_ece=0.08, tracking_uri=dead_uri)
    assert at_boundary["should_alert"] is False
    over_psi = evaluate_ml_retention_drift({"max_psi": 0.2001, "score_psi": 0.10}, calibration_ece=0.02, tracking_uri=dead_uri)
    assert over_psi["should_alert"] is True
    assert over_psi["champion_promotion_blocked"] is True
    assert over_psi["mlflow_logged"] is False
    over_ece = evaluate_ml_retention_drift({"max_psi": 0.05, "score_psi": 0.04}, calibration_ece=0.09, tracking_uri=dead_uri)
    assert over_ece["should_alert"] is True
    assert over_ece["champion_promotion_blocked"] is True
