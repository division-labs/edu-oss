"""MLflow 3.x GenAI tracing, Prompt Registry sync, and zero-PII feedback telemetry for EduAI.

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
import re
import sys
import time
from collections.abc import Generator, Mapping
from pathlib import Path
from typing import Any

import requests

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from audit_ledger import (
    REDACTED_BLOCKED_PROMPT,
    PromptRetentionMode,
    contains_pii_indicator,
    resolve_prompt_retention_mode,
    strip_numbers_and_pii,
)
from prompt_registry import PromptRecipeCatalog, PromptRecipeSpec, PromptTask
from scripts.api_contracts import MlflowExperimentSpec
from scripts.governance_manifest import (
    load_classification_taxonomy,
    resolve_classification_tags,
    resolve_domain_owner,
)
from scripts.runtime_env import resolve_mlflow_tracking_uri
from scripts.service_clients import ensure_mlflow_experiment, resolve_reachable_mlflow_uri

LOG = logging.getLogger(__name__)

_REACHABILITY_CACHE: dict[str, tuple[float, bool]] = {}
_REACHABILITY_TTL_S = 30.0
_PROMPT_NAME_PREFIX = "eduoss-eduai-"
_ACTIVE_AGENT_MODEL_ID: str | None = None


class _NoOpSpan:
    """Zero-overhead span stub returned when MLflow tracing is disabled or unreachable."""

    request_id: str | None = None

    def set_inputs(self, _inputs: object) -> None:
        return None

    def set_outputs(self, _outputs: object) -> None:
        return None

    def set_attributes(self, _attributes: Mapping[str, object]) -> None:
        return None

    def set_attribute(self, _key: str, _value: object) -> None:
        return None


def is_mlflow_genai_available(tracking_uri: str | None = None, *, timeout_s: float = 1.5) -> bool:
    """Return True only when MLflow tracking is configured and reachable without blocking requests.

    Args:
        tracking_uri: Optional tracking URI override.
        timeout_s: HTTP reachability probe timeout in seconds.

    Returns:
        True when MLflow GenAI tracing is enabled and reachable.
    """
    # Short-circuit immediately when GenAI tracing is explicitly disabled via env.
    if os.getenv("EDUOSS_MLFLOW_GENAI_ENABLED", "true").strip().lower() in {"0", "false", "no", "off"}:
        return False
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    # Return early when no tracking URI is configured.
    if not uri:
        return False
    # Probe local file/SQLite stores directly without TTL caching.
    if uri.startswith(("sqlite:", "file:")):
        return resolve_reachable_mlflow_uri(uri, timeout=timeout_s) is not None
    # Reject non-HTTP/HTTPS schemes after local store handling.
    if not uri.startswith(("http://", "https://")):
        return False

    # Reuse recent HTTP probe results within `_REACHABILITY_TTL_S` to avoid request stalls.
    now = time.monotonic()
    cached = _REACHABILITY_CACHE.get(uri)
    if cached is not None and (now - cached[0]) < _REACHABILITY_TTL_S:
        return cached[1]

    # Run bounded HTTP health check and update reachability cache.
    ok = resolve_reachable_mlflow_uri(uri, timeout=timeout_s) is not None
    _REACHABILITY_CACHE[uri] = (now, ok)
    return ok


def sanitize_prompt_for_trace(
    question: str,
    *,
    status: str = "allowed",
    retention_mode: PromptRetentionMode | None = None,
) -> dict[str, object]:
    """Scrub prompt text for MLflow GenAI spans using the exact `audit_ledger.py` retention policy.

    Args:
        question: Raw user prompt text.
        status: Execution status string (`allowed`, `blocked_*`, or `disabled_*`).
        retention_mode: Optional retention mode override.

    Returns:
        PII-scrubbed dictionary containing prompt hash, length, and optional preview.
    """
    # Resolve retention posture and compute non-reversible prompt SHA-256 metadata.
    mode = resolve_prompt_retention_mode() if retention_mode is None else retention_mode
    raw_q = str(question or "")
    q_sha256 = hashlib.sha256(raw_q.encode("utf-8")).hexdigest()
    q_chars = len(raw_q)
    # Identify blocked or disabled requests so rejected prompts are never logged verbatim.
    norm_status = str(status or "allowed").strip().lower()
    is_blocked = norm_status.startswith(("blocked", "disabled"))

    # Seed base telemetry fields shared across all retention policies.
    payload: dict[str, object] = {
        "question_sha256": q_sha256,
        "question_chars": q_chars,
        "prompt_retention_mode": mode,
    }
    # Under `hash_only`, omit prompt text completely.
    if mode == "hash_only":
        payload["prompt_redacted"] = True
        return payload

    # Under `redact_blocked`, redact blocked inputs and scrub numbers when PII markers appear.
    if mode == "redact_blocked":
        if is_blocked:
            # Substitute fixed sentinel for blocked/disabled prompts.
            payload["question_preview"] = REDACTED_BLOCKED_PROMPT
            payload["prompt_redacted"] = True
            return payload
        # Scrub digits and emails when PII indicators match allowed prompts.
        if contains_pii_indicator(raw_q):
            payload["question_preview"] = strip_numbers_and_pii(raw_q)[:240]
            payload["prompt_redacted"] = True
        else:
            # Truncate clean prompts to 240 chars for trace previewing.
            payload["question_preview"] = raw_q[:240]
            payload["prompt_redacted"] = False
        return payload

    # Retain 240-char preview under explicit non-standup `full` retention mode.
    payload["question_preview"] = raw_q[:240]
    payload["prompt_redacted"] = False
    return payload


def _ensure_tracking_uri(uri: str) -> None:
    """Set MLflow tracking URI only when changed so active OpenTelemetry SpanProcessors are never shut down.

    Args:
        uri: Target MLflow tracking URI.
    """
    import mlflow

    if mlflow.get_tracking_uri() != uri:
        mlflow.set_tracking_uri(uri)


def _ensure_genai_experiment(uri: str, experiment_name: str) -> Any:
    """Create or activate an EduAI GenAI experiment via shared Pydantic `MlflowExperimentSpec`.

    Args:
        uri: MLflow tracking URI.
        experiment_name: Target experiment name.

    Returns:
        Active MLflow experiment object.
    """
    # Resolve governance classification tags and delegate experiment creation.
    sens_tag, ferpa_tag = resolve_classification_tags(default_sensitivity_rank=2, default_privacy_rank=1)
    return ensure_mlflow_experiment(
        MlflowExperimentSpec(
            name=experiment_name,
            # Attach descriptive summary and sensitivity metadata for OpenMetadata/MLflow parity.
            description="EduAI System-1 Decider, Text-to-SQL & Cookbook RAG prompt versions, agent traces, and user feedback telemetry.",
            sensitivity_level=sens_tag,
            ferpa_tier=ferpa_tag,
            ml_family="genai_prompts",
            # Resolve domain owner tag from environment or governance defaults.
            domain_owner=resolve_domain_owner(env_var="EDUOSS_GENAI_DOMAIN_OWNER"),
        ),
        tracking_uri=uri,
    )


@contextlib.contextmanager
def eduai_trace_span(
    name: str,
    *,
    span_type: str = "CHAIN",
    inputs: Mapping[str, object] | None = None,
    attributes: Mapping[str, object] | None = None,
    tracking_uri: str | None = None,
    experiment_name: str = "eduoss-eduai-genai",
    agent_model_name: str | None = None,
) -> Generator[Any, None, None]:
    """Emit a PII-scrubbed MLflow 3.x GenAI span when MLflow is reachable, else yield a zero-cost stub.

    Args:
        name: Trace span display name.
        span_type: MLflow GenAI span type (`CHAIN`, `LLM`, `RETRIEVER`, etc.).
        inputs: Optional sanitized span input dictionary.
        attributes: Optional key-value attributes attached to the span.
        tracking_uri: Optional tracking URI override.
        experiment_name: Target MLflow experiment name.
        agent_model_name: Optional active logged model name override.

    Yields:
        Active MLflow span or `_NoOpSpan` stub when tracing is unavailable.
    """
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        yield _NoOpSpan()
        return

    # Import MLflow lazily so core EduAI stays functional without `--profile ml`.
    try:
        import mlflow
        from mlflow.exceptions import MlflowException
    except ImportError as exc:
        # Handle missing optional mlflow package gracefully.
        LOG.debug("MLflow GenAI tracing unavailable (%s); continuing without trace.", exc)
        yield _NoOpSpan()
        return

    # Initialize tracking URI, experiment, and active agent model for root spans.
    try:
        # Update tracking URI only if changed, then activate experiment on root spans.
        _ensure_tracking_uri(uri)
        if mlflow.get_current_active_span() is None:
            # Ensure GenAI experiment is active before binding the agent model.
            _ensure_genai_experiment(uri, experiment_name)
            # Bind explicit model name or cached active EduAI agent version ID.
            if agent_model_name and hasattr(mlflow, "set_active_model"):
                mlflow.set_active_model(name=agent_model_name)
            # Reuse cached active agent version ID when no per-call override is supplied.
            elif _ACTIVE_AGENT_MODEL_ID and hasattr(mlflow, "set_active_model"):
                mlflow.set_active_model(model_id=_ACTIVE_AGENT_MODEL_ID)
    # Degrade gracefully to a no-op span on transient MLflow connectivity errors.
    except (OSError, RuntimeError, ValueError, requests.RequestException, MlflowException) as exc:
        LOG.debug("MLflow GenAI tracing unavailable (%s); continuing without trace.", exc)
        yield _NoOpSpan()
        return

    # Start MLflow span, populate optional inputs/attributes, and yield to caller.
    with mlflow.start_span(name=name, span_type=span_type) as span:
        if inputs is not None:
            span.set_inputs(dict(inputs))
        # Attach normalized span attributes when supplied.
        if attributes is not None:
            span.set_attributes({str(k): v for k, v in attributes.items()})
        yield span


def set_span_token_usage(span: Any, ollama_response: Mapping[str, object]) -> None:
    """Attach real Ollama prompt/completion token counts to an MLflow 3.x LLM span (`Tokens` column).

    Args:
        span: Active MLflow span or `_NoOpSpan` stub.
        ollama_response: Raw JSON response dictionary returned by Ollama.
    """
    # Extract non-negative integer token counts from Ollama telemetry fields.
    in_raw = ollama_response.get("prompt_eval_count")
    out_raw = ollama_response.get("eval_count")
    in_tok = int(in_raw) if isinstance(in_raw, (int, float)) and not isinstance(in_raw, bool) and in_raw >= 0 else 0
    out_tok = int(out_raw) if isinstance(out_raw, (int, float)) and not isinstance(out_raw, bool) and out_raw >= 0 else 0
    # Skip attribute emission when Ollama reported zero tokens.
    if in_tok == 0 and out_tok == 0:
        return
    span.set_attribute(
        "mlflow.chat.tokenUsage",
        {
            # Populate standard MLflow 3.x token usage schema keys.
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
        },
    )


def log_trace_user_feedback(
    *,
    trace_id: str,
    helpful: bool,
    mode: str = "",
    recipe_id: str = "",
    model: str = "",
    tracking_uri: str | None = None,
) -> bool:
    """Attach a zero-PII HUMAN helpfulness assessment directly onto an MLflow 3.x Trace.

    Args:
        trace_id: Target MLflow trace identifier.
        helpful: Boolean thumbs-up/down indicator.
        mode: Execution mode label (`text_to_sql` or `policy_qa`).
        recipe_id: Active prompt recipe identifier.
        model: Local LLM model identifier.
        tracking_uri: Optional MLflow tracking URI override.

    Returns:
        True when feedback was logged to MLflow; False when skipped or failed.
    """
    tid = trace_id.strip()
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not tid or not is_mlflow_genai_available(uri):
        return False

    # Import MLflow assessment types lazily when MLflow is reachable.
    try:
        import mlflow
        from mlflow.entities import AssessmentSource
        from mlflow.exceptions import MlflowException
    except ImportError as exc:
        # Skip trace feedback gracefully when mlflow is not installed.
        LOG.debug("MLflow trace feedback skipped for %s (%s).", tid, exc)
        return False

    # Attach HUMAN assessment metadata onto the recorded trace without PII.
    try:
        # Sync tracking URI before submitting trace assessment.
        _ensure_tracking_uri(uri)
        mlflow.log_feedback(
            trace_id=tid,
            # Record binary helpfulness rating sourced from EduAI UI controls.
            name="user_helpful",
            # Cast helpfulness flag to strict bool for MLflow assessment schema.
            value=bool(helpful),
            # Attribute feedback to human UI action with cohort metadata.
            source=AssessmentSource(source_type="HUMAN", source_id="eduai_ui"),
            metadata={
                # Tag cohort dimensions for prompt A/B analytics.
                "mode": mode,
                "recipe_id": recipe_id,
                "model": model,
            },
        )
        return True
    # Swallow transient tracking server failures so UI feedback calls remain resilient.
    except (OSError, RuntimeError, ValueError, requests.RequestException, MlflowException) as exc:
        LOG.debug("MLflow trace feedback skipped for %s (%s).", tid, exc)
        return False


def register_eduai_agent_version(
    catalog: PromptRecipeCatalog,
    *,
    model_name: str | None = None,
    tracking_uri: str | None = None,
    experiment_name: str = "eduoss-eduai-genai",
) -> str | None:
    """Register and activate a versioned EduAI Logged Model (`Agent versions`) tied to active prompt recipes & model.

    Args:
        catalog: Loaded EduAI `PromptRecipeCatalog` instance.
        model_name: Optional primary Ollama model name override.
        tracking_uri: Optional MLflow tracking URI override.
        experiment_name: Target MLflow experiment name.

    Returns:
        Registered or active MLflow logged model ID, or None if unavailable.
    """
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        return None

    # Import MLflow client lazily only after reachability succeeds.
    import mlflow
    from mlflow.exceptions import MlflowException

    # Resolve active LLMs, collect recipe hashes, and register an external agent model.
    try:
        # Ensure target MLflow experiment exists and read configured LLM names.
        exp = _ensure_genai_experiment(uri, experiment_name)
        active_llm = (model_name or os.getenv("OLLAMA_MODEL", "gemma4:26b")).strip() or "gemma4:26b"
        # Resolve task-specific decider model configured for SystemOne guardrails.
        decider_llm = resolve_task_model_name("decider")
        # Record RAG configuration and model parameters for reproducibility.
        recipe_params: dict[str, str] = {
            "ollama_model": active_llm,
            # Include decider model and default RAG mode in agent parameters.
            "decider_model": decider_llm,
            "rag_mode": str(catalog.rag_config.default_mode),
            # Include reranker mode and top_k settings on the logged model.
            "rerank_mode": str(catalog.rag_config.rerank_mode),
            "rag_top_k": str(catalog.rag_config.top_k),
        }
        # Hash active recipe IDs and prompt SHA-256 digests into a deterministic bundle version.
        sha_parts: list[str] = [active_llm, decider_llm]
        for task in ("decider", "reranker", "policy_qa", "text_to_sql", "ticket_triage"):
            if task in catalog.active_recipes:
                rec = catalog.get_recipe(task)
                # Bind task recipe ID and prompt digest into logged model params.
                recipe_params[f"recipe_{task}"] = rec.recipe_id
                recipe_params[f"sha_{task}"] = rec.prompt_sha256()
                sha_parts.append(f"{task}:{rec.prompt_sha256()}")
        # Derive deterministic 8-char bundle digest and sanitized agent version name.
        bundle_sha = hashlib.sha256("|".join(sha_parts).encode("utf-8")).hexdigest()[:8]
        safe_llm = active_llm.replace(":", "-").replace("/", "-")
        agent_name = f"eduoss-eduai-{safe_llm}-{bundle_sha}"

        # Reuse an existing logged model matching `agent_name` to keep startup idempotent.
        if hasattr(mlflow, "search_logged_models"):
            try:
                # Query logged models within the experiment filtered by deterministic name.
                existing_models = mlflow.search_logged_models(
                    experiment_ids=[exp.experiment_id],
                    filter_string=f"name = '{agent_name}'",
                    output_format="list",
                )
                # Activate and return existing model ID if already registered.
                if existing_models:
                    existing_id = str(getattr(existing_models[0], "model_id", ""))
                    if existing_id:
                        global _ACTIVE_AGENT_MODEL_ID
                        # Cache model ID globally so subsequent trace spans attach to it.
                        _ACTIVE_AGENT_MODEL_ID = existing_id
                        if hasattr(mlflow, "set_active_model"):
                            mlflow.set_active_model(model_id=existing_id)
                        return existing_id
            # Ignore search_logged_models differences across MLflow builds.
            except (MlflowException, RuntimeError, ValueError, TypeError):
                pass

        # Create a new external agent model when no matching bundle version exists yet.
        if hasattr(mlflow, "create_external_model"):
            bi_perim = ",".join(sorted(load_classification_taxonomy().bi_allowed_sensitivity_tags()))
            logged = mlflow.create_external_model(
                name=agent_name,
                # Store recipe params and sensitivity perimeter tags on the agent model.
                model_type="agent",
                params=recipe_params,
                tags={
                    "eduoss.component": "eduai",
                    # Pin bundle digest and allowed BI sensitivity levels.
                    "eduoss.bundle_sha256": bundle_sha,
                    "eduoss.sensitivity_perimeter": bi_perim,
                },
                experiment_id=exp.experiment_id,
            )
            # Cache and activate newly registered external model ID.
            _ACTIVE_AGENT_MODEL_ID = str(logged.model_id)
            if hasattr(mlflow, "set_active_model"):
                mlflow.set_active_model(model_id=logged.model_id)
            return str(logged.model_id)
        # Fallback for MLflow builds lacking `create_external_model`.
        if hasattr(mlflow, "set_active_model"):
            active = mlflow.set_active_model(name=agent_name)
            return str(getattr(active, "model_id", agent_name))
        return None
    # Swallow transient tracking errors so agent startup never blocks local serving.
    except (ImportError, OSError, RuntimeError, ValueError, requests.RequestException, MlflowException) as exc:
        LOG.debug("MLflow Agent Version registration skipped (%s).", exc)
        return None


def _eduoss_ferpa_zero_pii_guard_fn(inputs: dict[str, object], outputs: dict[str, object]) -> bool:
    """Verify zero unredacted emails or SSNs appear in trace payloads.

    Args:
        inputs: Trace input payload dictionary.
        outputs: Trace output payload dictionary.

    Returns:
        True when neither SSNs nor email addresses appear in serialized payloads.
    """
    # Scan stringified inputs and outputs for unredacted SSNs or email addresses.
    blob = f"{inputs!r} {outputs!r}"
    if re.search(r"\b\d{3}-\d{2}-\d{4}\b", blob):
        return False
    # Reject any unredacted RFC-like email patterns in trace payloads.
    if re.search(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", blob):
        return False
    return True


def _eduoss_sql_guard_verified_fn(outputs: dict[str, object]) -> bool:
    """Confirm each EduAI trace completed inside L1/L2 SQL guardrails or cleanly refused."""
    status = str((outputs or {}).get("status") or "").strip().lower()
    return status in {"ok", "blocked_by_decider", "blocked_by_sql_sentinel"}


def _eduoss_first_pass_no_repair_fn(outputs: dict[str, object]) -> bool:
    """Track whether Text-to-SQL succeeded on attempt 1 without needing K<=3 repair retries."""
    return not bool((outputs or {}).get("repaired", False))


def get_local_eduai_code_scorers() -> tuple[object, ...]:
    """Return deterministic, zero-LLM code-based scorers for local `mlflow.genai.evaluate()` runs.

    Returns:
        Tuple of registered MLflow `@scorer` callables.
    """
    from mlflow.genai.scorers import scorer

    # Wrap deterministic FERPA, SQL guardrail, and repair-free scorers for evaluation.
    return (
        scorer(
            _eduoss_ferpa_zero_pii_guard_fn,
            # Register zero-PII guard scorer.
            name="eduoss_ferpa_zero_pii_guard",
            description="Verify zero unredacted emails, SSNs, or blocked PII appear in trace payloads.",
        ),
        # Confirm every traced request stayed within L1/L2 SQL guardrails.
        scorer(
            _eduoss_sql_guard_verified_fn,
            name="eduoss_sql_guard_verified",
            description="Confirm each EduAI trace completed inside L1/L2 SQL guardrails or cleanly refused.",
        ),
        # Track first-pass SQL validity without K<=3 repair loops.
        scorer(
            _eduoss_first_pass_no_repair_fn,
            name="eduoss_first_pass_no_repair",
            description="Track whether Text-to-SQL succeeded on attempt 1 without needing K<=3 repair retries.",
        ),
    )


def sync_benchmark_dataset_to_mlflow(
    records: list[dict[str, object]],
    *,
    dataset_name: str = "eduoss_eduai_benchmark_v1",
    tracking_uri: str | None = None,
    experiment_name: str = "eduoss-eduai-genai",
) -> str | None:
    """Create or update an MLflow 3.x Evaluation Dataset (`Datasets` tab) from cleanroom benchmark cases.

    Args:
        records: List of benchmark input/expectation record dictionaries.
        dataset_name: Target MLflow GenAI dataset name.
        tracking_uri: Optional MLflow tracking URI override.
        experiment_name: Target MLflow experiment name.

    Returns:
        MLflow dataset ID string if synced, else None.
    """
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not records or not is_mlflow_genai_available(uri):
        return None

    # Import GenAI datasets API lazily once tracking server is confirmed reachable.
    import mlflow.genai.datasets as genai_datasets
    from mlflow.exceptions import MlflowException

    # Find or create the evaluation dataset, then merge cleanroom benchmark records.
    try:
        # Ensure experiment exists and check for an existing dataset by name.
        exp = _ensure_genai_experiment(uri, experiment_name)
        existing = genai_datasets.search_datasets(
            # Filter datasets inside the GenAI experiment by exact name.
            experiment_ids=[exp.experiment_id],
            # Match dataset name exactly to avoid duplicate dataset creation.
            filter_string=f"name = '{dataset_name}'",
        )
        # Reuse existing dataset when present; otherwise initialize with governance tags.
        if existing:
            ds = genai_datasets.get_dataset(dataset_id=existing[0].dataset_id)
        else:
            # Resolve allowed BI sensitivity levels for dataset governance tagging.
            bi_perim = ",".join(sorted(load_classification_taxonomy().bi_allowed_sensitivity_tags()))
            ds = genai_datasets.create_dataset(
                name=dataset_name,
                # Bind dataset to the GenAI experiment and allowed sensitivity tags.
                experiment_id=exp.experiment_id,
                tags={
                    "eduoss.component": "eduai",
                    "eduoss.sensitivity_perimeter": bi_perim,
                },
            )
        # Idempotently upsert benchmark rows into the MLflow dataset.
        ds.merge_records(records)
        return str(ds.dataset_id)
    # Swallow transient tracking errors so offline evaluation keeps running.
    except (ImportError, OSError, RuntimeError, ValueError, requests.RequestException, MlflowException) as exc:
        LOG.debug("MLflow Evaluation Dataset sync skipped (%s).", exc)
        return None


def bootstrap_eduai_mlflow_genai(
    catalog: PromptRecipeCatalog,
    *,
    benchmark_records: list[dict[str, object]] | None = None,
    model_name: str | None = None,
    alias: str = "production",
    tracking_uri: str | None = None,
    experiment_name: str = "eduoss-eduai-genai",
    dataset_name: str = "eduoss_eduai_benchmark_v1",
) -> dict[str, object]:
    """Idempotently bootstrap active EduAI MLflow 3.x surfaces (Agent Version, Prompts + Model Config, optional Dataset).

    Args:
        catalog: Loaded EduAI `PromptRecipeCatalog` instance.
        benchmark_records: Optional cleanroom benchmark records to sync as a Dataset.
        model_name: Optional primary Ollama model name override.
        alias: Prompt Registry alias to assign (default `production`).
        tracking_uri: Optional MLflow tracking URI override.
        experiment_name: Target MLflow experiment name.
        dataset_name: Target MLflow evaluation dataset name.

    Returns:
        Summary dictionary with availability flag, agent model ID, prompt versions, and dataset ID.
    """
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        return {
            # Report unavailable status cleanly when MLflow is disabled or unreachable.
            "available": False,
            "agent_model_id": None,
            "prompts": {},
            "dataset_id": None,
        }

    # Register active agent version first so prompt sync can link prompts to it.
    agent_id = register_eduai_agent_version(
        catalog,
        # Forward optional LLM override and experiment context.
        model_name=model_name,
        tracking_uri=uri,
        experiment_name=experiment_name,
    )
    # Sync all YAML prompt templates and link versions to `agent_id`.
    prompts = sync_catalog_to_mlflow_prompts(
        catalog,
        alias=alias,
        # Link synced prompt versions back to the active logged agent model.
        tracking_uri=uri,
        experiment_name=experiment_name,
        agent_model_id=agent_id,
    )
    # Optionally sync cleanroom benchmark records into MLflow Evaluation Datasets.
    dataset_id = (
        sync_benchmark_dataset_to_mlflow(
            benchmark_records,
            # Bind dataset to the configured GenAI experiment.
            dataset_name=dataset_name,
            tracking_uri=uri,
            experiment_name=experiment_name,
        )
        # Skip dataset creation when no benchmark records are provided.
        if benchmark_records
        else None
    )
    # Return summary of bootstrapped MLflow GenAI artifacts.
    return {
        "available": True,
        # Expose registered agent ID, prompt version map, and optional dataset ID.
        "agent_model_id": agent_id,
        "prompts": prompts,
        "dataset_id": dataset_id,
    }


def mlflow_prompt_name(task: PromptTask) -> str:
    """Return canonical MLflow 3.x Prompt Registry name for an EduAI prompt task."""
    return f"{_PROMPT_NAME_PREFIX}{task}"


def resolve_task_model_name(task: PromptTask) -> str:
    """Return the configured local Ollama model pinned for an EduAI prompt task."""
    if task in {"decider", "reranker"}:
        return os.getenv("EDUOSS_EDUAI_DECIDER_MODEL", "pplx-decider-flash").strip() or "pplx-decider-flash"
    return os.getenv("OLLAMA_MODEL", "gemma4:26b").strip() or "gemma4:26b"


def build_prompt_model_config(task: PromptTask, recipe: PromptRecipeSpec) -> dict[str, object]:
    """Build native MLflow 3.x PromptModelConfig dictionary for a recipe.

    Args:
        task: EduAI prompt task key.
        recipe: Active `PromptRecipeSpec` configuration.

    Returns:
        Dictionary matching MLflow PromptModelConfig schema.
    """
    return {
        # Pin Ollama provider, task model, and sampling parameters.
        "provider": "ollama",
        "model_name": resolve_task_model_name(task),
        "temperature": float(recipe.temperature),
        "max_tokens": int(recipe.num_predict),
        # Attach decider/reranker threshold and recipe ID as extra parameters.
        "extra_params": {
            "threshold": float(recipe.threshold),
            "recipe_id": recipe.recipe_id,
        },
    }


def sync_catalog_to_mlflow_prompts(
    catalog: PromptRecipeCatalog,
    *,
    alias: str = "production",
    tasks: tuple[PromptTask, ...] | None = None,
    tracking_uri: str | None = None,
    experiment_name: str = "eduoss-eduai-genai",
    agent_model_id: str | None = None,
) -> dict[str, int]:
    """Register active `prompt_recipes.yaml` templates and Model Config into MLflow 3.x Prompt Registry.

    Args:
        catalog: Loaded EduAI `PromptRecipeCatalog` instance.
        alias: Prompt Registry alias to update (default `production`).
        tasks: Optional subset of prompt tasks to sync.
        tracking_uri: Optional MLflow tracking URI override.
        experiment_name: Target MLflow experiment name.
        agent_model_id: Optional logged agent model ID to link prompt versions against.

    Returns:
        Mapping of MLflow prompt names to registered integer versions.
    """
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        return {}

    # Import GenAI prompt registry client lazily after reachability passes.
    import mlflow.genai as mlflow_genai_api
    from mlflow.exceptions import MlflowException
    from mlflow.tracking import MlflowClient

    # Ensure GenAI experiment exists and instantiate tracking client.
    exp = _ensure_genai_experiment(uri, experiment_name)
    client = MlflowClient(tracking_uri=uri)
    target_tasks: tuple[PromptTask, ...] = tasks or (
        # Sync all five core EduAI prompt tasks by default.
        "decider",
        "reranker",
        # Include policy Q&A, Text-to-SQL, and ticket triage tasks.
        "policy_qa",
        "text_to_sql",
        "ticket_triage",
    )
    registered_versions: dict[str, int] = {}

    # Iterate through target tasks and register new prompt versions when SHA or model differs.
    for task in target_tasks:
        # Skip tasks absent from the active recipe map.
        if task not in catalog.active_recipes:
            continue
        # Fetch active recipe specification and extract system prompt text.
        recipe = catalog.get_recipe(task)
        # Prefer explicit `system_template`; serialize decider Noul questions as JSON fallback.
        template_text = recipe.system_template.strip()
        if not template_text and recipe.noul_questions:
            template_text = json.dumps(recipe.render_systemone_questions(), sort_keys=True)
        # Skip tasks with empty prompt content.
        if not template_text:
            continue

        # Compute prompt name, expected SHA-256 digest, and target ModelConfig.
        prompt_name = mlflow_prompt_name(task)
        target_sha = recipe.prompt_sha256()
        # Build native PromptModelConfig capturing Ollama model and hyperparameters.
        target_model_cfg = build_prompt_model_config(task, recipe)
        ver_int: int | None = None
        # Check whether the current aliased prompt version already matches SHA and model.
        try:
            # Load currently aliased version metadata from MLflow Prompt Registry.
            current_ver = client.get_prompt_version_by_alias(prompt_name, alias)
            cur_tags = (getattr(current_ver, "tags", None) or {}) if current_ver is not None else {}
            cur_cfg = getattr(current_ver, "model_config", None)
            # Handle both dict-like and attribute-based model_config objects.
            cur_model = cur_cfg.get("model_name") if isinstance(cur_cfg, Mapping) else getattr(cur_cfg, "model_name", None)
            # Reuse existing version when prompt digest and model name already match.
            if (
                current_ver is not None
                and str(cur_tags.get("prompt_sha256", "")) == target_sha
                # Require matching target Ollama model name before skipping re-registration.
                and str(cur_model or "") == str(target_model_cfg["model_name"])
            ):
                ver_int = int(current_ver.version)
        except (MlflowException, RuntimeError, ValueError):
            # Register a new prompt version when alias lookup misses or errors.
            ver_int = None

        # Register a new immutable prompt version and advance the target alias when changed.
        if ver_int is None:
            prompt_ver = mlflow_genai_api.register_prompt(
                # Register template body and commit message for the new prompt version.
                name=prompt_name,
                # Store non-empty prompt template body.
                template=template_text,
                commit_message=f"Sync recipe {recipe.recipe_id} ({target_sha}) from prompt_recipes.yaml",
                # Attach recipe provenance and inference hyperparameters as tags.
                tags={
                    "recipe_id": recipe.recipe_id,
                    # Record prompt SHA-256 and task name for drift detection.
                    "prompt_sha256": target_sha,
                    "task": task,
                    # Record temperature and max token budget on the prompt version.
                    "temperature": str(recipe.temperature),
                    "num_predict": str(recipe.num_predict),
                },
                model_config=target_model_cfg,
            )
            # Point alias (e.g. `production`) to the newly registered version.
            ver_int = int(prompt_ver.version)
            mlflow_genai_api.set_prompt_alias(
                name=prompt_name,
                # Update target alias to point at the newly created version.
                alias=alias,
                version=ver_int,
            )
        # Associate prompt metadata with the GenAI experiment ID so UI tabs surface it.
        try:
            # Read existing prompt tags to append the experiment ID without overwriting others.
            existing_info = client.get_prompt(prompt_name)
            existing_tags = (existing_info.tags or {}) if existing_info is not None else {}
            raw_ids = str(existing_tags.get("_mlflow_experiment_ids", "")).strip(",")
            # Append `exp.experiment_id` to comma-delimited `_mlflow_experiment_ids` tag if absent.
            exp_ids = [eid.strip() for eid in raw_ids.split(",") if eid.strip()]
            if str(exp.experiment_id) not in exp_ids:
                exp_ids.append(str(exp.experiment_id))
                # Persist comma-wrapped experiment ID list so MLflow UI lists the prompt.
                mlflow_genai_api.set_prompt_tag(
                    name=prompt_name,
                    key="_mlflow_experiment_ids",
                    value=f",{','.join(exp_ids)},",
                )
        # Ignore optional prompt-tag errors on older tracking servers.
        except (MlflowException, RuntimeError, ValueError):
            pass
        # Link registered prompt version to the active agent model when provided.
        if agent_model_id:
            try:
                client.link_prompt_version_to_model(prompt_name, str(ver_int), agent_model_id)
            except (MlflowException, RuntimeError, ValueError):
                pass
        # Record active version number for this prompt name.
        registered_versions[prompt_name] = ver_int
    return registered_versions


def load_recipe_from_mlflow_registry(
    task: PromptTask,
    *,
    fallback_recipe: PromptRecipeSpec,
    alias: str = "production",
    tracking_uri: str | None = None,
) -> PromptRecipeSpec:
    """Resolve an EduAI prompt and Model Config from MLflow 3.x Prompt Registry (`@alias`) with YAML fallback.

    Args:
        task: EduAI prompt task key.
        fallback_recipe: Local YAML `PromptRecipeSpec` used when MLflow is unreachable.
        alias: Prompt Registry alias to load (default `production`).
        tracking_uri: Optional MLflow tracking URI override.

    Returns:
        Resolved `PromptRecipeSpec` (either MLflow-backed or local YAML fallback).
    """
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    # Short-circuit immediately when MLflow tracking is unreachable.
    if not is_mlflow_genai_available(uri):
        return fallback_recipe

    # Import MLflow GenAI client lazily so offline deployments incur zero import overhead.
    try:
        import mlflow.genai as mlflow_genai_api
        from mlflow.exceptions import MlflowException
    except ImportError as exc:
        # Degrade to local YAML recipe when mlflow package is absent.
        LOG.debug("MLflow Prompt Registry lookup skipped for %s@%s (%s); using local YAML recipe.", task, alias, exc)
        return fallback_recipe

    # Fetch aliased prompt version and overlay template/ModelConfig onto fallback recipe.
    try:
        # Ensure tracking URI matches and load prompt version by alias.
        _ensure_tracking_uri(uri)
        prompt_name = mlflow_prompt_name(task)
        loaded = mlflow_genai_api.load_prompt(f"prompts:/{prompt_name}@{alias}")
        template = str(getattr(loaded, "template", "") or "").strip()
        # Fall back cleanly when the loaded registry template is empty.
        if not template:
            return fallback_recipe
        tags = getattr(loaded, "tags", {}) or {}
        model_cfg = getattr(loaded, "model_config", None)
        # Overlay recipe_id and system_template from MLflow prompt metadata.
        recipe_id = str(tags.get("recipe_id") or f"{fallback_recipe.recipe_id}@mlflow-v{loaded.version}")
        updates: dict[str, object] = {"recipe_id": recipe_id}
        # Only replace system_template when the local recipe uses one.
        if fallback_recipe.system_template:
            updates["system_template"] = template
        # Extract temperature and token limits from PromptModelConfig if configured.
        if model_cfg is not None:
            if isinstance(model_cfg, Mapping):
                cfg_temp = model_cfg.get("temperature")
                cfg_max = model_cfg.get("max_tokens")
            else:
                # Support Pydantic/dataclass model_config attributes as well as dicts.
                cfg_temp = getattr(model_cfg, "temperature", None)
                cfg_max = getattr(model_cfg, "max_tokens", None)
            if isinstance(cfg_temp, (int, float)):
                updates["temperature"] = float(cfg_temp)
            # Clamp max_tokens updates to valid EduAI recipe bounds.
            if isinstance(cfg_max, int) and 32 <= cfg_max <= 4096:
                updates["num_predict"] = cfg_max
        # Return updated recipe copy preserving non-overridden YAML fields.
        return fallback_recipe.model_copy(update=updates)
    except (OSError, RuntimeError, ValueError, KeyError, requests.RequestException, MlflowException) as exc:
        LOG.debug("MLflow Prompt Registry lookup skipped for %s@%s (%s); using local YAML recipe.", task, alias, exc)
        return fallback_recipe


def aggregate_feedback_telemetry(traces_path: Path) -> list[dict[str, object]]:
    """Aggregate zero-PII thumbs-up/down telemetry from `eduai_traces.jsonl` by recipe & model.

    Args:
        traces_path: Filesystem path to `eduai_traces.jsonl`.

    Returns:
        List of aggregated cohort dictionaries sorted by recipe and model dimensions.
    """
    if not traces_path.is_file():
        return []

    # Group feedback counts by `(recipe_id, prompt_sha256, mode, rag_mode, rerank_mode, model)`.
    buckets: dict[tuple[str, str, str, str, str, str], list[int]] = {}
    for raw_line in traces_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        # Skip blank lines in trace log.
        if not line:
            continue
        # Parse each JSONL trace line safely, skipping malformed or non-feedback entries.
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        # Ignore trace records lacking explicit thumbs-up/down feedback.
        if not isinstance(rec, dict) or "helpful" not in rec:
            continue
        # Build zero-PII cohort key from recipe, prompt hash, mode, and model.
        key = (
            str(rec.get("recipe_id") or "unknown"),
            str(rec.get("prompt_sha256") or "unknown"),
            str(rec.get("mode") or "unknown"),
            # Include RAG retrieval and reranker settings in cohort grouping.
            str(rec.get("rag_mode") or "none"),
            str(rec.get("rerank_mode") or "off"),
            str(rec.get("model") or "unknown"),
        )
        # Increment `[helpful_n, unhelpful_n]` counters for this cohort.
        counts = buckets.setdefault(key, [0, 0])
        if bool(rec.get("helpful")):
            counts[0] += 1
        else:
            counts[1] += 1

    # Convert cohort count buckets into sorted summary dictionaries with approval rate.
    summary: list[dict[str, object]] = []
    for (recipe_id, prompt_sha256, mode, rag_mode, rerank_mode, model), (up_n, down_n) in sorted(buckets.items()):
        total = up_n + down_n
        summary.append(
            {
                # Emit cohort dimensions and aggregate counts.
                "recipe_id": recipe_id,
                "prompt_sha256": prompt_sha256,
                "mode": mode,
                "rag_mode": rag_mode,
                # Include rerank mode, model name, and thumbs-up/down counts.
                "rerank_mode": rerank_mode,
                "model": model,
                "helpful_n": up_n,
                "unhelpful_n": down_n,
                # Compute total feedback volume and percentage helpfulness rate.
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
    """Log aggregated zero-PII leadership feedback cohorts to MLflow for prompt A/B comparisons.

    Args:
        traces_path: Filesystem path to `eduai_traces.jsonl`.
        tracking_uri: Optional MLflow tracking URI override.
        experiment_name: Target MLflow feedback experiment name.

    Returns:
        List of created MLflow run ID strings.
    """
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    rows = aggregate_feedback_telemetry(traces_path)
    # Exit early if no feedback rows exist or MLflow tracking is offline.
    if not rows or not is_mlflow_genai_available(uri):
        return []

    import mlflow

    # Ensure feedback experiment exists and log one MLflow run per recipe/model cohort.
    _ensure_genai_experiment(uri, experiment_name)
    run_ids: list[str] = []
    for row in rows:
        run_name = f"feedback-{row['recipe_id']}-{row['model']}"
        # Open an MLflow run per cohort to record params and aggregated feedback metrics.
        with mlflow.start_run(run_name=run_name) as run:
            # Record non-PII cohort identifiers as MLflow run params.
            mlflow.log_params(
                {
                    "recipe_id": str(row["recipe_id"]),
                    "prompt_sha256": str(row["prompt_sha256"]),
                    # Include execution mode alongside RAG/rerank configuration.
                    "mode": str(row["mode"]),
                    # Include RAG, rerank, and model parameters.
                    "rag_mode": str(row["rag_mode"]),
                    "rerank_mode": str(row["rerank_mode"]),
                    "model": str(row["model"]),
                }
            )
            # Extract numeric counters safely before emitting MLflow metrics.
            helpful_n = row["helpful_n"]
            unhelpful_n = row["unhelpful_n"]
            total_feedback_n = row["total_feedback_n"]
            helpful_rate_pct = row["helpful_rate_pct"]
            # Log numeric helpfulness counts and percentage rate for A/B comparison charts.
            mlflow.log_metrics(
                {
                    "helpful_n": float(helpful_n) if isinstance(helpful_n, (int, float)) else 0.0,
                    "unhelpful_n": float(unhelpful_n) if isinstance(unhelpful_n, (int, float)) else 0.0,
                    # Include total feedback count and approval percentage.
                    "total_feedback_n": float(total_feedback_n) if isinstance(total_feedback_n, (int, float)) else 0.0,
                    "helpful_rate_pct": float(helpful_rate_pct) if isinstance(helpful_rate_pct, (int, float)) else 0.0,
                }
            )
            # Record created run ID for caller reporting.
            run_ids.append(str(run.info.run_id))
    return run_ids
