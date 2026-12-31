"""MLflow 3.x GenAI tracing, Prompt Registry sync, and zero-PII feedback telemetry for EduAI (#288).

Designed for strict graceful degradation: when `MLFLOW_TRACKING_URI` is unset or unreachable
(`--profile ml` disabled), every span and registry lookup degrades cleanly with zero latency
penalty and falls back to the local declarative `prompt_recipes.yaml` catalog.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import time
from collections.abc import Generator, Mapping
from pathlib import Path
from typing import Any

import requests

from audit_ledger import (
    REDACTED_BLOCKED_PROMPT,
    PromptRetentionMode,
    contains_pii_indicator,
    resolve_prompt_retention_mode,
    strip_numbers_and_pii,
)
from prompt_registry import PromptRecipeCatalog, PromptRecipeSpec, PromptTask

LOG = logging.getLogger(__name__)

_REACHABILITY_CACHE: dict[str, tuple[float, bool]] = {}
_REACHABILITY_TTL_S = 30.0
_PROMPT_NAME_PREFIX = "eduoss-eduai-"


class _NoOpSpan:
    """Zero-overhead span stub returned when MLflow tracing is disabled or unreachable."""

    def set_inputs(self, _inputs: object) -> None:
        return None

    def set_outputs(self, _outputs: object) -> None:
        return None

    def set_attributes(self, _attributes: Mapping[str, object]) -> None:
        return None

    def set_attribute(self, _key: str, _value: object) -> None:
        return None


def resolve_mlflow_tracking_uri(explicit: str | None = None) -> str:
    """Return active MLflow tracking URI or empty string when disabled."""
    raw = (explicit if explicit is not None else os.getenv("MLFLOW_TRACKING_URI", "")).strip()
    return raw


def is_mlflow_genai_available(tracking_uri: str | None = None, *, timeout_s: float = 1.5) -> bool:
    """Return True only when MLflow tracking is configured and reachable without blocking requests."""
    if os.getenv("EDUOSS_MLFLOW_GENAI_ENABLED", "true").strip().lower() in {"0", "false", "no", "off"}:
        return False
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not uri:
        return False
    if uri.startswith(("sqlite:", "file:")):
        return True
    if not uri.startswith(("http://", "https://")):
        return False

    now = time.monotonic()
    cached = _REACHABILITY_CACHE.get(uri)
    if cached is not None and (now - cached[0]) < _REACHABILITY_TTL_S:
        return cached[1]

    ok = False
    try:
        resp = requests.get(f"{uri.rstrip('/')}/health", timeout=timeout_s)
        ok = resp.status_code < 500
    except requests.RequestException:
        ok = False
    _REACHABILITY_CACHE[uri] = (now, ok)
    return ok


def sanitize_prompt_for_trace(
    question: str,
    *,
    status: str = "allowed",
    retention_mode: PromptRetentionMode | None = None,
) -> dict[str, object]:
    """Scrub prompt text for MLflow GenAI spans using the exact `audit_ledger.py` retention policy."""
    mode = resolve_prompt_retention_mode() if retention_mode is None else retention_mode
    raw_q = str(question or "")
    q_sha256 = hashlib.sha256(raw_q.encode("utf-8")).hexdigest()
    q_chars = len(raw_q)
    norm_status = str(status or "allowed").strip().lower()
    is_blocked = norm_status.startswith(("blocked", "disabled"))

    payload: dict[str, object] = {
        "question_sha256": q_sha256,
        "question_chars": q_chars,
        "prompt_retention_mode": mode,
    }
    if mode == "hash_only":
        payload["prompt_redacted"] = True
        return payload

    if mode == "redact_blocked":
        if is_blocked:
            payload["question_preview"] = REDACTED_BLOCKED_PROMPT
            payload["prompt_redacted"] = True
            return payload
        if contains_pii_indicator(raw_q):
            payload["question_preview"] = strip_numbers_and_pii(raw_q)[:240]
            payload["prompt_redacted"] = True
        else:
            payload["question_preview"] = raw_q[:240]
            payload["prompt_redacted"] = False
        return payload

    payload["question_preview"] = raw_q[:240]
    payload["prompt_redacted"] = False
    return payload


@contextlib.contextmanager
def eduai_trace_span(
    name: str,
    *,
    span_type: str = "CHAIN",
    inputs: Mapping[str, object] | None = None,
    attributes: Mapping[str, object] | None = None,
    tracking_uri: str | None = None,
    experiment_name: str = "eduoss-eduai-genai",
) -> Generator[Any, None, None]:
    """Emit a PII-scrubbed MLflow 3.x GenAI span when MLflow is reachable, else yield a zero-cost stub."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        yield _NoOpSpan()
        return

    try:
        import mlflow
        from mlflow.exceptions import MlflowException

        mlflow.set_tracking_uri(uri)
        mlflow.set_experiment(experiment_name)
    except (ImportError, OSError, RuntimeError, ValueError, requests.RequestException, MlflowException) as exc:
        LOG.debug("MLflow GenAI tracing unavailable (%s); continuing without trace.", exc)
        yield _NoOpSpan()
        return

    with mlflow.start_span(name=name, span_type=span_type) as span:
        if inputs is not None:
            span.set_inputs(dict(inputs))
        if attributes is not None:
            span.set_attributes({str(k): v for k, v in attributes.items()})
        yield span


def mlflow_prompt_name(task: PromptTask) -> str:
    """Return canonical MLflow 3.x Prompt Registry name for an EduAI prompt task."""
    return f"{_PROMPT_NAME_PREFIX}{task}"


def sync_catalog_to_mlflow_prompts(
    catalog: PromptRecipeCatalog,
    *,
    alias: str = "production",
    tasks: tuple[PromptTask, ...] | None = None,
    tracking_uri: str | None = None,
) -> dict[str, int]:
    """Register active `prompt_recipes.yaml` templates into MLflow 3.x Prompt Registry with alias."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        return {}

    import mlflow
    import mlflow.genai as mlflow_genai_api

    mlflow.set_tracking_uri(uri)
    target_tasks: tuple[PromptTask, ...] = tasks or (
        "decider",
        "reranker",
        "policy_qa",
        "text_to_sql",
        "ticket_triage",
    )
    registered_versions: dict[str, int] = {}

    for task in target_tasks:
        if task not in catalog.active_recipes:
            continue
        recipe = catalog.get_recipe(task)
        template_text = recipe.system_template.strip()
        if not template_text and recipe.noul_questions:
            template_text = json.dumps(recipe.render_systemone_questions(), sort_keys=True)
        if not template_text:
            continue

        prompt_name = mlflow_prompt_name(task)
        prompt_ver = mlflow_genai_api.register_prompt(
            name=prompt_name,
            template=template_text,
            commit_message=f"Sync recipe {recipe.recipe_id} ({recipe.prompt_sha256()}) from prompt_recipes.yaml",
            tags={
                "recipe_id": recipe.recipe_id,
                "prompt_sha256": recipe.prompt_sha256(),
                "task": task,
                "temperature": str(recipe.temperature),
                "num_predict": str(recipe.num_predict),
            },
        )
        mlflow_genai_api.set_prompt_alias(
            name=prompt_name,
            alias=alias,
            version=int(prompt_ver.version),
        )
        registered_versions[prompt_name] = int(prompt_ver.version)
    return registered_versions


def load_recipe_from_mlflow_registry(
    task: PromptTask,
    *,
    fallback_recipe: PromptRecipeSpec,
    alias: str = "production",
    tracking_uri: str | None = None,
) -> PromptRecipeSpec:
    """Resolve an EduAI prompt from MLflow 3.x Prompt Registry (`@alias`) with automatic YAML fallback."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        return fallback_recipe

    try:
        import mlflow
        import mlflow.genai as mlflow_genai_api
        from mlflow.exceptions import MlflowException

        mlflow.set_tracking_uri(uri)
        prompt_name = mlflow_prompt_name(task)
        loaded = mlflow_genai_api.load_prompt(f"prompts:/{prompt_name}@{alias}")
        template = str(getattr(loaded, "template", "") or "").strip()
        if not template:
            return fallback_recipe
        tags = getattr(loaded, "tags", {}) or {}
        recipe_id = str(tags.get("recipe_id") or f"{fallback_recipe.recipe_id}@mlflow-v{loaded.version}")
        if fallback_recipe.system_template:
            return fallback_recipe.model_copy(
                update={
                    "recipe_id": recipe_id,
                    "system_template": template,
                }
            )
        return fallback_recipe
    except (ImportError, OSError, RuntimeError, ValueError, KeyError, requests.RequestException, MlflowException) as exc:
        LOG.debug("MLflow Prompt Registry lookup skipped for %s@%s (%s); using local YAML recipe.", task, alias, exc)
        return fallback_recipe


def aggregate_feedback_telemetry(traces_path: Path) -> list[dict[str, object]]:
    """Aggregate zero-PII thumbs-up/down telemetry from `eduai_traces.jsonl` by recipe & model."""
    if not traces_path.is_file():
        return []

    buckets: dict[tuple[str, str, str, str, str, str], list[int]] = {}
    for raw_line in traces_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict) or "helpful" not in rec:
            continue
        key = (
            str(rec.get("recipe_id") or "unknown"),
            str(rec.get("prompt_sha256") or "unknown"),
            str(rec.get("mode") or "unknown"),
            str(rec.get("rag_mode") or "none"),
            str(rec.get("rerank_mode") or "off"),
            str(rec.get("model") or "unknown"),
        )
        counts = buckets.setdefault(key, [0, 0])
        if bool(rec.get("helpful")):
            counts[0] += 1
        else:
            counts[1] += 1

    summary: list[dict[str, object]] = []
    for (recipe_id, prompt_sha256, mode, rag_mode, rerank_mode, model), (up_n, down_n) in sorted(buckets.items()):
        total = up_n + down_n
        summary.append(
            {
                "recipe_id": recipe_id,
                "prompt_sha256": prompt_sha256,
                "mode": mode,
                "rag_mode": rag_mode,
                "rerank_mode": rerank_mode,
                "model": model,
                "helpful_n": up_n,
                "unhelpful_n": down_n,
                "total_feedback_n": total,
                "helpful_rate_pct": round(100.0 * up_n / total, 2) if total > 0 else 0.0,
            }
        )
    return summary


def log_feedback_summary_to_mlflow(
    traces_path: Path,
    *,
    tracking_uri: str | None = None,
    experiment_name: str = "eduoss-eduai-feedback-ab",
) -> list[str]:
    """Log aggregated zero-PII leadership feedback cohorts to MLflow for prompt A/B comparisons."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    rows = aggregate_feedback_telemetry(traces_path)
    if not rows or not is_mlflow_genai_available(uri):
        return []

    import mlflow

    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment(experiment_name)
    run_ids: list[str] = []
    for row in rows:
        run_name = f"feedback-{row['recipe_id']}-{row['model']}"
        with mlflow.start_run(run_name=run_name) as run:
            mlflow.log_params(
                {
                    "recipe_id": str(row["recipe_id"]),
                    "prompt_sha256": str(row["prompt_sha256"]),
                    "mode": str(row["mode"]),
                    "rag_mode": str(row["rag_mode"]),
                    "rerank_mode": str(row["rerank_mode"]),
                    "model": str(row["model"]),
                }
            )
            mlflow.log_metrics(
                {
                    "helpful_n": float(int(row["helpful_n"])),  # type: ignore[arg-type]
                    "unhelpful_n": float(int(row["unhelpful_n"])),  # type: ignore[arg-type]
                    "total_feedback_n": float(int(row["total_feedback_n"])),  # type: ignore[arg-type]
                    "helpful_rate_pct": float(row["helpful_rate_pct"]),  # type: ignore[arg-type]
                }
            )
            run_ids.append(str(run.info.run_id))
    return run_ids
