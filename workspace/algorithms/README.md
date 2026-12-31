# EduOSS Algorithm Playground (`workspace/algorithms/`)

This folder is the offline experimentation sandbox for authorized campus engineers (`ai_algorithms.sandbox_author`) working inside VSCodium (`/ide/`). Every experiment runs strictly offline via `eval_cookbook_rag.py` and logs side-by-side results against the certified live `system_baseline` in MLflow (`/mlflow/`). Files in this directory are never loaded by live `eduai` serving traffic.

## Supported Stage Entrypoints (Plain Python)

Write an ordinary Python function using plain JSON-serializable `dict` and `list[dict]` payloads. The host validates every input and output with Pydantic v2 (`04-bi-and-analytics/ai_assistant/algorithm_sandbox.py`), enforcing finite scores, bounded sizes, and strict citation provenance (no fabricated `page_path`, `anchor`, `url`, or content).

- `chunk`: `chunk_section(text: str, meta: dict, params: dict) -> list[dict]`
- `fuse`: `fuse_candidates(bm25_hits: list[dict], vec_hits: list[dict], params: dict) -> list[dict]`
- `rerank`: `rerank_hits(query: str, candidates: list[dict], params: dict) -> list[dict]`
- `pack`: `pack_context(query: str, hits: list[dict], params: dict) -> dict`

## Offline Benchmark Workflow (Always Anchored to `system_baseline`)

Run inside VSCodium's integrated terminal (or local checkout):

```bash
# 1. Benchmark a custom reranker against certified system_baseline and log to MLflow
python /app/scripts/eval_cookbook_rag.py \
  --stage rerank \
  --plugin /home/eduoss/workspace/projects/algorithms/starter_acronym_reranker.py \
  --mlflow

# 2. Benchmark a custom chunker against your campus golden suite
python /app/scripts/eval_cookbook_rag.py \
  --stage chunk \
  --plugin /home/eduoss/workspace/projects/algorithms/starter_overlap_chunker.py \
  --suite /home/eduoss/workspace/projects/algorithms/campus_rag_eval_suite.yaml \
  --mlflow

# 3. Benchmark a draft prompt_recipes.yaml overlay without touching live eduai
python /app/scripts/eval_cookbook_rag.py \
  --recipes /home/eduoss/workspace/projects/algorithms/draft_prompt_recipes.yaml \
  --mlflow
```

## Versioning and Promotion

1. Use VSCodium's built-in Source Control sidebar to branch, review visual diffs, and commit experiments to your internal campus Git remote (`EDUOSS_CAMPUS_GIT_REMOTE`) or local bare origin (zero GitHub dependency).
2. Compare `recall_at_3`, `mrr_at_3`, `ndcg_at_3`, `cite_precision`, `cite_recall`, `oos_abstention_rate`, and `p50_latency_ms` against `system_baseline` in MLflow (`/mlflow/`).
3. Promote winning retrieval changes through standard Git code review and CI (`ruff`, `pyright`, `pytest`) into `04-bi-and-analytics/ai_assistant/cookbook_rag.py` or `campus-overrides/prompt_recipes.yaml`.
