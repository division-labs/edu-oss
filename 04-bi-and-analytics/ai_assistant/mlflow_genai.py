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
    """Return True only when MLflow tracking is configured and reachable without blocking requests."""
    if os.getenv("EDUOSS_MLFLOW_GENAI_ENABLED", "true").strip().lower() in {"0", "false", "no", "off"}:
        return False
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not uri:
        return False
    if uri.startswith(("sqlite:", "file:")):
        return resolve_reachable_mlflow_uri(uri, timeout=timeout_s) is not None
    if not uri.startswith(("http://", "https://")):
        return False

    now = time.monotonic()
    cached = _REACHABILITY_CACHE.get(uri)
    if cached is not None and (now - cached[0]) < _REACHABILITY_TTL_S:
        return cached[1]

    ok = resolve_reachable_mlflow_uri(uri, timeout=timeout_s) is not None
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


def _ensure_tracking_uri(uri: str) -> None:
    """Set MLflow tracking URI only when changed so active OpenTelemetry SpanProcessors are never shut down."""
    import mlflow

    if mlflow.get_tracking_uri() != uri:
        mlflow.set_tracking_uri(uri)


def _ensure_genai_experiment(uri: str, experiment_name: str) -> Any:
    """Create or activate an EduAI GenAI experiment via shared Pydantic `MlflowExperimentSpec`."""
    sens_tag, ferpa_tag = resolve_classification_tags(default_sensitivity_rank=2, default_privacy_rank=1)
    return ensure_mlflow_experiment(
        MlflowExperimentSpec(
            name=experiment_name,
            description="EduAI System-1 Decider, Text-to-SQL & Cookbook RAG prompt versions, agent traces, and user feedback telemetry.",
            sensitivity_level=sens_tag,
            ferpa_tier=ferpa_tag,
            ml_family="genai_prompts",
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
    """Emit a PII-scrubbed MLflow 3.x GenAI span when MLflow is reachable, else yield a zero-cost stub."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        yield _NoOpSpan()
        return

    try:
        import mlflow
        from mlflow.exceptions import MlflowException
    except ImportError as exc:
        LOG.debug("MLflow GenAI tracing unavailable (%s); continuing without trace.", exc)
        yield _NoOpSpan()
        return

    try:
        _ensure_tracking_uri(uri)
        if mlflow.get_current_active_span() is None:
            _ensure_genai_experiment(uri, experiment_name)
            if agent_model_name and hasattr(mlflow, "set_active_model"):
                mlflow.set_active_model(name=agent_model_name)
            elif _ACTIVE_AGENT_MODEL_ID and hasattr(mlflow, "set_active_model"):
                mlflow.set_active_model(model_id=_ACTIVE_AGENT_MODEL_ID)
    except (OSError, RuntimeError, ValueError, requests.RequestException, MlflowException) as exc:
        LOG.debug("MLflow GenAI tracing unavailable (%s); continuing without trace.", exc)
        yield _NoOpSpan()
        return

    with mlflow.start_span(name=name, span_type=span_type) as span:
        if inputs is not None:
            span.set_inputs(dict(inputs))
        if attributes is not None:
            span.set_attributes({str(k): v for k, v in attributes.items()})
        yield span


def set_span_token_usage(span: Any, ollama_response: Mapping[str, object]) -> None:
    """Attach real Ollama prompt/completion token counts to an MLflow 3.x LLM span (`Tokens` column)."""
    in_raw = ollama_response.get("prompt_eval_count")
    out_raw = ollama_response.get("eval_count")
    in_tok = int(in_raw) if isinstance(in_raw, (int, float)) and not isinstance(in_raw, bool) and in_raw >= 0 else 0
    out_tok = int(out_raw) if isinstance(out_raw, (int, float)) and not isinstance(out_raw, bool) and out_raw >= 0 else 0
    if in_tok == 0 and out_tok == 0:
        return
    span.set_attribute(
        "mlflow.chat.tokenUsage",
        {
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
    """Attach a zero-PII HUMAN helpfulness assessment directly onto an MLflow 3.x Trace."""
    tid = trace_id.strip()
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not tid or not is_mlflow_genai_available(uri):
        return False

    try:
        import mlflow
        from mlflow.entities import AssessmentSource
        from mlflow.exceptions import MlflowException
    except ImportError as exc:
        LOG.debug("MLflow trace feedback skipped for %s (%s).", tid, exc)
        return False

    try:
        _ensure_tracking_uri(uri)
        mlflow.log_feedback(
            trace_id=tid,
            name="user_helpful",
            value=bool(helpful),
            source=AssessmentSource(source_type="HUMAN", source_id="eduai_ui"),
            metadata={
                "mode": mode,
                "recipe_id": recipe_id,
                "model": model,
            },
        )
        return True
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
    """Register and activate a versioned EduAI Logged Model (`Agent versions`) tied to active prompt recipes & model."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        return None

    import mlflow
    from mlflow.exceptions import MlflowException

    try:
        exp = _ensure_genai_experiment(uri, experiment_name)
        active_llm = (model_name or os.getenv("OLLAMA_MODEL", "gemma4:26b")).strip() or "gemma4:26b"
        decider_llm = resolve_task_model_name("decider")
        recipe_params: dict[str, str] = {
            "ollama_model": active_llm,
            "decider_model": decider_llm,
            "rag_mode": str(catalog.rag_config.default_mode),
            "rerank_mode": str(catalog.rag_config.rerank_mode),
            "rag_top_k": str(catalog.rag_config.top_k),
        }
        sha_parts: list[str] = [active_llm, decider_llm]
        for task in ("decider", "reranker", "policy_qa", "text_to_sql", "ticket_triage"):
            if task in catalog.active_recipes:
                rec = catalog.get_recipe(task)
                recipe_params[f"recipe_{task}"] = rec.recipe_id
                recipe_params[f"sha_{task}"] = rec.prompt_sha256()
                sha_parts.append(f"{task}:{rec.prompt_sha256()}")
        bundle_sha = hashlib.sha256("|".join(sha_parts).encode("utf-8")).hexdigest()[:8]
        safe_llm = active_llm.replace(":", "-").replace("/", "-")
        agent_name = f"eduoss-eduai-{safe_llm}-{bundle_sha}"

        if hasattr(mlflow, "search_logged_models"):
            try:
                existing_models = mlflow.search_logged_models(
                    experiment_ids=[exp.experiment_id],
                    filter_string=f"name = '{agent_name}'",
                    output_format="list",
                )
                if existing_models:
                    existing_id = str(getattr(existing_models[0], "model_id", ""))
                    if existing_id:
                        global _ACTIVE_AGENT_MODEL_ID
                        _ACTIVE_AGENT_MODEL_ID = existing_id
                        if hasattr(mlflow, "set_active_model"):
                            mlflow.set_active_model(model_id=existing_id)
                        return existing_id
            except (MlflowException, RuntimeError, ValueError, TypeError):
                pass

        if hasattr(mlflow, "create_external_model"):
            bi_perim = ",".join(sorted(load_classification_taxonomy().bi_allowed_sensitivity_tags()))
            logged = mlflow.create_external_model(
                name=agent_name,
                model_type="agent",
                params=recipe_params,
                tags={
                    "eduoss.component": "eduai",
                    "eduoss.bundle_sha256": bundle_sha,
                    "eduoss.sensitivity_perimeter": bi_perim,
                },
                experiment_id=exp.experiment_id,
            )
            _ACTIVE_AGENT_MODEL_ID = str(logged.model_id)
            if hasattr(mlflow, "set_active_model"):
                mlflow.set_active_model(model_id=logged.model_id)
            return str(logged.model_id)
        if hasattr(mlflow, "set_active_model"):
            active = mlflow.set_active_model(name=agent_name)
            return str(getattr(active, "model_id", agent_name))
        return None
    except (ImportError, OSError, RuntimeError, ValueError, requests.RequestException, MlflowException) as exc:
        LOG.debug("MLflow Agent Version registration skipped (%s).", exc)
        return None


def _eduoss_ferpa_zero_pii_guard_fn(inputs: dict[str, object], outputs: dict[str, object]) -> bool:
    """Verify zero unredacted emails or SSNs appear in trace payloads."""
    blob = f"{inputs!r} {outputs!r}"
    if re.search(r"\b\d{3}-\d{2}-\d{4}\b", blob):
        return False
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
    """Return deterministic, zero-LLM code-based scorers for local `mlflow.genai.evaluate()` runs."""
    from mlflow.genai.scorers import scorer

    return (
        scorer(
            _eduoss_ferpa_zero_pii_guard_fn,
            name="eduoss_ferpa_zero_pii_guard",
            description="Verify zero unredacted emails, SSNs, or blocked PII appear in trace payloads.",
        ),
        scorer(
            _eduoss_sql_guard_verified_fn,
            name="eduoss_sql_guard_verified",
            description="Confirm each EduAI trace completed inside L1/L2 SQL guardrails or cleanly refused.",
        ),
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
    """Create or update an MLflow 3.x Evaluation Dataset (`Datasets` tab) from cleanroom benchmark cases."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not records or not is_mlflow_genai_available(uri):
        return None

    import mlflow.genai.datasets as genai_datasets
    from mlflow.exceptions import MlflowException

    try:
        exp = _ensure_genai_experiment(uri, experiment_name)
        existing = genai_datasets.search_datasets(
            experiment_ids=[exp.experiment_id],
            filter_string=f"name = '{dataset_name}'",
        )
        if existing:
            ds = genai_datasets.get_dataset(dataset_id=existing[0].dataset_id)
        else:
            bi_perim = ",".join(sorted(load_classification_taxonomy().bi_allowed_sensitivity_tags()))
            ds = genai_datasets.create_dataset(
                name=dataset_name,
                experiment_id=exp.experiment_id,
                tags={
                    "eduoss.component": "eduai",
                    "eduoss.sensitivity_perimeter": bi_perim,
                },
            )
        ds.merge_records(records)
        return str(ds.dataset_id)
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
    """Idempotently bootstrap active EduAI MLflow 3.x surfaces (Agent Version, Prompts + Model Config, optional Dataset)."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        return {
            "available": False,
            "agent_model_id": None,
            "prompts": {},
            "dataset_id": None,
        }

    agent_id = register_eduai_agent_version(
        catalog,
        model_name=model_name,
        tracking_uri=uri,
        experiment_name=experiment_name,
    )
    prompts = sync_catalog_to_mlflow_prompts(
        catalog,
        alias=alias,
        tracking_uri=uri,
        experiment_name=experiment_name,
        agent_model_id=agent_id,
    )
    dataset_id = (
        sync_benchmark_dataset_to_mlflow(
            benchmark_records,
            dataset_name=dataset_name,
            tracking_uri=uri,
            experiment_name=experiment_name,
        )
        if benchmark_records
        else None
    )
    return {
        "available": True,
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
    """Build native MLflow 3.x PromptModelConfig dictionary for a recipe."""
    return {
        "provider": "ollama",
        "model_name": resolve_task_model_name(task),
        "temperature": float(recipe.temperature),
        "max_tokens": int(recipe.num_predict),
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
    """Register active `prompt_recipes.yaml` templates and Model Config into MLflow 3.x Prompt Registry."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        return {}

    import mlflow.genai as mlflow_genai_api
    from mlflow.exceptions import MlflowException
    from mlflow.tracking import MlflowClient

    exp = _ensure_genai_experiment(uri, experiment_name)
    client = MlflowClient(tracking_uri=uri)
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
        target_sha = recipe.prompt_sha256()
        target_model_cfg = build_prompt_model_config(task, recipe)
        ver_int: int | None = None
        try:
            current_ver = client.get_prompt_version_by_alias(prompt_name, alias)
            cur_tags = (getattr(current_ver, "tags", None) or {}) if current_ver is not None else {}
            cur_cfg = getattr(current_ver, "model_config", None)
            cur_model = cur_cfg.get("model_name") if isinstance(cur_cfg, Mapping) else getattr(cur_cfg, "model_name", None)
            if (
                current_ver is not None
                and str(cur_tags.get("prompt_sha256", "")) == target_sha
                and str(cur_model or "") == str(target_model_cfg["model_name"])
            ):
                ver_int = int(current_ver.version)
        except (MlflowException, RuntimeError, ValueError):
            ver_int = None

        if ver_int is None:
            prompt_ver = mlflow_genai_api.register_prompt(
                name=prompt_name,
                template=template_text,
                commit_message=f"Sync recipe {recipe.recipe_id} ({target_sha}) from prompt_recipes.yaml",
                tags={
                    "recipe_id": recipe.recipe_id,
                    "prompt_sha256": target_sha,
                    "task": task,
                    "temperature": str(recipe.temperature),
                    "num_predict": str(recipe.num_predict),
                },
                model_config=target_model_cfg,
            )
            ver_int = int(prompt_ver.version)
            mlflow_genai_api.set_prompt_alias(
                name=prompt_name,
                alias=alias,
                version=ver_int,
            )
        try:
            existing_info = client.get_prompt(prompt_name)
            existing_tags = (existing_info.tags or {}) if existing_info is not None else {}
            raw_ids = str(existing_tags.get("_mlflow_experiment_ids", "")).strip(",")
            exp_ids = [eid.strip() for eid in raw_ids.split(",") if eid.strip()]
            if str(exp.experiment_id) not in exp_ids:
                exp_ids.append(str(exp.experiment_id))
                mlflow_genai_api.set_prompt_tag(
                    name=prompt_name,
                    key="_mlflow_experiment_ids",
                    value=f",{','.join(exp_ids)},",
                )
        except (MlflowException, RuntimeError, ValueError):
            pass
        if agent_model_id:
            try:
                client.link_prompt_version_to_model(prompt_name, str(ver_int), agent_model_id)
            except (MlflowException, RuntimeError, ValueError):
                pass
        registered_versions[prompt_name] = ver_int
    return registered_versions


def load_recipe_from_mlflow_registry(
    task: PromptTask,
    *,
    fallback_recipe: PromptRecipeSpec,
    alias: str = "production",
    tracking_uri: str | None = None,
) -> PromptRecipeSpec:
    """Resolve an EduAI prompt and Model Config from MLflow 3.x Prompt Registry (`@alias`) with YAML fallback."""
    uri = resolve_mlflow_tracking_uri(tracking_uri)
    if not is_mlflow_genai_available(uri):
        return fallback_recipe

    try:
        import mlflow.genai as mlflow_genai_api
        from mlflow.exceptions import MlflowException
    except ImportError as exc:
        LOG.debug("MLflow Prompt Registry lookup skipped for %s@%s (%s); using local YAML recipe.", task, alias, exc)
        return fallback_recipe

    try:
        _ensure_tracking_uri(uri)
        prompt_name = mlflow_prompt_name(task)
        loaded = mlflow_genai_api.load_prompt(f"prompts:/{prompt_name}@{alias}")
        template = str(getattr(loaded, "template", "") or "").strip()
        if not template:
            return fallback_recipe
        tags = getattr(loaded, "tags", {}) or {}
        model_cfg = getattr(loaded, "model_config", None)
        recipe_id = str(tags.get("recipe_id") or f"{fallback_recipe.recipe_id}@mlflow-v{loaded.version}")
        updates: dict[str, object] = {"recipe_id": recipe_id}
        if fallback_recipe.system_template:
            updates["system_template"] = template
        if model_cfg is not None:
            if isinstance(model_cfg, Mapping):
                cfg_temp = model_cfg.get("temperature")
                cfg_max = model_cfg.get("max_tokens")
            else:
                cfg_temp = getattr(model_cfg, "temperature", None)
                cfg_max = getattr(model_cfg, "max_tokens", None)
            if isinstance(cfg_temp, (int, float)):
                updates["temperature"] = float(cfg_temp)
            if isinstance(cfg_max, int) and 32 <= cfg_max <= 4096:
                updates["num_predict"] = cfg_max
        return fallback_recipe.model_copy(update=updates)
    except (OSError, RuntimeError, ValueError, KeyError, requests.RequestException, MlflowException) as exc:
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

    _ensure_genai_experiment(uri, experiment_name)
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
            helpful_n = row["helpful_n"]
            unhelpful_n = row["unhelpful_n"]
            total_feedback_n = row["total_feedback_n"]
            helpful_rate_pct = row["helpful_rate_pct"]
            mlflow.log_metrics(
                {
                    "helpful_n": float(helpful_n) if isinstance(helpful_n, (int, float)) else 0.0,
                    "unhelpful_n": float(unhelpful_n) if isinstance(unhelpful_n, (int, float)) else 0.0,
                    "total_feedback_n": float(total_feedback_n) if isinstance(total_feedback_n, (int, float)) else 0.0,
                    "helpful_rate_pct": float(helpful_rate_pct) if isinstance(helpful_rate_pct, (int, float)) else 0.0,
                }
            )
            run_ids.append(str(run.info.run_id))
    return run_ids
