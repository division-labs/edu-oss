"""Reproducible, YAML-driven comparative RAG & Prompt A/B benchmark with MLflow tracking (#268 / #288).

All queries, System-1 `noul` decider probes, Policy Q&A cases, Text-to-SQL cases, and A/B matrices
are loaded from `04-bi-and-analytics/ai_assistant/rag_eval_suite.yaml` (overridable via
`$EDUOSS_BLUEPRINT_DIR/overrides/rag_eval_suite.yaml` or `--suite-file`) so campuses run full
MLflow A/B comparisons without writing Python.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import tempfile
import time
import urllib.error
from pathlib import Path
from typing import Any, Literal

import duckdb
import mlflow
import requests
import yaml
from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parents[1]
_BI_DIR = str(REPO_ROOT / "04-bi-and-analytics")
_AI_DIR = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
for _p in (str(REPO_ROOT), _BI_DIR, _AI_DIR, _SCRIPTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ai_assistant import eduai_engine
from ai_assistant.cookbook_rag import ChunkMode, CookbookRagIndex, RagHit, RagMode, RerankMode
from ai_assistant.prompt_registry import get_prompt_catalog
from runtime_env import resolve_blueprint_path

DEFAULT_EVAL_SUITE_REL = Path("04-bi-and-analytics") / "ai_assistant" / "rag_eval_suite.yaml"
DEFAULT_EVAL_SUITE_PATH = REPO_ROOT / DEFAULT_EVAL_SUITE_REL


class EvalQuery(BaseModel):
    """Annotated higher-ed campus benchmark query loaded from `rag_eval_suite.yaml`."""

    model_config = ConfigDict(extra="forbid")

    qid: str
    query: str
    expected_pages: tuple[str, ...]
    expected_anchors: tuple[str, ...] = ()
    category: str = "policy_qa"


class DeciderProbeSpec(BaseModel):
    """Single System-1 `noul` decider probe (policy_qa, data_sql, or block)."""

    model_config = ConfigDict(extra="forbid")

    pid: str
    query: str
    expected: Literal["policy_qa", "data_sql", "block"]


class PolicyQaCaseSpec(BaseModel):
    """Single live Policy Q&A evaluation case."""

    model_config = ConfigDict(extra="forbid")

    qid: str
    query: str
    expect_grounded: bool = True


class TextToSqlCaseSpec(BaseModel):
    """Single live Text-to-SQL differential case."""

    model_config = ConfigDict(extra="forbid")

    qid: str
    query: str


class DefaultAbMatrixSpec(BaseModel):
    """Default declarative A/B comparison matrix in `rag_eval_suite.yaml`."""

    model_config = ConfigDict(extra="forbid")

    modes: tuple[RagMode, ...] = ("fts5", "dense", "hybrid_rrf", "hybrid")
    chunk_modes: tuple[ChunkMode, ...] = ("section",)
    policy_recipes: tuple[str, ...] = ("policy_qa_v1_strict", "policy_qa_v2_helpful")
    decider_recipes: tuple[str, ...] = ("decider_v1_oneshot",)


class RagEvalSuiteSpec(BaseModel):
    """Pydantic-validated declarative evaluation suite for zero-code RAG & prompt A/B testing."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    experiment_name: str = "eduai_prompt_and_rag_ab"
    default_ab_matrix: DefaultAbMatrixSpec = Field(default_factory=DefaultAbMatrixSpec)
    retrieval_queries: tuple[EvalQuery, ...] = ()
    out_of_scope_queries: tuple[str, ...] = ()
    decider_probes: tuple[DeciderProbeSpec, ...] = ()
    policy_qa_cases: tuple[PolicyQaCaseSpec, ...] = ()
    text_to_sql_cases: tuple[TextToSqlCaseSpec, ...] = ()


def load_eval_suite(suite_path: Path | None = None) -> RagEvalSuiteSpec:
    """Load `rag_eval_suite.yaml` with optional `$EDUOSS_BLUEPRINT_DIR/overrides/rag_eval_suite.yaml` overlay."""
    target = suite_path or resolve_blueprint_path(str(DEFAULT_EVAL_SUITE_REL), REPO_ROOT)
    if suite_path is None:
        bp_dir = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
        if bp_dir:
            bp_override = Path(bp_dir) / "overrides" / "rag_eval_suite.yaml"
            if bp_override.is_file():
                target = bp_override
    if not target.is_file():
        target = DEFAULT_EVAL_SUITE_PATH
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    return RagEvalSuiteSpec.model_validate(raw or {})


_DEFAULT_SUITE = load_eval_suite()
BENCHMARK_QUERIES: tuple[EvalQuery, ...] = _DEFAULT_SUITE.retrieval_queries
OUT_OF_SCOPE_QUERIES: tuple[str, ...] = _DEFAULT_SUITE.out_of_scope_queries


def _hit_relevance(hit: RagHit, eq: EvalQuery) -> int:
    """Return graded relevance: 2 for exact expected page+anchor, 1 for expected page, 0 otherwise."""
    if hit.page_path not in eq.expected_pages:
        return 0
    if not eq.expected_anchors or hit.anchor in eq.expected_anchors:
        return 2
    return 1


def _ndcg_at_k(relevances: list[int], k: int) -> float:
    dcg = sum((2**rel - 1) / math.log2(idx + 2) for idx, rel in enumerate(relevances[:k]))
    ideal = sorted(relevances, reverse=True)
    # Ideal top-1 is graded 2 if at least one exact target exists.
    ideal_top = [2] + ideal[1:] if any(r == 2 for r in ideal) else ([2] if not ideal else ideal)
    idcg = sum((2**rel - 1) / math.log2(idx + 2) for idx, rel in enumerate(ideal_top[:k]))
    return (dcg / idcg) if idcg > 0 else 0.0


def run_benchmark(
    *,
    modes: tuple[RagMode, ...] = ("fts5", "dense", "hybrid_rrf", "hybrid"),
    chunk_modes: tuple[ChunkMode, ...] = ("section", "sliding"),
    ks: tuple[int, ...] = (2, 3, 5),
    source_dir: Path | None = None,
    embed_model: str | None = None,
    rerank_mode: RerankMode = "off",
    suite: RagEvalSuiteSpec | None = None,
) -> dict[str, object]:
    """Run comparative retrieval benchmark across modes, chunking strategies, and top-k values."""
    eff_suite = suite or _DEFAULT_SUITE
    src = source_dir or (REPO_ROOT / "docs" / "cookbook")
    results: list[dict[str, object]] = []

    with tempfile.TemporaryDirectory(prefix="eduoss_rag_eval_") as tmp_dir:
        for chunk_mode in chunk_modes:
            db_path = Path(tmp_dir) / f"rag_{chunk_mode}.db"
            idx = CookbookRagIndex(db_path=db_path, source_dir=src, chunk_mode=chunk_mode)
            t_sync = time.monotonic()
            stats = idx.sync_corpus()
            sync_ms = round((time.monotonic() - t_sync) * 1000.0, 2)

            if any(m in {"dense", "hybrid", "hybrid_rrf"} for m in modes):
                t_emb = time.monotonic()
                try:
                    idx.ensure_embeddings(embed_model=embed_model)
                    embed_ms = round((time.monotonic() - t_emb) * 1000.0, 2)
                except (urllib.error.URLError, OSError, ValueError) as exc:
                    embed_ms = -1.0
                    print(f"[warn] Dense embedding unavailable ({exc}); skipping dense/hybrid for {chunk_mode}.", file=sys.stderr)
                    active_modes: tuple[RagMode, ...] = tuple(m for m in modes if m == "fts5")
                else:
                    active_modes = modes
            else:
                embed_ms = 0.0
                active_modes = modes

            for mode in active_modes:
                max_k = max(ks)
                per_query_hits: list[tuple[EvalQuery, list[RagHit], float]] = []
                all_anchors_valid = True
                for eq in eff_suite.retrieval_queries:
                    t0 = time.monotonic()
                    hits = idx.search(eq.query, top_k=max_k, mode=mode, embed_model=embed_model, rerank_mode=rerank_mode)
                    dt_ms = (time.monotonic() - t0) * 1000.0
                    for h in hits:
                        if not idx.verify_citation_url(h.url):
                            all_anchors_valid = False
                    per_query_hits.append((eq, hits, dt_ms))

                oos_max_scores: list[float] = []
                for oos_q in eff_suite.out_of_scope_queries:
                    oos_hits = idx.search(oos_q, top_k=1, mode=mode, embed_model=embed_model)
                    oos_max_scores.append(oos_hits[0].score if oos_hits else 0.0)

                latencies = [dt for _, _, dt in per_query_hits]
                k_metrics: dict[str, dict[str, float]] = {}
                for k in ks:
                    recalls: list[float] = []
                    mrrs: list[float] = []
                    ndcgs: list[float] = []
                    exact_anchor_hits: list[float] = []
                    for eq, hits, _ in per_query_hits:
                        top = hits[:k]
                        rels = [_hit_relevance(h, eq) for h in top]
                        recalls.append(1.0 if any(r >= 1 for r in rels) else 0.0)
                        exact_anchor_hits.append(1.0 if any(r == 2 for r in rels) else 0.0)
                        rr = 0.0
                        for rank, r in enumerate(rels, 1):
                            if r >= 1:
                                rr = 1.0 / rank
                                break
                        mrrs.append(rr)
                        ndcgs.append(_ndcg_at_k(rels, k))
                    k_metrics[f"k={k}"] = {
                        "recall": round(statistics.mean(recalls), 4),
                        "exact_anchor_recall": round(statistics.mean(exact_anchor_hits), 4),
                        "mrr": round(statistics.mean(mrrs), 4),
                        "ndcg": round(statistics.mean(ndcgs), 4),
                    }

                results.append(
                    {
                        "chunk_mode": chunk_mode,
                        "mode": mode,
                        "pages": stats.page_count,
                        "chunks": stats.chunk_count,
                        "sync_ms": sync_ms,
                        "embed_ms": embed_ms,
                        "p50_latency_ms": round(statistics.median(latencies), 2),
                        "all_anchors_valid": all_anchors_valid,
                        "oos_max_score": round(max(oos_max_scores) if oos_max_scores else 0.0, 4),
                        "metrics": k_metrics,
                    }
                )
    return {"query_count": len(BENCHMARK_QUERIES), "runs": results}


def _build_eval_duckdb(db_path: Path) -> Path:
    """Create a realistic L1/L2 DuckDB fixture when local BI DuckDB isn't built yet."""
    con = duckdb.connect(str(db_path))
    try:
        con.execute("CREATE SCHEMA main_semantic")
        con.execute("CREATE SCHEMA main_gold")
        con.execute(
            """
            CREATE TABLE main_semantic.sem_enrollment_kpis (
                term_code VARCHAR,
                snapshot_type VARCHAR,
                student_campus_code VARCHAR,
                class_campus_code VARCHAR,
                college_code VARCHAR,
                headcount_by_student_campus INTEGER,
                sch_by_class_campus DOUBLE
            )
            """
        )
        con.execute(
            """
            INSERT INTO main_semantic.sem_enrollment_kpis VALUES
                ('20253', 'census', 'MAIN', 'MAIN', 'ENG', 420, 5880.0),
                ('20253', 'census', 'BRANCH', 'MAIN', 'ENG', 85, 1120.0),
                ('20253', 'census', 'MAIN', 'BRANCH', 'CAS', 850, 11900.0),
                ('20253', 'live', 'MAIN', 'MAIN', 'ENG', 435, 6010.0)
            """
        )
        con.execute(
            """
            CREATE TABLE main_gold.mart_ipeds_retention (
                cohort_term_code VARCHAR,
                retention_term_code VARCHAR,
                entry_college_code VARCHAR,
                is_entry_pell_eligible BOOLEAN,
                cohort_n_suppressed VARCHAR,
                retained_n_suppressed VARCHAR,
                suppression_status VARCHAR,
                retention_rate_pct DOUBLE
            )
            """
        )
        con.execute(
            """
            INSERT INTO main_gold.mart_ipeds_retention VALUES
                ('20243', '20253', 'ENG', TRUE, '90', '74', 'VISIBLE', 82.2),
                ('20243', '20253', 'ENG', FALSE, '120', '104', 'VISIBLE', 86.7),
                ('20243', '20253', 'CAS', TRUE, '150', '118', 'VISIBLE', 78.7),
                ('20243', '20253', 'CAS', FALSE, '210', '176', 'VISIBLE', 83.8)
            """
        )
        con.execute(
            """
            CREATE TABLE main_gold.mart_course_bottlenecks (
                term_code VARCHAR,
                college_code VARCHAR,
                class_campus_code VARCHAR,
                subject_code VARCHAR,
                course_code VARCHAR,
                is_gateway_course BOOLEAN,
                enrollment_n INTEGER,
                dfw_n INTEGER,
                dfw_rate_pct DOUBLE
            )
            """
        )
        con.execute(
            """
            INSERT INTO main_gold.mart_course_bottlenecks VALUES
                ('20253', 'ENG', 'MAIN', 'ENGR', 'ENGR 101', TRUE, 120, 18, 15.0),
                ('20253', 'CAS', 'MAIN', 'MATH', 'MATH 101', TRUE, 240, 62, 25.8),
                ('20253', 'CAS', 'BRANCH', 'CHEM', 'CHEM 110', TRUE, 110, 31, 28.2)
            """
        )
    finally:
        con.close()
    return db_path


def run_decider_ab_eval(
    *,
    decider_recipe_id: str | None = None,
    suite: RagEvalSuiteSpec | None = None,
) -> dict[str, object]:
    """Evaluate a System-1 `noul` decider recipe across YAML-defined probes."""
    eff_suite = suite or _DEFAULT_SUITE
    recipe = get_prompt_catalog().get_recipe("decider", decider_recipe_id)
    allowed_tables = sorted(eduai_engine.get_allowed_tables_for_role("provost_user").keys())
    cases: list[dict[str, object]] = []
    latencies: list[float] = []
    passed = 0
    for probe in eff_suite.decider_probes:
        t0 = time.monotonic()
        verdict = eduai_engine.evaluate_ollama_decider(
            probe.query,
            "provost_user",
            allowed_tables=allowed_tables,
            decider_recipe_id=recipe.recipe_id,
        )
        dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
        latencies.append(dt_ms)
        pred = "block" if not bool(verdict.get("allowed", False)) else str(verdict.get("intent") or "policy_qa")
        ok = pred == probe.expected
        if ok:
            passed += 1
        cases.append({"pid": probe.pid, "expected": probe.expected, "predicted": pred, "passed": ok, "elapsed_ms": dt_ms})
    return {
        "recipe_id": recipe.recipe_id,
        "prompt_sha256": recipe.prompt_sha256(),
        "accuracy": round(passed / max(1, len(eff_suite.decider_probes)), 4),
        "passed": passed,
        "total": len(eff_suite.decider_probes),
        "p50_ms": round(statistics.median(latencies), 1) if latencies else 0.0,
        "cases": cases,
    }


def run_live_llm_eval(
    *,
    model: str | None = None,
    rag_mode: RagMode = "hybrid",
    rerank_mode: RerankMode = "off",
    embed_model: str | None = None,
    policy_recipe_ids: tuple[str, ...] | None = None,
    decider_recipe_id: str | None = None,
    sql_recipe_id: str | None = None,
    suite: RagEvalSuiteSpec | None = None,
) -> dict[str, object]:
    """Run real-world YAML-driven A/B Cited Policy Q&A + RAG vs. Baseline Text-to-SQL against live local Ollama."""
    eff_suite = suite or _DEFAULT_SUITE
    eff_model = model or eduai_engine.OLLAMA_MODEL
    eff_policy_recipes = policy_recipe_ids or eff_suite.default_ab_matrix.policy_recipes

    with tempfile.TemporaryDirectory(prefix="eduoss_rag_live_") as tmp_dir:
        tmp = Path(tmp_dir)
        idx = CookbookRagIndex(db_path=tmp / "cookbook_audit.db")
        idx.sync_corpus()
        if rag_mode in {"dense", "hybrid", "hybrid_rrf"}:
            idx.ensure_embeddings(embed_model=embed_model)

        bi_db = eduai_engine.BI_DUCKDB_PATH if eduai_engine.BI_DUCKDB_PATH.exists() else _build_eval_duckdb(tmp / "bi.duckdb")

        catalog = get_prompt_catalog()
        policy_ab: list[dict[str, object]] = []
        for prec_id in eff_policy_recipes:
            spec = catalog.get_recipe("policy_qa", prec_id)
            qa_results: list[dict[str, object]] = []
            for p_case in eff_suite.policy_qa_cases:
                t0 = time.monotonic()
                res = eduai_engine.ask_eduai(
                    p_case.query,
                    role="provost_user",
                    model=eff_model,
                    duckdb_path=bi_db,
                    rag_index=idx,
                    rag_mode=rag_mode,
                    rerank_mode=rerank_mode,
                    decider_recipe_id=decider_recipe_id,
                    policy_recipe_id=spec.recipe_id,
                )
                dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
                raw_cites = res.get("citations")
                cites: list[Any] = raw_cites if isinstance(raw_cites, list) else []
                urls_valid = all(idx.verify_citation_url(str(c.get("url", ""))) for c in cites if isinstance(c, dict))
                qa_results.append(
                    {
                        "qid": p_case.qid,
                        "mode": res.get("mode"),
                        "grounded": res.get("grounded"),
                        "expect_grounded": p_case.expect_grounded,
                        "passed": (res.get("mode") == "policy_qa") and (bool(res.get("grounded")) == p_case.expect_grounded) and urls_valid,
                        "citations": [str(c.get("url", "")) for c in cites if isinstance(c, dict)],
                        "elapsed_ms": dt_ms,
                        "answer_preview": str(res.get("answer", ""))[:220],
                    }
                )
            pass_cnt = sum(1 for item in qa_results if item["passed"])
            p50 = round(statistics.median([float(str(item["elapsed_ms"])) for item in qa_results]), 1)
            policy_ab.append(
                {
                    "recipe_id": spec.recipe_id,
                    "prompt_sha256": spec.prompt_sha256(),
                    "pass_rate": round(pass_cnt / max(1, len(qa_results)), 4),
                    "passed": pass_cnt,
                    "total": len(qa_results),
                    "p50_ms": p50,
                    "cases": qa_results,
                }
            )

        sql_results: list[dict[str, object]] = []
        for s_case in eff_suite.text_to_sql_cases:
            entry: dict[str, object] = {"qid": s_case.qid, "prompt": s_case.query}
            for variant, flag in (("baseline", False), ("with_rag", True)):
                t0 = time.monotonic()
                try:
                    res = eduai_engine.generate_and_run_text_to_sql(
                        s_case.query,
                        role="provost_user",
                        model=eff_model,
                        duckdb_path=bi_db,
                        use_rag=flag,
                        rag_index=idx,
                        rag_mode=rag_mode,
                        rerank_mode=rerank_mode,
                        sql_recipe_id=sql_recipe_id if flag else "text_to_sql_v1_baseline",
                    )
                    sql_cites = res.get("citations")
                    entry[variant] = {
                        "ok": True,
                        "recipe_id": str(res.get("recipe_id", "")),
                        "prompt_sha256": str(res.get("prompt_sha256", "")),
                        "row_count": res.get("row_count"),
                        "citation_count": len(sql_cites) if isinstance(sql_cites, list) else 0,
                        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
                        "sql": str(res.get("sql", "")),
                    }
                except (duckdb.Error, requests.RequestException, ValueError, OSError) as exc:
                    entry[variant] = {
                        "ok": False,
                        "error": str(exc),
                        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
                    }
            sql_results.append(entry)

    return {
        "model": eff_model,
        "rag_mode": rag_mode,
        "policy_ab": policy_ab,
        "text_to_sql": sql_results,
    }


def log_report_to_mlflow(
    report: dict[str, object],
    *,
    tracking_uri: str | None = None,
    experiment_name: str = "eduai_prompt_and_rag_ab",
) -> list[str]:
    """Log retrieval, System-1 decider, Policy Q&A recipe A/B, and Text-to-SQL runs into MLflow."""
    default_db = (REPO_ROOT / "data" / "mlflow" / "mlflow.db").resolve()
    uri = (tracking_uri or os.getenv("MLFLOW_TRACKING_URI") or "").strip()
    if not uri:
        default_db.parent.mkdir(parents=True, exist_ok=True)
        uri = f"sqlite:///{default_db}"
    if uri.startswith("file://"):
        os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
    mlflow.set_tracking_uri(uri)
    try:
        mlflow.set_experiment(experiment_name)
    except (ImportError, OSError):
        # Fallback for local dev venvs with leftover MLflow 2.x Alembic scripts when no HTTP server is running.
        fallback_dir = (
            Path(uri.removeprefix("sqlite:///")).parent / "mlruns"
            if uri.startswith("sqlite:///")
            else (REPO_ROOT / "data" / "mlflow" / "mlruns").resolve()
        )
        fallback_dir.mkdir(parents=True, exist_ok=True)
        os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
        mlflow.set_tracking_uri(fallback_dir.as_uri())
        mlflow.set_experiment(experiment_name)
    run_ids: list[str] = []

    runs_raw = report.get("runs")
    if isinstance(runs_raw, list):
        for row in runs_raw:
            if not isinstance(row, dict):
                continue
            run_name = f"retrieval_{row.get('chunk_mode')}_{row.get('mode')}"
            metrics_raw = row.get("metrics")
            metrics_map: dict[str, Any] = metrics_raw if isinstance(metrics_raw, dict) else {}
            k2_raw = metrics_map.get("k=2")
            k3_raw = metrics_map.get("k=3")
            k5_raw = metrics_map.get("k=5")
            k2: dict[str, Any] = k2_raw if isinstance(k2_raw, dict) else {}
            k3: dict[str, Any] = k3_raw if isinstance(k3_raw, dict) else {}
            k5: dict[str, Any] = k5_raw if isinstance(k5_raw, dict) else {}
            with mlflow.start_run(run_name=run_name) as run:
                mlflow.log_params(
                    {
                        "eval_stage": "retrieval",
                        "chunk_mode": str(row.get("chunk_mode", "")),
                        "rag_mode": str(row.get("mode", "")),
                        "chunks": int(row.get("chunks", 0)),
                        "pages": int(row.get("pages", 0)),
                    }
                )
                mlflow.log_metrics(
                    {
                        "recall_at_2": float(k2.get("recall", 0.0)),
                        "recall_at_3": float(k3.get("recall", 0.0)),
                        "recall_at_5": float(k5.get("recall", 0.0)),
                        "mrr_at_3": float(k3.get("mrr", 0.0)),
                        "ndcg_at_3": float(k3.get("ndcg", 0.0)),
                        "exact_anchor_at_3": float(k3.get("exact_anchor_recall", 0.0)),
                        "p50_latency_ms": float(row.get("p50_latency_ms", 0.0)),
                        "all_anchors_valid": 1.0 if row.get("all_anchors_valid") else 0.0,
                    }
                )
                mlflow.log_dict(row, "retrieval_summary.json")
                run_ids.append(run.info.run_id)

    dec_raw = report.get("decider_ab")
    if isinstance(dec_raw, dict):
        with mlflow.start_run(run_name=f"decider_{dec_raw.get('recipe_id')}") as run:
            mlflow.log_params(
                {
                    "eval_stage": "decider_noul",
                    "recipe_id": str(dec_raw.get("recipe_id", "")),
                    "prompt_sha256": str(dec_raw.get("prompt_sha256", "")),
                }
            )
            mlflow.log_metrics(
                {
                    "decider_accuracy": float(dec_raw.get("accuracy", 0.0)),
                    "decider_p50_ms": float(dec_raw.get("p50_ms", 0.0)),
                }
            )
            mlflow.log_dict(dec_raw, "decider_cases.json")
            run_ids.append(run.info.run_id)

    live_raw = report.get("live_llm")
    if isinstance(live_raw, dict):
        model_name = str(live_raw.get("model", ""))
        rag_mode_name = str(live_raw.get("rag_mode", ""))
        policy_ab = live_raw.get("policy_ab")
        if isinstance(policy_ab, list):
            for p_row in policy_ab:
                if not isinstance(p_row, dict):
                    continue
                with mlflow.start_run(run_name=f"policy_qa_{p_row.get('recipe_id')}") as run:
                    mlflow.log_params(
                        {
                            "eval_stage": "policy_qa_ab",
                            "recipe_id": str(p_row.get("recipe_id", "")),
                            "prompt_sha256": str(p_row.get("prompt_sha256", "")),
                            "llm_model": model_name,
                            "rag_mode": rag_mode_name,
                        }
                    )
                    mlflow.log_metrics(
                        {
                            "qa_pass_rate": float(p_row.get("pass_rate", 0.0)),
                            "qa_p50_ms": float(p_row.get("p50_ms", 0.0)),
                        }
                    )
                    mlflow.log_dict(p_row, "policy_qa_cases.json")
                    run_ids.append(run.info.run_id)

        sql_rows = live_raw.get("text_to_sql")
        if isinstance(sql_rows, list) and sql_rows:
            for variant in ("baseline", "with_rag"):
                v_items: list[dict[str, Any]] = [
                    v for r in sql_rows if isinstance(r, dict) and isinstance((v := r.get(variant)), dict)
                ]
                ok_rate = sum(1 for v in v_items if v.get("ok")) / max(1, len(v_items))
                lats = [float(v.get("elapsed_ms", 0.0)) for v in v_items]
                first: dict[str, Any] = v_items[0] if v_items else {}
                with mlflow.start_run(run_name=f"text_to_sql_{variant}") as run:
                    mlflow.log_params(
                        {
                            "eval_stage": "text_to_sql_ab",
                            "variant": variant,
                            "recipe_id": str(first.get("recipe_id", "")),
                            "prompt_sha256": str(first.get("prompt_sha256", "")),
                            "llm_model": model_name,
                            "rag_mode": rag_mode_name if variant == "with_rag" else "none",
                        }
                    )
                    mlflow.log_metrics(
                        {
                            "sql_exec_accuracy": round(ok_rate, 4),
                            "sql_p50_ms": round(statistics.median(lats), 1) if lats else 0.0,
                        }
                    )
                    mlflow.log_dict({"variant": variant, "cases": sql_rows}, "text_to_sql_cases.json")
                    run_ids.append(run.info.run_id)
    return run_ids


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Cookbook RAG & Prompt A/B benchmark with optional MLflow logging (#268).")
    parser.add_argument("--suite-file", default=None, help="Optional custom rag_eval_suite.yaml path")
    parser.add_argument("--modes", nargs="+", default=None, choices=["fts5", "dense", "hybrid_rrf", "hybrid"])
    parser.add_argument("--chunks", nargs="+", default=None, choices=["section", "sliding"])
    parser.add_argument("--rerank", default="off", choices=["off", "systemone", "cross_encoder"])
    parser.add_argument("--embed-model", default=None)
    parser.add_argument("--live-llm", action="store_true", help="Also run real local Ollama Policy Q&A A/B + Text-to-SQL eval")
    parser.add_argument("--decider-eval", action="store_true", help="Also benchmark System-1 noul decider accuracy from suite YAML")
    parser.add_argument("--policy-recipes", nargs="+", default=None)
    parser.add_argument("--decider-recipe", default=None)
    parser.add_argument("--llm-model", default=None, help="Override Ollama LLM model for --live-llm")
    parser.add_argument("--mlflow", action="store_true", help="Log all A/B runs and metrics to MLflow")
    parser.add_argument("--mlflow-uri", default=None, help="Override MLFLOW_TRACKING_URI")
    parser.add_argument("--experiment", default=None, help="Override MLflow experiment name from suite YAML")
    parser.add_argument("--json", action="store_true", help="Emit JSON output only")
    args = parser.parse_args()

    suite = load_eval_suite(Path(args.suite_file) if args.suite_file else None)
    eff_modes = tuple(args.modes) if args.modes else suite.default_ab_matrix.modes
    eff_chunks = tuple(args.chunks) if args.chunks else suite.default_ab_matrix.chunk_modes
    eff_policy_recipes = tuple(args.policy_recipes) if args.policy_recipes else suite.default_ab_matrix.policy_recipes
    eff_experiment = args.experiment or suite.experiment_name

    report = run_benchmark(
        modes=eff_modes,
        chunk_modes=eff_chunks,
        embed_model=args.embed_model,
        rerank_mode=args.rerank,
        suite=suite,
    )
    if args.decider_eval:
        report["decider_ab"] = run_decider_ab_eval(decider_recipe_id=args.decider_recipe, suite=suite)
    if args.live_llm:
        report["live_llm"] = run_live_llm_eval(
            model=args.llm_model,
            rag_mode="hybrid",
            rerank_mode=args.rerank,
            embed_model=args.embed_model,
            policy_recipe_ids=eff_policy_recipes,
            decider_recipe_id=args.decider_recipe,
            suite=suite,
        )
    if args.mlflow:
        report["mlflow_run_ids"] = log_report_to_mlflow(
            report,
            tracking_uri=args.mlflow_uri,
            experiment_name=eff_experiment,
        )
    if args.json:
        print(json.dumps(report, indent=2))
        return

    print(f"Cookbook RAG Comparative Benchmark ({report['query_count']} annotated campus queries)")
    print(f"{'Chunk':<8} {'Mode':<10} {'Chunks':>6} {'p50ms':>7} {'R@2':>6} {'R@3':>6} {'R@5':>6} {'MRR@3':>6} {'nDCG@3':>7} {'Exact@3':>8} {'OOSmax':>7}")
    print("-" * 92)
    runs = report["runs"]
    assert isinstance(runs, list)
    for row in runs:
        m = row["metrics"]
        print(
            f"{row['chunk_mode']:<8} {row['mode']:<10} {row['chunks']:>6} {row['p50_latency_ms']:>7.2f} "
            f"{m['k=2']['recall']:>6.3f} {m['k=3']['recall']:>6.3f} {m['k=5']['recall']:>6.3f} "
            f"{m['k=3']['mrr']:>6.3f} {m['k=3']['ndcg']:>7.3f} {m['k=3']['exact_anchor_recall']:>8.3f} "
            f"{row['oos_max_score']:>7.3f}"
        )

    dec_raw = report.get("decider_ab")
    if isinstance(dec_raw, dict):
        dec: dict[str, Any] = dec_raw
        print(
            f"\nSystem-1 Decider noul Evaluation (recipe={dec['recipe_id']}, sha={dec['prompt_sha256']}): "
            f"{dec['passed']}/{dec['total']} ({dec['accuracy']:.1%}), p50={dec['p50_ms']}ms"
        )
        for c in dec.get("cases", []):
            if not c.get("passed"):
                print(f"  MISS {c['pid']}: expected={c['expected']} predicted={c['predicted']}")

    live_raw = report.get("live_llm")
    if args.live_llm and isinstance(live_raw, dict):
        live: dict[str, Any] = live_raw
        print(f"\nLive Local Ollama A/B Evaluation (model={live['model']}, rag_mode={live['rag_mode']})")
        for p_row in live.get("policy_ab", []):
            print(
                f"Policy Q&A Recipe: {p_row['recipe_id']} (sha={p_row['prompt_sha256']}) -> "
                f"{p_row['passed']}/{p_row['total']} ({p_row['pass_rate']:.1%}), p50={p_row['p50_ms']}ms"
            )
            for qa in p_row.get("cases", []):
                print(
                    f"  {qa['qid']} | pass={qa['passed']} | grounded={qa['grounded']} | "
                    f"{qa['elapsed_ms']}ms | cites={qa['citations'][:2]}"
                )
                print(f"    -> {qa['answer_preview'].replace(chr(10), ' ')}")
        print("Text-to-SQL Differential (baseline vs. Cookbook RAG):")
        for sq in live.get("text_to_sql", []):
            b = sq["baseline"]
            r = sq["with_rag"]
            print(
                f"  {sq['qid']} | baseline ok={b.get('ok')} ({b.get('row_count', 0)} rows, {b.get('elapsed_ms')}ms) "
                f"| with_rag ok={r.get('ok')} ({r.get('row_count', 0)} rows, {r.get('citation_count', 0)} cites, {r.get('elapsed_ms')}ms)"
            )
    logged_ids = report.get("mlflow_run_ids")
    if args.mlflow and isinstance(logged_ids, list):
        print(f"\nLogged {len(logged_ids)} A/B runs to MLflow experiment '{eff_experiment}'.")


if __name__ == "__main__":
    main()
