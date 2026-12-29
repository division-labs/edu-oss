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
    """Load and validate the declarative RAG and prompt A/B evaluation suite.

    Resolves the suite YAML from an explicit path, a campus blueprint override
    under `$EDUOSS_BLUEPRINT_DIR/overrides/rag_eval_suite.yaml`, or the
    repository default so institutions can customize probes without editing code.

    Args:
        suite_path: Optional explicit path to a `rag_eval_suite.yaml` file.
            When omitted, blueprint resolution and override lookup are used.

    Returns:
        Validated `RagEvalSuiteSpec` containing retrieval queries, decider
        probes, Policy Q&A cases, Text-to-SQL cases, and the default A/B matrix.
    """
    # Resolve explicit CLI path or fall back to blueprint-aware default resolution.
    target = suite_path or resolve_blueprint_path(str(DEFAULT_EVAL_SUITE_REL), REPO_ROOT)
    if suite_path is None:
        # Allow campus blueprints to overlay custom probes without forking repo YAML.
        bp_dir = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
        if bp_dir:
            bp_override = Path(bp_dir) / "overrides" / "rag_eval_suite.yaml"
            # Activate the blueprint overlay only when an override YAML actually exists.
            if bp_override.is_file():
                target = bp_override
    # Fall back to the canonical repository suite if no override file exists on disk.
    if not target.is_file():
        target = DEFAULT_EVAL_SUITE_PATH
    # Parse YAML and enforce strict Pydantic schema validation (forbidding unknown keys).
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    return RagEvalSuiteSpec.model_validate(raw or {})


_DEFAULT_SUITE = load_eval_suite()
BENCHMARK_QUERIES: tuple[EvalQuery, ...] = _DEFAULT_SUITE.retrieval_queries
OUT_OF_SCOPE_QUERIES: tuple[str, ...] = _DEFAULT_SUITE.out_of_scope_queries


def _hit_relevance(hit: RagHit, eq: EvalQuery) -> int:
    """Compute graded relevance for a single retrieved cookbook chunk.

    Grades each hit on a 0-2 scale so nDCG@K rewards exact section-anchor
    retrieval over coarser page-level matches.

    Args:
        hit: Retrieved cookbook chunk containing `page_path` and `anchor`.
        eq: Annotated benchmark query specifying expected pages and anchors.

    Returns:
        Graded relevance score: 2 for an expected page and exact anchor match
        (or when no anchors are specified), 1 for an expected page with a
        different anchor, and 0 for an unrelated page.
    """
    # Reject chunks whose page path is outside the query's annotated target pages.
    if hit.page_path not in eq.expected_pages:
        return 0
    # Award top grade (2) when the exact section anchor matches or no anchor is constrained.
    if not eq.expected_anchors or hit.anchor in eq.expected_anchors:
        return 2
    # Award partial grade (1) when the right policy page was retrieved at another section.
    return 1


def _ndcg_at_k(relevances: list[int], k: int) -> float:
    """Compute Normalized Discounted Cumulative Gain at cutoff `k`.

    Normalizes observed DCG against an ideal ranking whose top slot is anchored
    at relevance grade 2 whenever an exact target exists, ensuring scores stay
    bounded in `[0.0, 1.0]` even when a retriever misses the exact anchor.

    Args:
        relevances: Ordered list of graded relevance labels (0, 1, or 2) for
            the retrieved hits.
        k: Maximum rank cutoff to include in the cumulative gain sum.

    Returns:
        nDCG@K score in `[0.0, 1.0]`, or `0.0` when ideal DCG is zero.
    """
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
    """Run comparative retrieval benchmark across modes, chunking strategies, and top-k values.

    Builds an isolated temporary SQLite RAG index per chunking strategy so
    ingestion timing, embedding coverage, citation anchor validity, out-of-scope
    score ceilings, and Hit@K / MRR@K / nDCG@K metrics are measured cleanly.

    Args:
        modes: Retrieval modes to evaluate (for example `fts5`, `dense`,
            `hybrid_rrf`, or `hybrid`).
        chunk_modes: Cookbook chunking strategies to compare (`section`, `sliding`).
        ks: Rank cutoffs at which Recall@K, exact-anchor Recall@K, MRR@K, and
            nDCG@K are computed.
        source_dir: Optional directory of cookbook Markdown docs. Defaults to
            `docs/cookbook`.
        embed_model: Optional Ollama embedding model override for dense/hybrid runs.
        rerank_mode: Post-retrieval reranking strategy (`off`, `systemone`, or
            `cross_encoder`).
        suite: Optional preloaded `RagEvalSuiteSpec`. Defaults to the repo suite.

    Returns:
        Dictionary containing `query_count` and a `runs` list with per-mode
        corpus stats, latency, anchor validity, OOS ceiling, and cutoff metrics.
    """
    # Resolve effective evaluation suite, cookbook root, and run-results collector.
    eff_suite = suite or _DEFAULT_SUITE
    src = source_dir or (REPO_ROOT / "docs" / "cookbook")
    results: list[dict[str, object]] = []

    # Isolate each chunking strategy in a disposable temp directory to avoid stale cache bleed.
    with tempfile.TemporaryDirectory(prefix="eduoss_rag_eval_") as tmp_dir:
        for chunk_mode in chunk_modes:
            # Build a fresh cookbook index for the current chunking strategy.
            db_path = Path(tmp_dir) / f"rag_{chunk_mode}.db"
            idx = CookbookRagIndex(db_path=db_path, source_dir=src, chunk_mode=chunk_mode)
            # Time Markdown chunking and FTS5 sync separately from query latency.
            t_sync = time.monotonic()
            stats = idx.sync_corpus()
            sync_ms = round((time.monotonic() - t_sync) * 1000.0, 2)

            # Precompute dense embeddings only when vector or hybrid modes are requested.
            if any(m in {"dense", "hybrid", "hybrid_rrf"} for m in modes):
                t_emb = time.monotonic()
                try:
                    # Measure one-time embedding backfill latency for the active chunk mode.
                    idx.ensure_embeddings(embed_model=embed_model)
                    embed_ms = round((time.monotonic() - t_emb) * 1000.0, 2)
                except (urllib.error.URLError, OSError, ValueError) as exc:
                    # Degrade gracefully to lexical FTS5 when the local embedding service is offline.
                    embed_ms = -1.0
                    print(f"[warn] Dense embedding unavailable ({exc}); skipping dense/hybrid for {chunk_mode}.", file=sys.stderr)
                    active_modes: tuple[RagMode, ...] = tuple(m for m in modes if m == "fts5")
                else:
                    active_modes = modes
            else:
                # Skip embedding setup altogether when only lexical FTS5 is benchmarked.
                embed_ms = 0.0
                active_modes = modes

            for mode in active_modes:
                # Fetch up to max(ks) once per query so all K cutoffs evaluate identical rankings.
                max_k = max(ks)
                per_query_hits: list[tuple[EvalQuery, list[RagHit], float]] = []
                all_anchors_valid = True
                for eq in eff_suite.retrieval_queries:
                    # Time retrieval per annotated campus query to compute median search latency.
                    t0 = time.monotonic()
                    hits = idx.search(eq.query, top_k=max_k, mode=mode, embed_model=embed_model, rerank_mode=rerank_mode)
                    dt_ms = (time.monotonic() - t0) * 1000.0
                    # Verify every returned citation URL maps to a real indexed cookbook anchor.
                    for h in hits:
                        if not idx.verify_citation_url(h.url):
                            all_anchors_valid = False
                    per_query_hits.append((eq, hits, dt_ms))

                # Probe out-of-scope queries to measure the worst-case false-positive similarity score.
                oos_max_scores: list[float] = []
                for oos_q in eff_suite.out_of_scope_queries:
                    oos_hits = idx.search(oos_q, top_k=1, mode=mode, embed_model=embed_model)
                    oos_max_scores.append(oos_hits[0].score if oos_hits else 0.0)

                # Collect per-query latencies and evaluate ranking quality at each requested cutoff K.
                latencies = [dt for _, _, dt in per_query_hits]
                k_metrics: dict[str, dict[str, float]] = {}
                for k in ks:
                    # Initialize per-cutoff metric accumulators across all benchmark queries.
                    recalls: list[float] = []
                    mrrs: list[float] = []
                    ndcgs: list[float] = []
                    exact_anchor_hits: list[float] = []
                    # Score each query against the top-K prefix of its cached hit list.
                    for eq, hits, _ in per_query_hits:
                        # Slice cached hits to cutoff K and grade each hit on the 0-2 relevance scale.
                        top = hits[:k]
                        rels = [_hit_relevance(h, eq) for h in top]
                        # Compute binary page recall (Hit@K) and strict exact-anchor Hit@K.
                        recalls.append(1.0 if any(r >= 1 for r in rels) else 0.0)
                        exact_anchor_hits.append(1.0 if any(r == 2 for r in rels) else 0.0)
                        # Compute Reciprocal Rank from the first relevant page hit within top K.
                        rr = 0.0
                        for rank, r in enumerate(rels, 1):
                            # Stop at the highest-ranked relevant page so MRR reflects top-hit precision.
                            if r >= 1:
                                rr = 1.0 / rank
                                break
                        # Store per-query reciprocal rank and graded nDCG@K.
                        mrrs.append(rr)
                        ndcgs.append(_ndcg_at_k(rels, k))
                    # Average all retrieval metrics across queries for the current cutoff K.
                    k_metrics[f"k={k}"] = {
                        "recall": round(statistics.mean(recalls), 4),
                        "exact_anchor_recall": round(statistics.mean(exact_anchor_hits), 4),
                        # Record rank-sensitive MRR and graded nDCG alongside binary recall.
                        "mrr": round(statistics.mean(mrrs), 4),
                        "ndcg": round(statistics.mean(ndcgs), 4),
                    }

                # Append the structured benchmark record for CLI rendering and MLflow logging.
                results.append(
                    {
                        "chunk_mode": chunk_mode,
                        "mode": mode,
                        "pages": stats.page_count,
                        # Include corpus size and ingestion timings alongside query performance.
                        "chunks": stats.chunk_count,
                        "sync_ms": sync_ms,
                        "embed_ms": embed_ms,
                        "p50_latency_ms": round(statistics.median(latencies), 2),
                        # Record citation integrity, OOS ceiling, and cutoff metric dictionary.
                        "all_anchors_valid": all_anchors_valid,
                        "oos_max_score": round(max(oos_max_scores) if oos_max_scores else 0.0, 4),
                        "metrics": k_metrics,
                    }
                )
    # Return total query count together with all evaluated (chunk_mode, mode) runs.
    return {"query_count": len(BENCHMARK_QUERIES), "runs": results}


def _build_eval_duckdb(db_path: Path) -> Path:
    """Create a realistic ephemeral Gold and Semantic DuckDB fixture for Text-to-SQL eval.

    Allows `--live-llm` benchmarks to execute valid SQL against canonical
    higher-ed marts (`sem_enrollment_kpis`, `mart_ipeds_retention`, and
    `mart_course_bottlenecks`) even when a full local dbt build has not run.

    Args:
        db_path: Filesystem path where the temporary DuckDB database is created.

    Returns:
        Path to the populated DuckDB fixture file.
    """
    # Open a disposable DuckDB connection and create the semantic and gold schemas.
    con = duckdb.connect(str(db_path))
    try:
        con.execute("CREATE SCHEMA main_semantic")
        con.execute("CREATE SCHEMA main_gold")
        # Create the enrollment KPI semantic table distinguishing census vs. live snapshots and campus attribution.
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
        # Seed multi-campus census and live rows so Text-to-SQL filter accuracy is exercised.
        con.execute(
            """
            INSERT INTO main_semantic.sem_enrollment_kpis VALUES
                ('20253', 'census', 'MAIN', 'MAIN', 'ENG', 420, 5880.0),
                ('20253', 'census', 'BRANCH', 'MAIN', 'ENG', 85, 1120.0),
                ('20253', 'census', 'MAIN', 'BRANCH', 'CAS', 850, 11900.0),
                ('20253', 'live', 'MAIN', 'MAIN', 'ENG', 435, 6010.0)
            """
        )
        # Create the IPEDS retention gold mart with Pell eligibility and FERPA suppression columns.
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
        # Seed visible Pell and non-Pell cohorts across colleges to support retention gap queries.
        con.execute(
            """
            INSERT INTO main_gold.mart_ipeds_retention VALUES
                ('20243', '20253', 'ENG', TRUE, '90', '74', 'VISIBLE', 82.2),
                ('20243', '20253', 'ENG', FALSE, '120', '104', 'VISIBLE', 86.7),
                ('20243', '20253', 'CAS', TRUE, '150', '118', 'VISIBLE', 78.7),
                ('20243', '20253', 'CAS', FALSE, '210', '176', 'VISIBLE', 83.8)
            """
        )
        # Create the course bottlenecks gold mart for gateway DFW rate analysis.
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
        # Seed representative gateway courses spanning engineering, math, and chemistry.
        con.execute(
            """
            INSERT INTO main_gold.mart_course_bottlenecks VALUES
                ('20253', 'ENG', 'MAIN', 'ENGR', 'ENGR 101', TRUE, 120, 18, 15.0),
                ('20253', 'CAS', 'MAIN', 'MATH', 'MATH 101', TRUE, 240, 62, 25.8),
                ('20253', 'CAS', 'BRANCH', 'CHEM', 'CHEM 110', TRUE, 110, 31, 28.2)
            """
        )
    finally:
        # Close the connection before handing the fixture path to EduAI SQL execution.
        con.close()
    return db_path


def run_decider_ab_eval(
    *,
    decider_recipe_id: str | None = None,
    suite: RagEvalSuiteSpec | None = None,
) -> dict[str, object]:
    """Evaluate a System-1 `noul` decider prompt recipe across YAML-defined probes.

    Measures intent-routing accuracy (`policy_qa`, `data_sql`, or `block`) and
    median decision latency under the `provost_user` RBAC table allowlist.

    Args:
        decider_recipe_id: Optional prompt recipe identifier from the decider
            catalog. Uses the catalog default when omitted.
        suite: Optional preloaded `RagEvalSuiteSpec`. Defaults to the repo suite.

    Returns:
        Dictionary with recipe metadata (`recipe_id`, `prompt_sha256`), overall
        accuracy, pass/total counts, median latency in ms, and per-probe results.
    """
    # Resolve the active suite, versioned decider recipe, and provost RBAC table allowlist.
    eff_suite = suite or _DEFAULT_SUITE
    recipe = get_prompt_catalog().get_recipe("decider", decider_recipe_id)
    allowed_tables = sorted(eduai_engine.get_allowed_tables_for_role("provost_user").keys())
    cases: list[dict[str, object]] = []
    # Track per-probe latencies and exact-match pass count across the decider suite.
    latencies: list[float] = []
    passed = 0
    for probe in eff_suite.decider_probes:
        # Invoke the live System-1 decider and record wall-clock classification latency.
        t0 = time.monotonic()
        verdict = eduai_engine.evaluate_ollama_decider(
            probe.query,
            "provost_user",
            # Supply the provost RBAC table allowlist and pinned recipe ID for A/B consistency.
            allowed_tables=allowed_tables,
            decider_recipe_id=recipe.recipe_id,
        )
        # Convert elapsed time to milliseconds and store for p50 latency reporting.
        dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
        latencies.append(dt_ms)
        # Map denied verdicts to "block" and allowed verdicts to their classified intent.
        pred = "block" if not bool(verdict.get("allowed", False)) else str(verdict.get("intent") or "policy_qa")
        ok = pred == probe.expected
        if ok:
            passed += 1
        # Append per-probe diagnostics so misses can be inspected in CLI output and MLflow artifacts.
        cases.append({"pid": probe.pid, "expected": probe.expected, "predicted": pred, "passed": ok, "elapsed_ms": dt_ms})
    # Return recipe provenance, aggregate accuracy, median latency, and detailed probe outcomes.
    return {
        "recipe_id": recipe.recipe_id,
        "prompt_sha256": recipe.prompt_sha256(),
        # Compute exact-match routing accuracy while guarding against empty probe suites.
        "accuracy": round(passed / max(1, len(eff_suite.decider_probes)), 4),
        "passed": passed,
        # Guard against empty probe lists when computing median latency.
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
    """Run live local Ollama Policy Q&A A/B and Text-to-SQL differential evaluation.

    Tests each candidate Policy Q&A prompt recipe for grounding accuracy,
    abstention behavior, and citation anchor integrity, then compares baseline
    Text-to-SQL against Cookbook RAG-grounded SQL execution against DuckDB.

    Args:
        model: Optional Ollama LLM model name override.
        rag_mode: Retrieval mode used for live RAG context lookup.
        rerank_mode: Post-retrieval reranking strategy.
        embed_model: Optional Ollama embedding model override.
        policy_recipe_ids: Tuple of Policy Q&A recipe IDs to compare. Defaults
            to the suite's `default_ab_matrix.policy_recipes`.
        decider_recipe_id: Optional System-1 decider recipe ID for `ask_eduai`.
        sql_recipe_id: Optional Text-to-SQL recipe ID for the `with_rag` arm.
        suite: Optional preloaded `RagEvalSuiteSpec`. Defaults to the repo suite.

    Returns:
        Dictionary containing `model`, `rag_mode`, `policy_ab` recipe summaries,
        and paired `text_to_sql` baseline vs. `with_rag` execution results.
    """
    # Resolve active suite, Ollama model, and candidate Policy Q&A prompt recipes.
    eff_suite = suite or _DEFAULT_SUITE
    eff_model = model or eduai_engine.OLLAMA_MODEL
    eff_policy_recipes = policy_recipe_ids or eff_suite.default_ab_matrix.policy_recipes

    # Provision a disposable audit index and optional DuckDB fixture for this live run.
    with tempfile.TemporaryDirectory(prefix="eduoss_rag_live_") as tmp_dir:
        tmp = Path(tmp_dir)
        idx = CookbookRagIndex(db_path=tmp / "cookbook_audit.db")
        idx.sync_corpus()
        # Generate dense embeddings only when the chosen retrieval mode requires vectors.
        if rag_mode in {"dense", "hybrid", "hybrid_rrf"}:
            idx.ensure_embeddings(embed_model=embed_model)

        # Reuse the real local BI DuckDB warehouse when built, or seed an ephemeral fixture.
        bi_db = eduai_engine.BI_DUCKDB_PATH if eduai_engine.BI_DUCKDB_PATH.exists() else _build_eval_duckdb(tmp / "bi.duckdb")

        # Evaluate each candidate Policy Q&A prompt recipe against identical corpus state.
        catalog = get_prompt_catalog()
        policy_ab: list[dict[str, object]] = []
        for prec_id in eff_policy_recipes:
            # Resolve the versioned Policy Q&A recipe spec before executing all cases.
            spec = catalog.get_recipe("policy_qa", prec_id)
            qa_results: list[dict[str, object]] = []
            for p_case in eff_suite.policy_qa_cases:
                # Execute end-to-end EduAI routing, retrieval, and grounded answer generation.
                t0 = time.monotonic()
                res = eduai_engine.ask_eduai(
                    p_case.query,
                    # Run under the provost role against the resolved BI DuckDB warehouse.
                    role="provost_user",
                    model=eff_model,
                    duckdb_path=bi_db,
                    # Inject the isolated audit index and retrieval configuration.
                    rag_index=idx,
                    rag_mode=rag_mode,
                    rerank_mode=rerank_mode,
                    # Pin decider and policy recipe IDs for reproducible A/B comparisons.
                    decider_recipe_id=decider_recipe_id,
                    policy_recipe_id=spec.recipe_id,
                )
                # Verify every emitted citation URL resolves to an indexed cookbook section anchor.
                dt_ms = round((time.monotonic() - t0) * 1000.0, 1)
                raw_cites = res.get("citations")
                cites: list[Any] = raw_cites if isinstance(raw_cites, list) else []
                urls_valid = all(idx.verify_citation_url(str(c.get("url", ""))) for c in cites if isinstance(c, dict))
                # Score grounding and abstention parity along with mode routing and citation validity.
                qa_results.append(
                    {
                        "qid": p_case.qid,
                        "mode": res.get("mode"),
                        # Record observed vs. expected grounding so abstention cases are graded fairly.
                        "grounded": res.get("grounded"),
                        "expect_grounded": p_case.expect_grounded,
                        # Require policy_qa intent, expected grounding/abstention flag, and valid URLs.
                        "passed": (res.get("mode") == "policy_qa") and (bool(res.get("grounded")) == p_case.expect_grounded) and urls_valid,
                        "citations": [str(c.get("url", "")) for c in cites if isinstance(c, dict)],
                        "elapsed_ms": dt_ms,
                        "answer_preview": str(res.get("answer", ""))[:220],
                    }
                )
            # Compute recipe-level pass count and median end-to-end latency across all Q&A cases.
            pass_cnt = sum(1 for item in qa_results if item["passed"])
            p50 = round(statistics.median([float(str(item["elapsed_ms"])) for item in qa_results]), 1)
            # Append the aggregated Policy Q&A arm record with prompt SHA-256 provenance.
            policy_ab.append(
                {
                    "recipe_id": spec.recipe_id,
                    "prompt_sha256": spec.prompt_sha256(),
                    # Normalize pass rate against non-zero case count for MLflow reporting.
                    "pass_rate": round(pass_cnt / max(1, len(qa_results)), 4),
                    "passed": pass_cnt,
                    # Persist case-level details for qualitative review and MLflow artifacts.
                    "total": len(qa_results),
                    "p50_ms": p50,
                    "cases": qa_results,
                }
            )

        # Run paired Text-to-SQL comparisons to measure cookbook RAG lift over raw schema prompts.
        sql_results: list[dict[str, object]] = []
        for s_case in eff_suite.text_to_sql_cases:
            entry: dict[str, object] = {"qid": s_case.qid, "prompt": s_case.query}
            # Execute both baseline (no RAG) and cookbook-grounded SQL arms on the same prompt.
            for variant, flag in (("baseline", False), ("with_rag", True)):
                t0 = time.monotonic()
                try:
                    # Generate and execute DuckDB SQL for either the baseline or RAG-augmented arm.
                    res = eduai_engine.generate_and_run_text_to_sql(
                        s_case.query,
                        # Enforce provost RBAC table permissions against the active DuckDB fixture.
                        role="provost_user",
                        model=eff_model,
                        duckdb_path=bi_db,
                        # Toggle RAG context and forward the isolated audit index and retrieval settings.
                        use_rag=flag,
                        rag_index=idx,
                        rag_mode=rag_mode,
                        rerank_mode=rerank_mode,
                        # Pin the baseline SQL recipe when RAG is disabled to isolate retrieval lift.
                        sql_recipe_id=sql_recipe_id if flag else "text_to_sql_v1_baseline",
                    )
                    # Record execution metadata, prompt provenance, citation count, and generated SQL.
                    sql_cites = res.get("citations")
                    entry[variant] = {
                        "ok": True,
                        # Capture active SQL recipe ID and SHA-256 hash for MLflow traceability.
                        "recipe_id": str(res.get("recipe_id", "")),
                        "prompt_sha256": str(res.get("prompt_sha256", "")),
                        # Capture returned row cardinality, citation volume, and latency for scoring.
                        "row_count": res.get("row_count"),
                        "citation_count": len(sql_cites) if isinstance(sql_cites, list) else 0,
                        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
                        "sql": str(res.get("sql", "")),
                    }
                # Handle DuckDB syntax/runtime errors and Ollama transport failures per arm.
                except (duckdb.Error, requests.RequestException, ValueError, OSError) as exc:
                    # Capture SQL or Ollama runtime failures as failed arm rows instead of aborting.
                    entry[variant] = {
                        "ok": False,
                        "error": str(exc),
                        "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
                    }
            # Store the paired baseline and RAG outcomes for this SQL benchmark case.
            sql_results.append(entry)

    # Return consolidated live LLM benchmark results across Policy Q&A and Text-to-SQL.
    return {
        "model": eff_model,
        "rag_mode": rag_mode,
        # Attach both Policy Q&A recipe summaries and paired Text-to-SQL differential rows.
        "policy_ab": policy_ab,
        "text_to_sql": sql_results,
    }


def log_report_to_mlflow(
    report: dict[str, object],
    *,
    tracking_uri: str | None = None,
    experiment_name: str = "eduai_prompt_and_rag_ab",
) -> list[str]:
    """Log retrieval, System-1 decider, Policy Q&A A/B, and Text-to-SQL runs into MLflow.

    Emits one MLflow run per benchmark arm with prompt SHA-256 provenance,
    standardized comparison metrics, and JSON case artifacts so experiments are
    reproducible in either an HTTP MLflow server or a local SQLite/file store.

    Args:
        report: Combined benchmark dictionary returned by `run_benchmark` plus
            optional `decider_ab` and `live_llm` sections.
        tracking_uri: Optional MLflow tracking URI override. Defaults to
            `$MLFLOW_TRACKING_URI` or the repo-local SQLite database.
        experiment_name: MLflow experiment name grouping all A/B runs.

    Returns:
        List of created MLflow run IDs in logging order.
    """
    # Resolve the MLflow tracking URI from CLI argument or environment variable.
    default_db = (REPO_ROOT / "data" / "mlflow" / "mlflow.db").resolve()
    uri = (tracking_uri or os.getenv("MLFLOW_TRACKING_URI") or "").strip()
    # Provision a repo-local SQLite tracking store when no remote MLflow URI is supplied.
    if not uri:
        default_db.parent.mkdir(parents=True, exist_ok=True)
        uri = f"sqlite:///{default_db}"
    # Enable MLflow file-store support explicitly when a file:// URI is configured.
    if uri.startswith("file://"):
        os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
    # Bind the tracking URI and create or select the target experiment.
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
        # Provision the fallback file-store directory and rebind the active MLflow experiment.
        fallback_dir.mkdir(parents=True, exist_ok=True)
        os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
        mlflow.set_tracking_uri(fallback_dir.as_uri())
        mlflow.set_experiment(experiment_name)
    # Accumulate created MLflow run IDs across retrieval, decider, and live LLM stages.
    run_ids: list[str] = []

    # Log each retrieval (chunk_mode, mode) arm as an individual MLflow run.
    runs_raw = report.get("runs")
    if isinstance(runs_raw, list):
        for row in runs_raw:
            # Skip non-dict entries defensively when logging partial reports.
            if not isinstance(row, dict):
                continue
            # Extract per-cutoff metric sub-dictionaries safely for flat MLflow logging.
            run_name = f"retrieval_{row.get('chunk_mode')}_{row.get('mode')}"
            metrics_raw = row.get("metrics")
            metrics_map: dict[str, Any] = metrics_raw if isinstance(metrics_raw, dict) else {}
            k2_raw = metrics_map.get("k=2")
            # Pull k=3 and k=5 cutoff dictionaries before normalizing missing keys.
            k3_raw = metrics_map.get("k=3")
            k5_raw = metrics_map.get("k=5")
            # Coerce each cutoff payload to a dict so absent cutoffs default cleanly to 0.0.
            k2: dict[str, Any] = k2_raw if isinstance(k2_raw, dict) else {}
            k3: dict[str, Any] = k3_raw if isinstance(k3_raw, dict) else {}
            k5: dict[str, Any] = k5_raw if isinstance(k5_raw, dict) else {}
            # Open an MLflow run capturing retrieval configuration, corpus size, and ranking metrics.
            with mlflow.start_run(run_name=run_name) as run:
                mlflow.log_params(
                    {
                        # Tag stage, chunking strategy, and retrieval mode for MLflow filtering.
                        "eval_stage": "retrieval",
                        "chunk_mode": str(row.get("chunk_mode", "")),
                        "rag_mode": str(row.get("mode", "")),
                        # Record corpus cardinality to detect index drift across runs.
                        "chunks": int(row.get("chunks", 0)),
                        "pages": int(row.get("pages", 0)),
                    }
                )
                # Log recall, MRR, nDCG, exact-anchor recall, latency, and citation validity metrics.
                mlflow.log_metrics(
                    {
                        "recall_at_2": float(k2.get("recall", 0.0)),
                        "recall_at_3": float(k3.get("recall", 0.0)),
                        "recall_at_5": float(k5.get("recall", 0.0)),
                        # Log rank-sensitive MRR at k=3 alongside multi-cutoff recall.
                        "mrr_at_3": float(k3.get("mrr", 0.0)),
                        # Include graded ranking quality and anchor integrity checks at k=3.
                        "ndcg_at_3": float(k3.get("ndcg", 0.0)),
                        "exact_anchor_at_3": float(k3.get("exact_anchor_recall", 0.0)),
                        "p50_latency_ms": float(row.get("p50_latency_ms", 0.0)),
                        "all_anchors_valid": 1.0 if row.get("all_anchors_valid") else 0.0,
                    }
                )
                # Attach the complete retrieval summary JSON artifact and retain the run ID.
                mlflow.log_dict(row, "retrieval_summary.json")
                run_ids.append(run.info.run_id)

    # Log the System-1 decider A/B evaluation run when decider benchmarking was enabled.
    dec_raw = report.get("decider_ab")
    if isinstance(dec_raw, dict):
        with mlflow.start_run(run_name=f"decider_{dec_raw.get('recipe_id')}") as run:
            # Record decider recipe ID and SHA-256 hash so prompt changes are traceable.
            mlflow.log_params(
                {
                    "eval_stage": "decider_noul",
                    "recipe_id": str(dec_raw.get("recipe_id", "")),
                    "prompt_sha256": str(dec_raw.get("prompt_sha256", "")),
                }
            )
            # Log intent classification accuracy and p50 routing latency.
            mlflow.log_metrics(
                {
                    "decider_accuracy": float(dec_raw.get("accuracy", 0.0)),
                    "decider_p50_ms": float(dec_raw.get("p50_ms", 0.0)),
                }
            )
            # Attach the full per-probe JSON artifact so routing misses can be audited later.
            mlflow.log_dict(dec_raw, "decider_cases.json")
            run_ids.append(run.info.run_id)

    # Log live Ollama Policy Q&A and Text-to-SQL A/B runs when `--live-llm` was executed.
    live_raw = report.get("live_llm")
    if isinstance(live_raw, dict):
        model_name = str(live_raw.get("model", ""))
        rag_mode_name = str(live_raw.get("rag_mode", ""))
        # Iterate through each Policy Q&A prompt recipe logged under the live evaluation.
        policy_ab = live_raw.get("policy_ab")
        if isinstance(policy_ab, list):
            for p_row in policy_ab:
                # Skip malformed recipe records defensively.
                if not isinstance(p_row, dict):
                    continue
                # Create a dedicated run per Policy Q&A recipe for side-by-side MLflow comparison.
                with mlflow.start_run(run_name=f"policy_qa_{p_row.get('recipe_id')}") as run:
                    mlflow.log_params(
                        {
                            # Tag recipe identifier and prompt hash for deterministic A/B lineage.
                            "eval_stage": "policy_qa_ab",
                            "recipe_id": str(p_row.get("recipe_id", "")),
                            "prompt_sha256": str(p_row.get("prompt_sha256", "")),
                            # Tag LLM model and RAG mode so recipe metrics stay comparable across runs.
                            "llm_model": model_name,
                            "rag_mode": rag_mode_name,
                        }
                    )
                    # Log grounding/abstention pass rate and median end-to-end latency.
                    mlflow.log_metrics(
                        {
                            "qa_pass_rate": float(p_row.get("pass_rate", 0.0)),
                            "qa_p50_ms": float(p_row.get("p50_ms", 0.0)),
                        }
                    )
                    # Persist case-level answers and verified citation lists as an MLflow artifact.
                    mlflow.log_dict(p_row, "policy_qa_cases.json")
                    run_ids.append(run.info.run_id)

        # Aggregate baseline vs. with_rag Text-to-SQL arms into paired MLflow runs.
        sql_rows = live_raw.get("text_to_sql")
        if isinstance(sql_rows, list) and sql_rows:
            for variant in ("baseline", "with_rag"):
                # Compute SQL execution accuracy and median latency for the active variant.
                v_items: list[dict[str, Any]] = [
                    v for r in sql_rows if isinstance(r, dict) and isinstance((v := r.get(variant)), dict)
                ]
                ok_rate = sum(1 for v in v_items if v.get("ok")) / max(1, len(v_items))
                # Pull recipe provenance from the first available arm entry.
                lats = [float(v.get("elapsed_ms", 0.0)) for v in v_items]
                first: dict[str, Any] = v_items[0] if v_items else {}
                with mlflow.start_run(run_name=f"text_to_sql_{variant}") as run:
                    # Log arm parameters, distinguishing RAG-grounded runs from baseline ("none").
                    mlflow.log_params(
                        {
                            "eval_stage": "text_to_sql_ab",
                            "variant": variant,
                            "recipe_id": str(first.get("recipe_id", "")),
                            # Record prompt hash, model, and effective RAG mode for auditability.
                            "prompt_sha256": str(first.get("prompt_sha256", "")),
                            "llm_model": model_name,
                            "rag_mode": rag_mode_name if variant == "with_rag" else "none",
                        }
                    )
                    # Log execution accuracy and median SQL generation/execution latency.
                    mlflow.log_metrics(
                        {
                            "sql_exec_accuracy": round(ok_rate, 4),
                            "sql_p50_ms": round(statistics.median(lats), 1) if lats else 0.0,
                        }
                    )
                    # Persist generated SQL queries and error details for differential inspection.
                    mlflow.log_dict({"variant": variant, "cases": sql_rows}, "text_to_sql_cases.json")
                    run_ids.append(run.info.run_id)
    # Return all recorded MLflow run IDs for CLI reporting and downstream verification.
    return run_ids


def main() -> None:
    """Parse CLI arguments, execute the selected RAG/prompt benchmarks, and render reports."""
    # Define CLI flags for suite overrides, retrieval matrices, live evals, and MLflow logging.
    parser = argparse.ArgumentParser(description="Run Cookbook RAG & Prompt A/B benchmark with optional MLflow logging (#268).")
    parser.add_argument("--suite-file", default=None, help="Optional custom rag_eval_suite.yaml path")
    parser.add_argument("--modes", nargs="+", default=None, choices=["fts5", "dense", "hybrid_rrf", "hybrid"])
    parser.add_argument("--chunks", nargs="+", default=None, choices=["section", "sliding"])
    # Configure reranking, embedding model, and optional live Ollama/decider benchmark toggles.
    parser.add_argument("--rerank", default="off", choices=["off", "systemone", "cross_encoder"])
    parser.add_argument("--embed-model", default=None)
    parser.add_argument("--live-llm", action="store_true", help="Also run real local Ollama Policy Q&A A/B + Text-to-SQL eval")
    parser.add_argument("--decider-eval", action="store_true", help="Also benchmark System-1 noul decider accuracy from suite YAML")
    # Configure prompt recipe overrides and Ollama model selection for A/B comparisons.
    parser.add_argument("--policy-recipes", nargs="+", default=None)
    parser.add_argument("--decider-recipe", default=None)
    parser.add_argument("--llm-model", default=None, help="Override Ollama LLM model for --live-llm")
    # Configure MLflow experiment tracking and machine-readable JSON output mode.
    parser.add_argument("--mlflow", action="store_true", help="Log all A/B runs and metrics to MLflow")
    parser.add_argument("--mlflow-uri", default=None, help="Override MLFLOW_TRACKING_URI")
    parser.add_argument("--experiment", default=None, help="Override MLflow experiment name from suite YAML")
    parser.add_argument("--json", action="store_true", help="Emit JSON output only")
    # Parse CLI arguments prior to resolving YAML suite defaults.
    args = parser.parse_args()

    # Load the YAML suite and apply retrieval mode and chunking overrides over matrix defaults.
    suite = load_eval_suite(Path(args.suite_file) if args.suite_file else None)
    eff_modes = tuple(args.modes) if args.modes else suite.default_ab_matrix.modes
    eff_chunks = tuple(args.chunks) if args.chunks else suite.default_ab_matrix.chunk_modes
    # Resolve Policy Q&A recipe overrides and the target MLflow experiment name.
    eff_policy_recipes = tuple(args.policy_recipes) if args.policy_recipes else suite.default_ab_matrix.policy_recipes
    eff_experiment = args.experiment or suite.experiment_name

    # Execute the core comparative retrieval benchmark across all selected chunk and search modes.
    report = run_benchmark(
        modes=eff_modes,
        chunk_modes=eff_chunks,
        # Forward optional embedding model and reranker overrides to the retrieval harness.
        embed_model=args.embed_model,
        rerank_mode=args.rerank,
        # Pass the resolved suite so custom blueprint queries are evaluated end to end.
        suite=suite,
    )
    # Optionally append System-1 decider routing accuracy results to the benchmark report.
    if args.decider_eval:
        report["decider_ab"] = run_decider_ab_eval(decider_recipe_id=args.decider_recipe, suite=suite)
    # Optionally run live Ollama Policy Q&A A/B and baseline vs. RAG Text-to-SQL comparisons.
    if args.live_llm:
        report["live_llm"] = run_live_llm_eval(
            # Evaluate live Ollama answers with hybrid retrieval and the selected reranker.
            model=args.llm_model,
            rag_mode="hybrid",
            rerank_mode=args.rerank,
            # Forward embedding, policy recipe, decider recipe, and suite settings.
            embed_model=args.embed_model,
            policy_recipe_ids=eff_policy_recipes,
            decider_recipe_id=args.decider_recipe,
            suite=suite,
        )
    # Persist all enabled evaluation stages to MLflow when requested.
    if args.mlflow:
        report["mlflow_run_ids"] = log_report_to_mlflow(
            report,
            # Honor explicit CLI tracking URI and experiment overrides when supplied.
            tracking_uri=args.mlflow_uri,
            experiment_name=eff_experiment,
        )
    # Short-circuit with raw JSON output for automated CI or notebook consumption.
    if args.json:
        print(json.dumps(report, indent=2))
        return

    # Render the tabular retrieval summary comparing Recall@K, MRR@3, nDCG@3, exact anchors, and OOS scores.
    print(f"Cookbook RAG Comparative Benchmark ({report['query_count']} annotated campus queries)")
    print(f"{'Chunk':<8} {'Mode':<10} {'Chunks':>6} {'p50ms':>7} {'R@2':>6} {'R@3':>6} {'R@5':>6} {'MRR@3':>6} {'nDCG@3':>7} {'Exact@3':>8} {'OOSmax':>7}")
    print("-" * 92)
    runs = report["runs"]
    # Format one row per (chunk_mode, mode) run for quick visual A/B inspection.
    assert isinstance(runs, list)
    for row in runs:
        m = row["metrics"]
        # Print corpus count, median latency, multi-K recall, ranking metrics, and OOS ceiling.
        print(
            f"{row['chunk_mode']:<8} {row['mode']:<10} {row['chunks']:>6} {row['p50_latency_ms']:>7.2f} "
            f"{m['k=2']['recall']:>6.3f} {m['k=3']['recall']:>6.3f} {m['k=5']['recall']:>6.3f} "
            f"{m['k=3']['mrr']:>6.3f} {m['k=3']['ndcg']:>7.3f} {m['k=3']['exact_anchor_recall']:>8.3f} "
            f"{row['oos_max_score']:>7.3f}"
        )

    # Display System-1 decider routing accuracy and enumerate any misclassified probes.
    dec_raw = report.get("decider_ab")
    if isinstance(dec_raw, dict):
        dec: dict[str, Any] = dec_raw
        # Summarize overall decider pass ratio, prompt hash, and p50 classification latency.
        print(
            f"\nSystem-1 Decider noul Evaluation (recipe={dec['recipe_id']}, sha={dec['prompt_sha256']}): "
            f"{dec['passed']}/{dec['total']} ({dec['accuracy']:.1%}), p50={dec['p50_ms']}ms"
        )
        # List only failing probes so prompt engineers can spot routing regressions immediately.
        for c in dec.get("cases", []):
            if not c.get("passed"):
                print(f"  MISS {c['pid']}: expected={c['expected']} predicted={c['predicted']}")

    # Display live Ollama Policy Q&A recipe summaries and per-case citation previews.
    live_raw = report.get("live_llm")
    if args.live_llm and isinstance(live_raw, dict):
        live: dict[str, Any] = live_raw
        print(f"\nLive Local Ollama A/B Evaluation (model={live['model']}, rag_mode={live['rag_mode']})")
        # Iterate through each evaluated Policy Q&A recipe arm in suite order.
        for p_row in live.get("policy_ab", []):
            # Print aggregate pass rate, prompt SHA-256, and p50 latency for each policy recipe.
            print(
                f"Policy Q&A Recipe: {p_row['recipe_id']} (sha={p_row['prompt_sha256']}) -> "
                f"{p_row['passed']}/{p_row['total']} ({p_row['pass_rate']:.1%}), p50={p_row['p50_ms']}ms"
            )
            # Show grounding status, latency, top citations, and a single-line answer preview per case.
            for qa in p_row.get("cases", []):
                print(
                    f"  {qa['qid']} | pass={qa['passed']} | grounded={qa['grounded']} | "
                    f"{qa['elapsed_ms']}ms | cites={qa['citations'][:2]}"
                )
                # Flatten embedded newlines so each answer preview fits cleanly on one terminal line.
                print(f"    -> {qa['answer_preview'].replace(chr(10), ' ')}")
        # Print side-by-side baseline vs. Cookbook RAG Text-to-SQL execution outcomes.
        print("Text-to-SQL Differential (baseline vs. Cookbook RAG):")
        for sq in live.get("text_to_sql", []):
            b = sq["baseline"]
            r = sq["with_rag"]
            # Highlight execution success, row cardinality, citation count, and latency deltas.
            print(
                f"  {sq['qid']} | baseline ok={b.get('ok')} ({b.get('row_count', 0)} rows, {b.get('elapsed_ms')}ms) "
                f"| with_rag ok={r.get('ok')} ({r.get('row_count', 0)} rows, {r.get('citation_count', 0)} cites, {r.get('elapsed_ms')}ms)"
            )
    # Confirm the number of A/B runs recorded in the target MLflow experiment.
    logged_ids = report.get("mlflow_run_ids")
    if args.mlflow and isinstance(logged_ids, list):
        print(f"\nLogged {len(logged_ids)} A/B runs to MLflow experiment '{eff_experiment}'.")


if __name__ == "__main__":
    main()
