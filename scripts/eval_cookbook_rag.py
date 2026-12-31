"""Reproducible, YAML-driven comparative RAG, Algorithm Playground & Prompt A/B benchmark with MLflow tracking.

All queries, System-1 `noul` decider probes, Policy Q&A cases, Text-to-SQL cases, and A/B matrices
are loaded from `04-bi-and-analytics/ai_assistant/rag_eval_suite.yaml` (auto-overridden by
`campus-overrides/rag_eval_suite.yaml`, `$EDUOSS_BLUEPRINT_DIR/overrides/rag_eval_suite.yaml`,
or `--suite`). The live production `system_baseline` pipeline is always included so every matrix
or `--stage`/`--plugin` run is measured directly against the certified production baseline.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import statistics
import sys
import tempfile
import time
import urllib.error
from collections.abc import Iterator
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
from ai_assistant.algorithm_sandbox import (
    AlgorithmStage,
    StagePluginBinding,
    execute_pack_plugin,
)
from ai_assistant.cookbook_rag import (
    ChunkMode,
    CookbookRagIndex,
    RagHit,
    RagMode,
    RerankMode,
    filter_relevant_hits,
    format_rag_context_block,
    has_sufficient_grounding,
)
from scripts.api_contracts import MlflowExperimentSpec
from scripts.governance_manifest import resolve_classification_tags, resolve_domain_owner
from scripts.service_clients import ensure_mlflow_experiment
from ai_assistant.prompt_registry import clear_prompt_catalog_cache, get_prompt_catalog
from runtime_env import resolve_blueprint_path, resolve_mlflow_tracking_uri

DEFAULT_EVAL_SUITE_REL = Path("04-bi-and-analytics") / "ai_assistant" / "rag_eval_suite.yaml"
DEFAULT_EVAL_SUITE_PATH = REPO_ROOT / DEFAULT_EVAL_SUITE_REL
CAMPUS_OVERRIDE_SUITE_REL = Path("campus-overrides") / "rag_eval_suite.yaml"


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

    include_system_baseline: bool = True
    modes: tuple[RagMode, ...] = ("fts5", "dense", "hybrid_rrf", "hybrid")
    chunk_modes: tuple[ChunkMode, ...] = ("section",)
    policy_recipes: tuple[str, ...] = ("policy_qa_v1_strict", "policy_qa_v2_helpful")
    decider_recipes: tuple[str, ...] = ("decider_v1_oneshot",)


class RagEvalSuiteSpec(BaseModel):
    """Pydantic-validated declarative evaluation suite for zero-code RAG & prompt A/B testing."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    experiment_name: str = "eduoss-eduai-prompt-and-rag-ab"
    default_ab_matrix: DefaultAbMatrixSpec = Field(default_factory=DefaultAbMatrixSpec)
    retrieval_queries: tuple[EvalQuery, ...] = ()
    out_of_scope_queries: tuple[str, ...] = ()
    decider_probes: tuple[DeciderProbeSpec, ...] = ()
    policy_qa_cases: tuple[PolicyQaCaseSpec, ...] = ()
    text_to_sql_cases: tuple[TextToSqlCaseSpec, ...] = ()


def load_eval_suite(suite_path: Path | None = None, *, repo_root: Path = REPO_ROOT) -> RagEvalSuiteSpec:
    """Load `rag_eval_suite.yaml` with campus and `$EDUOSS_BLUEPRINT_DIR/overrides/` discovery.

    Args:
        suite_path: Optional explicit path to a custom `rag_eval_suite.yaml` file.
        repo_root: Repository root directory for resolving default and override suites.

    Returns:
        Validated `RagEvalSuiteSpec` Pydantic configuration object.
    """
    # Prefer explicit suite_path; otherwise check campus and blueprint override layers.
    if suite_path is not None:
        target = Path(suite_path)
    else:
        campus_override = repo_root / CAMPUS_OVERRIDE_SUITE_REL
        bp_dir = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
        # Resolve optional `$EDUOSS_BLUEPRINT_DIR/overrides/rag_eval_suite.yaml` override.
        bp_override = (Path(bp_dir) / "overrides" / "rag_eval_suite.yaml") if bp_dir else None
        if campus_override.is_file():
            target = campus_override
        elif bp_override is not None and bp_override.is_file():
            # Use blueprint override suite when present on disk.
            target = bp_override
        else:
            target = resolve_blueprint_path(str(DEFAULT_EVAL_SUITE_REL), repo_root)
    # Fall back to bundled default suite if no override file exists on disk.
    if not target.is_file():
        target = DEFAULT_EVAL_SUITE_PATH
    # Parse YAML and enforce strict Pydantic schema validation (forbidding unknown keys).
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    return RagEvalSuiteSpec.model_validate(raw or {})


_DEFAULT_SUITE = load_eval_suite()
BENCHMARK_QUERIES: tuple[EvalQuery, ...] = _DEFAULT_SUITE.retrieval_queries
OUT_OF_SCOPE_QUERIES: tuple[str, ...] = _DEFAULT_SUITE.out_of_scope_queries


def _hit_relevance(hit: RagHit, eq: EvalQuery) -> int:
    """Return graded relevance: 2 for exact expected page+anchor, 1 for expected page, 0 otherwise.

    Args:
        hit: Retrieved Cookbook RAG hit.
        eq: Annotated evaluation query defining expected pages and section anchors.

    Returns:
        Graded integer relevance (`0`, `1`, or `2`).
    """
    if hit.page_path not in eq.expected_pages:
        return 0
    # Award top grade (2) when the exact section anchor matches or no anchor is constrained.
    if not eq.expected_anchors or hit.anchor in eq.expected_anchors:
        return 2
    # Award partial grade (1) when the right policy page was retrieved at another section.
    return 1


def _ndcg_at_k(relevances: list[int], k: int) -> float:
    """Compute normalized discounted cumulative gain at cutoff `k` (`nDCG@k`).

    Args:
        relevances: Ranked list of integer relevance grades (`0`, `1`, or `2`).
        k: Evaluation rank cutoff.

    Returns:
        Normalized DCG score in `[0.0, 1.0]`.
    """
    dcg = sum((2**rel - 1) / math.log2(idx + 2) for idx, rel in enumerate(relevances[:k]))
    ideal = sorted(relevances, reverse=True)
    # Ideal top-1 is graded 2 if at least one exact target exists.
    ideal_top = [2] + ideal[1:] if any(r == 2 for r in ideal) else ([2] if not ideal else ideal)
    idcg = sum((2**rel - 1) / math.log2(idx + 2) for idx, rel in enumerate(ideal_top[:k]))
    return (dcg / idcg) if idcg > 0 else 0.0


def _resolve_production_baseline_spec() -> tuple[RagMode, RerankMode, int]:
    """Return live production `(mode, rerank_mode, top_k)` from `prompt_recipes.yaml` `rag_config`.

    Returns:
        Tuple `(rag_mode, rerank_mode, top_k)` reflecting active production RAG defaults.
    """
    # Read active `rag_config` from `prompt_recipes.yaml` and normalize mode literals.
    cfg = get_prompt_catalog().rag_config
    raw_mode = cfg.default_mode.strip().lower()
    mode: RagMode = (
        "fts5"
        # Map literal mode strings while defaulting unrecognized values to `hybrid`.
        if raw_mode == "fts5"
        else ("dense" if raw_mode == "dense" else ("hybrid_rrf" if raw_mode == "hybrid_rrf" else "hybrid"))
    )
    # Normalize configured rerank mode literal (`systemone`, `cross_encoder`, or `off`).
    raw_rerank = cfg.rerank_mode.strip().lower()
    rerank: RerankMode = (
        "systemone"
        if raw_rerank == "systemone"
        # Fall back to `off` when no recognized reranker is configured.
        else ("cross_encoder" if raw_rerank == "cross_encoder" else "off")
    )
    return mode, rerank, int(cfg.top_k)


def _evaluate_variant(
    idx: CookbookRagIndex,
    *,
    variant: str,
    is_system_baseline: bool,
    chunk_mode: ChunkMode,
    mode: RagMode,
    rerank_mode: RerankMode,
    ks: tuple[int, ...],
    suite: RagEvalSuiteSpec,
    stats_pages: int,
    stats_chunks: int,
    sync_ms: float,
    embed_ms: float,
    embed_model: str | None = None,
    apply_production_postfilter: bool = False,
    production_top_k: int | None = None,
    plugin_binding: StagePluginBinding | None = None,
) -> dict[str, object]:
    """Evaluate a single retrieval/plugin variant with uniform ranking, citation, and OOS metrics.

    Args:
        idx: Synced `CookbookRagIndex` instance under test.
        variant: Human-readable variant label for reporting.
        is_system_baseline: Whether this arm represents the certified production baseline.
        chunk_mode: Active chunking strategy (`section` or `sliding`).
        mode: Retrieval search mode (`fts5`, `dense`, `hybrid_rrf`, or `hybrid`).
        rerank_mode: Reranking stage mode (`off`, `systemone`, or `cross_encoder`).
        ks: Tuple of rank cutoffs `k` for Recall@k, MRR@k, and nDCG@k.
        suite: Loaded `RagEvalSuiteSpec` containing annotated and out-of-scope queries.
        stats_pages: Number of indexed Cookbook pages.
        stats_chunks: Number of indexed text chunks.
        sync_ms: Corpus indexing duration in milliseconds.
        embed_ms: Dense embedding duration in milliseconds (`-1.0` on fallback).
        embed_model: Optional dense embedding model override.
        apply_production_postfilter: Whether to apply `filter_relevant_hits` on top-k results.
        production_top_k: Optional serving top-k ceiling for citation packing.
        plugin_binding: Optional stage plugin binding (`fuse`, `rerank`, or `pack`).

    Returns:
        Dictionary of variant metadata, citation precision/recall, OOS rate, and `k` metrics.
    """
    # Resolve optional stage plugins (`fuse`, `rerank`, `pack`) and maximum evaluation cutoff.
    max_k = max(ks)
    fuse_plug = plugin_binding if (plugin_binding is not None and plugin_binding.stage == "fuse") else None
    rerank_plug = plugin_binding if (plugin_binding is not None and plugin_binding.stage == "rerank") else None
    pack_plug = plugin_binding if (plugin_binding is not None and plugin_binding.stage == "pack") else None

    # Initialize per-query timing/citation collectors and anchor validity latch.
    per_query_hits: list[tuple[EvalQuery, list[RagHit], list[RagHit], float, int]] = []
    all_anchors_valid = True

    # Run every annotated retrieval query against the candidate index and plugin chain.
    for eq in suite.retrieval_queries:
        t0 = time.monotonic()
        hits = idx.search(
            eq.query,
            # Retrieve up to `max_k` hits with optional fuse/rerank stage plugins.
            top_k=max_k,
            mode=mode,
            embed_model=embed_model,
            rerank_mode=rerank_mode,
            # Attach optional stage plugin hooks for fuse and rerank stages.
            fuse_plugin=fuse_plug,
            rerank_plugin=rerank_plug,
        )
        # Verify every returned citation URL resolves to an existing Markdown section anchor.
        verified = [h for h in hits if idx.verify_citation_url(h.url)]
        if len(verified) != len(hits):
            all_anchors_valid = False

        # Production serving applies filter_relevant_hits() on the top-k candidate set before packing context.
        k_serve = production_top_k if production_top_k is not None else min(3, max_k)
        cited_hits = filter_relevant_hits(verified[:k_serve]) if apply_production_postfilter else verified[:k_serve]

        # Apply optional context-packing plugin or measure default formatted context size.
        if pack_plug is not None:
            packed = execute_pack_plugin(
                pack_plug.fn,
                # Forward query string, serialized hit dicts, and plugin params.
                query=eq.query,
                hits=[h.model_dump() for h in cited_hits],
                params=pack_plug.params,
            )
            # Track packed character length and prune hits omitted by the pack plugin.
            packed_chars = packed.char_count
            if packed.used_chunk_ids:
                used_set = set(packed.used_chunk_ids)
                cited_hits = [h for h in cited_hits if h.chunk_id in used_set]
        else:
            # Measure standard context block character length when no pack plugin is bound.
            packed_chars = len(format_rag_context_block(cited_hits))

        # Record end-to-end query search + packing latency in milliseconds.
        dt_ms = (time.monotonic() - t0) * 1000.0
        per_query_hits.append((eq, hits, cited_hits, dt_ms, packed_chars))

    # Measure out-of-scope (OOS) abstention rate and maximum spurious OOS retrieval score.
    oos_max_scores: list[float] = []
    oos_abstained = 0
    for oos_q in suite.out_of_scope_queries:
        # Retrieve candidate hits for each out-of-scope query under active serving flags.
        oos_hits = idx.search(
            oos_q,
            # Match serving top-k and active retrieval/plugin configuration on OOS probes.
            top_k=max(1, production_top_k or 3),
            mode=mode,
            embed_model=embed_model,
            rerank_mode=rerank_mode,
            # Pass active fuse/rerank plugins so OOS behavior matches production scoring.
            fuse_plugin=fuse_plug,
            rerank_plugin=rerank_plug,
        )
        # Track highest raw OOS score and count successful grounding abstentions.
        oos_max_scores.append(oos_hits[0].score if oos_hits else 0.0)
        eff_oos = filter_relevant_hits(oos_hits) if apply_production_postfilter else oos_hits
        if not has_sufficient_grounding(eff_oos):
            oos_abstained += 1

    # Extract latency and packed-context distributions across all benchmark queries.
    latencies = [dt for _, _, _, dt, _ in per_query_hits]
    packed_lengths = [pc for _, _, _, _, pc in per_query_hits]

    # Compute per-query citation precision and expected-page citation recall.
    cite_precisions: list[float] = []
    cite_recalls: list[float] = []
    # Grade each cited hit against annotated target pages to derive citation precision/recall.
    for eq, _hits, cited_hits, _, _ in per_query_hits:
        # Filter cited hits whose page matches the annotated query targets.
        rel_cited = [h for h in cited_hits if _hit_relevance(h, eq) >= 1]
        cite_precisions.append((len(rel_cited) / len(cited_hits)) if cited_hits else 0.0)
        # Measure fraction of distinct expected pages covered by the final cited hits.
        expected_set = set(eq.expected_pages)
        matched_pages = {h.page_path for h in rel_cited}
        # Record 1.0 recall when no expected pages were specified on the query.
        cite_recalls.append((len(matched_pages & expected_set) / len(expected_set)) if expected_set else 1.0)

    # Compute Recall@k, exact-anchor Recall@k, MRR@k, and nDCG@k for every requested cutoff.
    k_metrics: dict[str, dict[str, float]] = {}
    for k in ks:
        recalls: list[float] = []
        mrrs: list[float] = []
        # Collect per-query nDCG and exact section-anchor recall lists.
        ndcgs: list[float] = []
        exact_anchor_hits: list[float] = []
        for eq, hits, _cited, _, _ in per_query_hits:
            # Slice top-k hits and grade each hit against target pages and anchors.
            top = hits[:k]
            rels = [_hit_relevance(h, eq) for h in top]
            # Score binary page recall and exact anchor recall within top-k results.
            recalls.append(1.0 if any(r >= 1 for r in rels) else 0.0)
            exact_anchor_hits.append(1.0 if any(r == 2 for r in rels) else 0.0)
            rr = 0.0
            # Compute reciprocal rank of the first relevant hit at cutoff k.
            for rank, r in enumerate(rels, 1):
                if r >= 1:
                    rr = 1.0 / rank
                    break
            # Append reciprocal rank and graded nDCG@k for this query.
            mrrs.append(rr)
            ndcgs.append(_ndcg_at_k(rels, k))
        # Aggregate mean ranking metrics across the query suite for cutoff `k`.
        k_metrics[f"k={k}"] = {
            "recall": round(statistics.mean(recalls), 4) if recalls else 0.0,
            # Compute exact section-anchor recall, MRR, and nDCG averages at cutoff `k`.
            "exact_anchor_recall": round(statistics.mean(exact_anchor_hits), 4) if exact_anchor_hits else 0.0,
            "mrr": round(statistics.mean(mrrs), 4) if mrrs else 0.0,
            "ndcg": round(statistics.mean(ndcgs), 4) if ndcgs else 0.0,
        }

    # Return consolidated benchmark metrics and corpus provenance for this variant.
    return {
        "variant": variant,
        "is_system_baseline": is_system_baseline,
        # Record active stage plugin metadata alongside chunking and retrieval settings.
        "plugin_stage": plugin_binding.stage if plugin_binding is not None else "none",
        "plugin_name": plugin_binding.name if plugin_binding is not None else "built_in",
        "chunk_mode": chunk_mode,
        "mode": mode,
        # Record rerank strategy, production postfilter toggle, and corpus size stats.
        "rerank_mode": rerank_mode,
        "production_postfilter": apply_production_postfilter,
        "pages": stats_pages,
        "chunks": stats_chunks,
        # Record indexing/embedding timings, median query latency, and packed context size.
        "sync_ms": sync_ms,
        "embed_ms": embed_ms,
        "p50_latency_ms": round(statistics.median(latencies), 2) if latencies else 0.0,
        "packed_chars_p50": int(statistics.median(packed_lengths)) if packed_lengths else 0,
        # Record citation precision/recall, OOS abstention rate, and anchor validity.
        "cite_precision": round(statistics.mean(cite_precisions), 4) if cite_precisions else 0.0,
        "cite_recall": round(statistics.mean(cite_recalls), 4) if cite_recalls else 0.0,
        "oos_abstention_rate": round(oos_abstained / max(1, len(suite.out_of_scope_queries)), 4),
        "all_anchors_valid": all_anchors_valid,
        # Include worst-case OOS score and per-cutoff ranking dictionary.
        "oos_max_score": round(max(oos_max_scores) if oos_max_scores else 0.0, 4),
        "metrics": k_metrics,
    }


def _compute_baseline_deltas(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, float]:
    """Compute exact candidate minus `system_baseline` metric deltas for side-by-side comparison.

    Args:
        baseline: Result row dictionary for the certified `system_baseline` variant.
        candidate: Result row dictionary for the candidate plugin or recipe variant.

    Returns:
        Dictionary of candidate-minus-baseline metric deltas at `k=3`, citations, and latency.
    """
    # Extract `k=3` ranking metric blocks for both baseline and candidate arms.
    bm = baseline.get("metrics", {})
    cm = candidate.get("metrics", {})
    bk3 = bm.get("k=3", {}) if isinstance(bm, dict) else {}
    ck3 = cm.get("k=3", {}) if isinstance(cm, dict) else {}
    # Compute exact candidate-minus-baseline deltas across ranking, citation, OOS, and latency.
    return {
        "delta_recall_at_3": round(float(ck3.get("recall", 0.0)) - float(bk3.get("recall", 0.0)), 4),
        "delta_mrr_at_3": round(float(ck3.get("mrr", 0.0)) - float(bk3.get("mrr", 0.0)), 4),
        "delta_ndcg_at_3": round(float(ck3.get("ndcg", 0.0)) - float(bk3.get("ndcg", 0.0)), 4),
        # Compute citation precision and recall deltas relative to system_baseline.
        "delta_cite_precision": round(float(candidate.get("cite_precision", 0.0)) - float(baseline.get("cite_precision", 0.0)), 4),
        "delta_cite_recall": round(float(candidate.get("cite_recall", 0.0)) - float(baseline.get("cite_recall", 0.0)), 4),
        "delta_oos_abstention_rate": round(
            float(candidate.get("oos_abstention_rate", 0.0)) - float(baseline.get("oos_abstention_rate", 0.0)), 4
        ),
        # Compute median query latency delta in milliseconds (negative indicates speedup).
        "delta_p50_latency_ms": round(
            float(candidate.get("p50_latency_ms", 0.0)) - float(baseline.get("p50_latency_ms", 0.0)), 2
        ),
    }


@contextlib.contextmanager
def _scoped_prompt_recipes_override(recipes_path: Path | None) -> Iterator[None]:
    """Temporarily layer a draft `prompt_recipes.yaml` without touching live serving config.

    Args:
        recipes_path: Optional path to a draft `prompt_recipes.yaml` override file.

    Yields:
        Context with `EDUOSS_PROMPT_RECIPES_FILE` bound and catalog cache cleared.
    """
    # No-op cleanly when no draft prompt recipes override path was requested.
    if recipes_path is None:
        yield
        return
    # Validate override file path before mutating environment state.
    resolved = Path(recipes_path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Draft prompt recipes file not found: {resolved}")
    # Swap `EDUOSS_PROMPT_RECIPES_FILE` and clear cached catalog inside a guaranteed restore block.
    prev = os.environ.get("EDUOSS_PROMPT_RECIPES_FILE")
    os.environ["EDUOSS_PROMPT_RECIPES_FILE"] = str(resolved)
    clear_prompt_catalog_cache()
    try:
        # Yield control to the caller while the draft prompt catalog override is active.
        yield
    finally:
        # Restore original `EDUOSS_PROMPT_RECIPES_FILE` env var and flush prompt catalog cache.
        if prev is None:
            os.environ.pop("EDUOSS_PROMPT_RECIPES_FILE", None)
        else:
            os.environ["EDUOSS_PROMPT_RECIPES_FILE"] = prev
        clear_prompt_catalog_cache()


def run_benchmark(
    *,
    modes: tuple[RagMode, ...] = ("fts5", "dense", "hybrid_rrf", "hybrid"),
    chunk_modes: tuple[ChunkMode, ...] = ("section", "sliding"),
    ks: tuple[int, ...] = (2, 3, 5),
    source_dir: Path | None = None,
    embed_model: str | None = None,
    rerank_mode: RerankMode = "off",
    suite: RagEvalSuiteSpec | None = None,
    plugin_stage: AlgorithmStage | None = None,
    plugin_path: Path | None = None,
    plugin_params: dict[str, Any] | None = None,
    recipes_override_path: Path | None = None,
    include_system_baseline: bool = True,
) -> dict[str, object]:
    """Run comparative retrieval & plugin benchmark anchored against production `system_baseline`.

    Args:
        modes: Retrieval search modes evaluated during matrix runs.
        chunk_modes: Corpus chunking modes evaluated during matrix runs.
        ks: Tuple of rank cutoffs `k` for Recall@k, MRR@k, and nDCG@k.
        source_dir: Optional Cookbook Markdown root overriding `docs/cookbook`.
        embed_model: Optional dense embedding model override.
        rerank_mode: Reranker strategy (`off`, `systemone`, or `cross_encoder`).
        suite: Optional `RagEvalSuiteSpec` overriding the default YAML suite.
        plugin_stage: Optional stage seam (`chunk`, `fuse`, `rerank`, or `pack`) for plugin eval.
        plugin_path: Optional Python plugin file path paired with `plugin_stage`.
        plugin_params: Optional parameter dictionary forwarded to the stage plugin.
        recipes_override_path: Optional draft `prompt_recipes.yaml` evaluated offline.
        include_system_baseline: Whether to evaluate certified `system_baseline` first.

    Returns:
        Report dictionary containing `query_count`, `system_baseline_config`, `runs`, and deltas.
    """
    eff_suite = suite or _DEFAULT_SUITE
    src = source_dir or (REPO_ROOT / "docs" / "cookbook")
    results: list[dict[str, object]] = []
    prod_mode, prod_rerank, prod_top_k = _resolve_production_baseline_spec()

    # Validate paired `--stage` / `--plugin` arguments and load stage plugin binding if supplied.
    plugin_binding: StagePluginBinding | None = None
    if plugin_stage is not None or plugin_path is not None:
        # Require both `--stage` and `--plugin` flags whenever either is supplied.
        if plugin_stage is None or plugin_path is None:
            raise ValueError("Both --stage and --plugin must be provided together.")
        plugin_binding = StagePluginBinding(stage=plugin_stage, plugin_path=plugin_path, params=plugin_params)

    # Track certified baseline and candidate arm rows for differential delta computation.
    baseline_row: dict[str, Any] | None = None
    candidate_row: dict[str, Any] | None = None

    with tempfile.TemporaryDirectory(prefix="eduoss_rag_eval_") as tmp_dir:
        tmp = Path(tmp_dir)

        # 1. Always evaluate the live production system_baseline first so every run has a certified anchor.
        if include_system_baseline or plugin_binding is not None or recipes_override_path is not None:
            # Build temporary SQLite FTS5 index for `system_baseline` and measure sync time.
            base_idx = CookbookRagIndex(db_path=tmp / "rag_system_baseline.db", source_dir=src, chunk_mode="section")
            t_sync = time.monotonic()
            base_stats = base_idx.sync_corpus()
            # Measure total corpus sync duration in milliseconds.
            base_sync_ms = round((time.monotonic() - t_sync) * 1000.0, 2)

            # Build dense embeddings when production mode uses vectors, degrading to fts5 if offline.
            eff_base_mode: RagMode = prod_mode
            base_embed_ms = 0.0
            if prod_mode in {"dense", "hybrid", "hybrid_rrf"}:
                t_emb = time.monotonic()
                # Attempt Ollama embedding generation; degrade gracefully to FTS5 if unavailable.
                try:
                    base_idx.ensure_embeddings(embed_model=embed_model)
                    base_embed_ms = round((time.monotonic() - t_emb) * 1000.0, 2)
                except (urllib.error.URLError, OSError, ValueError) as exc:
                    # Mark embedding latency `-1.0` and fall back to pure FTS5 retrieval.
                    base_embed_ms = -1.0
                    eff_base_mode = "fts5"
                    print(f"[warn] Dense embedding unavailable ({exc}); system_baseline degraded to fts5.", file=sys.stderr)

            # Score certified `system_baseline` with production postfilter and top-k settings.
            baseline_row = _evaluate_variant(
                base_idx,
                variant="system_baseline",
                is_system_baseline=True,
                # Anchor baseline on `section` chunking and resolved production mode/reranker.
                chunk_mode="section",
                mode=eff_base_mode,
                rerank_mode=prod_rerank,
                ks=ks,
                # Supply evaluation suite and corpus ingestion statistics.
                suite=eff_suite,
                stats_pages=base_stats.page_count,
                stats_chunks=base_stats.chunk_count,
                sync_ms=base_sync_ms,
                # Record embedding duration and enforce production postfilter/top-k serving rules.
                embed_ms=base_embed_ms,
                embed_model=embed_model,
                apply_production_postfilter=True,
                production_top_k=prod_top_k,
            )
            # Record baseline benchmark arm before running any plugin or recipe overlay candidate.
            results.append(baseline_row)

            # 2. When a stage plugin or draft recipes override is supplied, benchmark it directly against system_baseline.
            if plugin_binding is not None or recipes_override_path is not None:
                with _scoped_prompt_recipes_override(recipes_override_path):
                    # Resolve candidate retrieval spec inside the scoped recipes override.
                    cand_mode, cand_rerank, cand_top_k = _resolve_production_baseline_spec()
                    eff_cand_mode: RagMode = eff_base_mode if base_embed_ms < 0 else cand_mode
                    # Rebuild a fresh index only when testing a custom `chunk` plugin; else reuse baseline index.
                    if plugin_binding is not None and plugin_binding.stage == "chunk":
                        # Instantiate a dedicated index bound to the custom chunking plugin.
                        plug_idx = CookbookRagIndex(
                            db_path=tmp / "rag_plugin_chunk.db",
                            source_dir=src,
                            # Force section chunking metadata while passing custom chunk_plugin hook.
                            chunk_mode="section",
                            chunk_plugin=plugin_binding,
                        )
                        # Sync corpus through custom chunk plugin and measure indexing duration.
                        t_ps = time.monotonic()
                        p_stats = plug_idx.sync_corpus()
                        p_sync_ms = round((time.monotonic() - t_ps) * 1000.0, 2)
                        # Initialize plugin embedding duration before checking vector mode.
                        p_embed_ms = 0.0
                        # Compute dense embeddings over plugin-produced chunks when mode needs vectors.
                        if eff_cand_mode in {"dense", "hybrid", "hybrid_rrf"}:
                            # Time dense vector generation over plugin-produced chunks.
                            t_pe = time.monotonic()
                            plug_idx.ensure_embeddings(embed_model=embed_model)
                            p_embed_ms = round((time.monotonic() - t_pe) * 1000.0, 2)
                    else:
                        # Reuse baseline corpus index for fuse/rerank/pack plugins or recipe overlays.
                        plug_idx = base_idx
                        p_stats = base_stats
                        p_sync_ms = base_sync_ms
                        p_embed_ms = base_embed_ms

                    # Format candidate variant label from either plugin binding or draft recipes filename.
                    if plugin_binding is not None:
                        variant_name = f"plugin:{plugin_binding.stage}:{plugin_binding.name}"
                    else:
                        # Derive recipe variant label from draft prompt filename stem.
                        assert recipes_override_path is not None
                        variant_name = f"recipes:{Path(recipes_override_path).stem}"
                    # Evaluate candidate arm using identical serving postfilter and suite parameters.
                    candidate_row = _evaluate_variant(
                        plug_idx,
                        variant=variant_name,
                        # Mark candidate arm as non-baseline and apply production postfilter.
                        is_system_baseline=False,
                        chunk_mode="section",
                        # Apply candidate mode, reranker, and rank cutoffs.
                        mode=eff_cand_mode,
                        rerank_mode=cand_rerank,
                        ks=ks,
                        suite=eff_suite,
                        # Forward candidate index page/chunk stats and sync/embed latencies.
                        stats_pages=p_stats.page_count,
                        stats_chunks=p_stats.chunk_count,
                        sync_ms=p_sync_ms,
                        embed_ms=p_embed_ms,
                        # Forward embedding model, serving top-k, and bound stage plugin.
                        embed_model=embed_model,
                        apply_production_postfilter=True,
                        production_top_k=cand_top_k,
                        plugin_binding=plugin_binding,
                    )
                    # Record candidate variant metrics alongside certified `system_baseline`.
                    results.append(candidate_row)

        # 3. Also evaluate requested comparative matrix modes when not in single-candidate comparison mode.
        if plugin_binding is None and recipes_override_path is None:
            for chunk_mode in chunk_modes:
                # Create an isolated temporary database per chunking mode.
                db_path = tmp / f"rag_{chunk_mode}.db"
                idx = CookbookRagIndex(db_path=db_path, source_dir=src, chunk_mode=chunk_mode)
                # Sync Cookbook corpus under the active chunking mode and measure indexing latency.
                t_sync = time.monotonic()
                stats = idx.sync_corpus()
                sync_ms = round((time.monotonic() - t_sync) * 1000.0, 2)

                # Precompute embeddings once per chunk_mode when any dense/hybrid mode is requested.
                if any(m in {"dense", "hybrid", "hybrid_rrf"} for m in modes):
                    t_emb = time.monotonic()
                    try:
                        # Populate chunk vectors and skip dense/hybrid arms cleanly if Ollama is offline.
                        idx.ensure_embeddings(embed_model=embed_model)
                        embed_ms = round((time.monotonic() - t_emb) * 1000.0, 2)
                    except (urllib.error.URLError, OSError, ValueError) as exc:
                        # Fall back to pure FTS5 retrieval when embedding endpoints fail.
                        embed_ms = -1.0
                        print(f"[warn] Dense embedding unavailable ({exc}); skipping dense/hybrid for {chunk_mode}.", file=sys.stderr)
                        active_modes: tuple[RagMode, ...] = tuple(m for m in modes if m == "fts5")
                    else:
                        # Retain all requested search modes when dense embedding succeeded.
                        active_modes = modes
                else:
                    # Pure-FTS5 matrix runs skip embedding generation completely.
                    embed_ms = 0.0
                    active_modes = modes

                # Evaluate every active search mode for the current chunking configuration.
                for mode in active_modes:
                    # Run retrieval evaluation for this `(chunk_mode, mode)` pair.
                    results.append(
                        _evaluate_variant(
                            idx,
                            variant=f"{chunk_mode}_{mode}",
                            # Mark comparative matrix rows as non-baseline variants.
                            is_system_baseline=False,
                            chunk_mode=chunk_mode,
                            mode=mode,
                            rerank_mode=rerank_mode,
                            # Pass evaluation cutoffs, suite, and corpus statistics.
                            ks=ks,
                            suite=eff_suite,
                            stats_pages=stats.page_count,
                            stats_chunks=stats.chunk_count,
                            # Record sync/embed durations without forcing production postfilter on matrix rows.
                            sync_ms=sync_ms,
                            embed_ms=embed_ms,
                            embed_model=embed_model,
                            # Disable production postfilter on matrix rows and forward serving top_k.
                            apply_production_postfilter=False,
                            production_top_k=prod_top_k,
                        )
                    )

    # Assemble consolidated report payload plus optional plugin-vs-baseline comparison deltas.
    payload: dict[str, object] = {
        "query_count": len(eff_suite.retrieval_queries),
        "system_baseline_config": {
            # Capture active production RAG parameters used to build `system_baseline`.
            "mode": prod_mode,
            "rerank_mode": prod_rerank,
            "top_k": prod_top_k,
            "production_postfilter": True,
        },
        # Include all evaluated variant rows in execution order.
        "runs": results,
    }
    # Attach exact candidate-minus-baseline delta metrics when both arms ran.
    if baseline_row is not None and candidate_row is not None:
        # Compute candidate-minus-baseline delta metrics for comparative reporting.
        payload["plugin_comparison"] = {
            "baseline_variant": baseline_row["variant"],
            "plugin_variant": candidate_row["variant"],
            "deltas": _compute_baseline_deltas(baseline_row, candidate_row),
        }
    # Return consolidated retrieval benchmark report dictionary.
    return payload


def _build_eval_duckdb(db_path: Path) -> Path:
    """Create a realistic L1/L2 DuckDB fixture when local BI DuckDB isn't built yet.

    Args:
        db_path: Destination path for the temporary DuckDB fixture file.

    Returns:
        Path to the initialized temporary DuckDB fixture file.
    """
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
    """Evaluate a System-1 `noul` decider recipe across YAML-defined probes.

    Args:
        decider_recipe_id: Optional System-1 decider recipe ID from `prompt_recipes.yaml`.
        suite: Optional `RagEvalSuiteSpec` overriding the default evaluation suite.

    Returns:
        Summary dictionary with recipe SHA-256, routing accuracy, p50 latency, and cases.
    """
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
    """Run real-world YAML-driven A/B Cited Policy Q&A + RAG vs. Baseline Text-to-SQL.

    Args:
        model: Optional Ollama model tag overriding `OLLAMA_MODEL`.
        rag_mode: Retrieval mode used during live Policy Q&A and RAG Text-to-SQL runs.
        rerank_mode: Reranking strategy (`off`, `systemone`, or `cross_encoder`).
        embed_model: Optional dense embedding model override.
        policy_recipe_ids: Optional Policy Q&A prompt recipe IDs to evaluate A/B.
        decider_recipe_id: Optional System-1 decider recipe ID override.
        sql_recipe_id: Optional Text-to-SQL recipe ID for the `with_rag` arm.
        suite: Optional `RagEvalSuiteSpec` overriding the default evaluation suite.

    Returns:
        Dictionary with `model`, `rag_mode`, `policy_ab`, and paired `text_to_sql` results.
    """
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
    experiment_name: str = "eduoss-eduai-prompt-and-rag-ab",
) -> list[str]:
    """Log retrieval, System-1 decider, Policy Q&A recipe A/B, and Text-to-SQL runs into MLflow.

    Args:
        report: Consolidated benchmark report dictionary produced by `run_benchmark` / live evals.
        tracking_uri: Optional MLflow tracking URI override.
        experiment_name: Target MLflow experiment name.

    Returns:
        List of created MLflow run IDs across all logged evaluation stages.
    """
    # Default to a local SQLite MLflow tracking store when no tracking URI is configured.
    default_db = (REPO_ROOT / "data" / "mlflow" / "mlflow.db").resolve()
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    # Create local SQLite tracking database directory when `MLFLOW_TRACKING_URI` is unset.
    if not uri:
        default_db.parent.mkdir(parents=True, exist_ok=True)
        uri = f"sqlite:///{default_db}"
    # Enable MLflow file-store support explicitly when a file:// URI is configured.
    if uri.startswith("file://"):
        os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
    # Resolve governance tags and initialize target MLflow experiment (falling back to file store).
    try:
        # Resolve default sensitivity and FERPA classification tags for RAG evaluation runs.
        rag_sens, rag_ferpa = resolve_classification_tags(default_sensitivity_rank=1, default_privacy_rank=1)
        ensure_mlflow_experiment(
            MlflowExperimentSpec(
                # Bind experiment name, description, and governance metadata tags.
                name=experiment_name,
                description="Cookbook RAG stage/plugin & prompt benchmark comparisons against production system_baseline.",
                sensitivity_level=rag_sens,
                # Attach FERPA tier, ML family, and GenAI domain steward owner.
                ferpa_tier=rag_ferpa,
                ml_family="rag_eval",
                domain_owner=resolve_domain_owner(env_var="EDUOSS_GENAI_DOMAIN_OWNER"),
            ),
            # Target resolved SQLite or HTTP tracking URI.
            tracking_uri=uri,
        )
    except (ImportError, OSError):
        # Fallback for local dev venvs with leftover MLflow 2.x Alembic scripts when no HTTP server is running.
        fallback_dir = (
            # Derive fallback file-store path next to SQLite URI or under `data/mlflow/mlruns`.
            Path(uri.removeprefix("sqlite:///")).parent / "mlruns"
            if uri.startswith("sqlite:///")
            else (REPO_ROOT / "data" / "mlflow" / "mlruns").resolve()
        )
        # Provision the fallback file-store directory and rebind the active MLflow experiment.
        fallback_dir.mkdir(parents=True, exist_ok=True)
        os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
        # Initialize experiment in local `mlruns/` file store fallback.
        ensure_mlflow_experiment(experiment_name, tracking_uri=fallback_dir.as_uri())
    # Initialize created MLflow run ID accumulator before iterating report sections.
    run_ids: list[str] = []

    # Log each retrieval (chunk_mode, mode) arm as an individual MLflow run.
    runs_raw = report.get("runs")
    if isinstance(runs_raw, list):
        for row in runs_raw:
            # Skip non-dict entries defensively when logging partial reports.
            if not isinstance(row, dict):
                continue
            # Build run display name and extract `k=2`, `k=3`, and `k=5` ranking blocks.
            variant_label = str(row.get("variant") or f"{row.get('chunk_mode')}_{row.get('mode')}")
            run_name = f"retrieval_{variant_label}"
            # Safely extract nested metrics dictionary before reading rank cutoffs.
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
                        "variant": variant_label,
                        "is_system_baseline": str(bool(row.get("is_system_baseline", False))).lower(),
                        # Record plugin stage/name and chunking strategy parameters.
                        "plugin_stage": str(row.get("plugin_stage", "none")),
                        "plugin_name": str(row.get("plugin_name", "built_in")),
                        "chunk_mode": str(row.get("chunk_mode", "")),
                        # Record retrieval mode, reranker, and indexed corpus counts.
                        "rag_mode": str(row.get("mode", "")),
                        "rerank_mode": str(row.get("rerank_mode", "off")),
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
                        "cite_precision": float(row.get("cite_precision", 0.0)),
                        # Log citation recall, OOS abstention rate, packed size, latency, and anchor check.
                        "cite_recall": float(row.get("cite_recall", 0.0)),
                        "oos_abstention_rate": float(row.get("oos_abstention_rate", 0.0)),
                        "packed_chars_p50": float(row.get("packed_chars_p50", 0.0)),
                        # Record median query latency and boolean anchor integrity indicator.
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
    """CLI entrypoint for running Cookbook RAG, plugin, and live LLM A/B benchmarks."""
    parser = argparse.ArgumentParser(description="Run Cookbook RAG, Algorithm Playground & Prompt A/B benchmark with optional MLflow logging.")
    parser.add_argument("--suite", "--suite-file", dest="suite_file", default=None, help="Optional custom rag_eval_suite.yaml path")
    parser.add_argument("--recipes", default=None, help="Optional draft prompt_recipes.yaml overlay evaluated offline against system_baseline")
    # Support Algorithm Playground stage plugins (`chunk`, `fuse`, `rerank`, `pack`).
    parser.add_argument("--stage", default=None, choices=["chunk", "fuse", "rerank", "pack"], help="Stage seam for --plugin evaluation")
    parser.add_argument("--plugin", default=None, help="Path to plain-Python stage plugin under workspace/algorithms/")
    parser.add_argument("--plugin-params", default=None, help="Optional JSON object passed as params to the plugin")
    # Support overriding matrix search modes and chunking modes.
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
    # Apply chunking mode CLI overrides or fall back to suite matrix defaults.
    eff_chunks = tuple(args.chunks) if args.chunks else suite.default_ab_matrix.chunk_modes
    # Resolve Policy Q&A recipe overrides and the target MLflow experiment name.
    eff_policy_recipes = tuple(args.policy_recipes) if args.policy_recipes else suite.default_ab_matrix.policy_recipes
    eff_experiment = args.experiment or suite.experiment_name
    plugin_params: dict[str, Any] | None = None
    # Decode optional JSON object passed via `--plugin-params`.
    if args.plugin_params:
        parsed_params = json.loads(args.plugin_params)
        # Ensure `--plugin-params` decodes to a JSON object rather than a scalar/list.
        if not isinstance(parsed_params, dict):
            raise ValueError("--plugin-params must decode to a JSON object.")
        plugin_params = parsed_params

    # Execute the core comparative retrieval benchmark across all selected chunk and search modes.
    report = run_benchmark(
        modes=eff_modes,
        chunk_modes=eff_chunks,
        # Forward optional embedding model and reranker overrides to the retrieval harness.
        embed_model=args.embed_model,
        rerank_mode=args.rerank,
        # Pass the resolved suite so custom blueprint queries are evaluated end to end.
        suite=suite,
        plugin_stage=args.stage,
        # Pass optional plugin file path alongside decoded parameter overrides.
        plugin_path=Path(args.plugin) if args.plugin else None,
        # Forward decoded plugin parameters, draft recipe overlay, and baseline toggle.
        plugin_params=plugin_params,
        recipes_override_path=Path(args.recipes) if args.recipes else None,
        include_system_baseline=suite.default_ab_matrix.include_system_baseline,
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
    print(
        f"{'Variant':<34} {'Mode':<10} {'Chunks':>6} {'p50ms':>7} {'R@3':>6} {'MRR@3':>6} "
        f"{'nDCG@3':>7} {'CiteP':>6} {'CiteR':>6} {'OOSAbs':>7}"
    )
    # Print header separator and extract evaluated variant rows.
    print("-" * 105)
    runs = report["runs"]
    # Format one row per (chunk_mode, mode) run for quick visual A/B inspection.
    assert isinstance(runs, list)
    for row in runs:
        m = row["metrics"]
        # Print corpus count, median latency, multi-K recall, ranking metrics, and OOS ceiling.
        print(
            f"{str(row['variant'])[:34]:<34} {row['mode']:<10} {row['chunks']:>6} {row['p50_latency_ms']:>7.2f} "
            f"{m['k=3']['recall']:>6.3f} {m['k=3']['mrr']:>6.3f} {m['k=3']['ndcg']:>7.3f} "
            # Print citation precision/recall and out-of-scope abstention rate.
            f"{row['cite_precision']:>6.3f} {row['cite_recall']:>6.3f} {row['oos_abstention_rate']:>7.3f}"
        )
    # Print candidate-vs-baseline comparison deltas when plugin or recipe overlay ran.
    comp = report.get("plugin_comparison")
    if isinstance(comp, dict):
        print("\nPlugin Delta vs. Certified system_baseline:", json.dumps(comp["deltas"]))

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
