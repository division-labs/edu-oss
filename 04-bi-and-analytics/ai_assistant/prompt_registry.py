"""Declarative, layered YAML Prompt & System-1 `noul` Recipe Registry for EduAI + MLflow A/B testing (#268)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from runtime_env import resolve_blueprint_path

PromptTask = Literal["decider", "reranker", "policy_qa", "text_to_sql", "ticket_triage"]

DEFAULT_PROMPT_RECIPES_REL = Path("04-bi-and-analytics") / "ai_assistant" / "prompt_recipes.yaml"
DEFAULT_PROMPT_RECIPES_PATH = REPO_ROOT / DEFAULT_PROMPT_RECIPES_REL

_TASK_ENV_MAP: dict[PromptTask, str] = {
    "decider": "EDUOSS_PROMPT_DECIDER",
    "reranker": "EDUOSS_PROMPT_RERANKER",
    "policy_qa": "EDUOSS_PROMPT_POLICY_QA",
    "text_to_sql": "EDUOSS_PROMPT_TEXT_TO_SQL",
    "ticket_triage": "EDUOSS_PROMPT_TICKET_TRIAGE",
}


class NoulQuestionSpec(BaseModel):
    """Editable System-1 `/v1/systemone` `noul` binary classifier question specification."""

    model_config = ConfigDict(extra="forbid")

    instructions: str = Field(..., min_length=4, max_length=1200)
    true_criteria: str = Field(..., min_length=2, max_length=400)
    false_criteria: str = Field(..., min_length=2, max_length=400)

    def to_systemone_dict(self, **format_kwargs: str) -> dict[str, object]:
        """Render the exact JSON object expected by Ollama `/v1/systemone`.

        Args:
            **format_kwargs: Optional named placeholder values interpolated into `instructions`.

        Returns:
            System-1 `noul` classifier dictionary with `type`, `instructions`, and `criteria`.
        """
        # Interpolate optional runtime template placeholders before building the payload.
        instr = self.instructions.format(**format_kwargs) if format_kwargs else self.instructions
        # Emit the System-1 binary classifier schema with explicit true and false criteria.
        return {
            "type": "noul",
            "instructions": instr,
            "criteria": {"true": self.true_criteria, "false": self.false_criteria},
        }


class PromptRecipeSpec(BaseModel):
    """Versioned, hash-pinned EduAI prompt or System-1 `noul` recipe usable live and in MLflow A/B tests."""

    model_config = ConfigDict(extra="forbid")

    recipe_id: str = Field(default="", max_length=80)
    task: PromptTask
    description: str = Field(default="", max_length=400)
    system_template: str = Field(default="", max_length=16000)
    noul_questions: dict[str, NoulQuestionSpec] = Field(default_factory=dict)
    temperature: float = Field(default=0.0, ge=0.0, le=1.5)
    num_predict: int = Field(default=420, ge=32, le=4096)
    threshold: float = Field(default=0.50, ge=0.0, le=1.0)

    @field_validator("recipe_id")
    @classmethod
    def _clean_id(cls, val: str) -> str:
        return val.strip()

    def prompt_sha256(self) -> str:
        """Return a deterministic 16-char SHA-256 fingerprint of this recipe for MLflow & audit traces.

        Returns:
            16-character lowercase hexadecimal SHA-256 digest of the canonical recipe payload.
        """
        # Serialize recipe parameters in sorted-key compact JSON so hashes stay reproducible across runs.
        canonical = json.dumps(
            {
                "task": self.task,
                "system_template": self.system_template,
                # Sort noul questions by key so YAML key ordering cannot perturb the digest.
                "noul_questions": {k: v.model_dump() for k, v in sorted(self.noul_questions.items())},
                "temperature": self.temperature,
                "num_predict": self.num_predict,
                "threshold": self.threshold,
            },
            # Compact separators eliminate whitespace drift when comparing MLflow experiment runs.
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    def render_system(self, **kwargs: str) -> str:
        """Render `system_template` safely with named placeholders."""
        return self.system_template.format(**kwargs)

    def render_systemone_questions(self) -> dict[str, dict[str, object]]:
        """Render all `noul_questions` into Ollama `/v1/systemone` format."""
        return {key: spec.to_systemone_dict() for key, spec in self.noul_questions.items()}


class RagConfigSpec(BaseModel):
    """Declarative Cookbook RAG tuning knobs and glossary-grounded domain synonyms (zero Python edits)."""

    model_config = ConfigDict(extra="forbid")

    default_mode: Literal["fts5", "dense", "hybrid", "hybrid_rrf"] = "hybrid"
    rerank_mode: Literal["off", "systemone", "cross_encoder"] = "off"
    top_k: int = Field(default=3, ge=1, le=12)
    alpha: float = Field(default=0.68, ge=0.0, le=1.0)
    min_fts_score: float = Field(default=4.5, ge=0.0, le=100.0)
    min_fts_coverage: float = Field(default=0.30, ge=0.0, le=1.0)
    min_dense_score: float = Field(default=0.45, ge=0.0, le=1.0)
    min_citation_ratio: float = Field(default=0.65, ge=0.0, le=1.0)
    min_citation_score: float = Field(default=0.60, ge=0.0, le=1.0)
    only_cited_sources: bool = True
    domain_synonyms: dict[str, tuple[str, ...]] = Field(default_factory=dict)

    @field_validator("rerank_mode", mode="before")
    @classmethod
    def _coerce_yaml_off(cls, val: object) -> object:
        """Handle YAML 1.1 parsing unquoted `off` as boolean False."""
        if val is False or val is None:
            return "off"
        return val


class PromptRecipeCatalog(BaseModel):
    """Layered registry of active and A/B-testable EduAI prompt/`noul` recipes plus RAG config."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    active_recipes: dict[PromptTask, str] = Field(default_factory=dict)
    rag_config: RagConfigSpec = Field(default_factory=RagConfigSpec)
    recipes: dict[str, PromptRecipeSpec] = Field(default_factory=dict)

    def get_recipe(self, task: PromptTask, recipe_id: str | None = None) -> PromptRecipeSpec:
        """Resolve a recipe by explicit `recipe_id`, env override, or catalog active default.

        Args:
            task: Target EduAI prompt task identifier.
            recipe_id: Optional explicit recipe identifier overriding environment and catalog defaults.

        Returns:
            Validated `PromptRecipeSpec` stamped with its canonical `recipe_id`.
        """
        # Resolve precedence: explicit caller override, task environment variable, then catalog default.
        env_key = _TASK_ENV_MAP.get(task, "")
        env_val = os.getenv(env_key, "").strip() if env_key else ""
        chosen_id = (recipe_id or "").strip() or env_val or self.active_recipes.get(task, "")
        # Fail fast if the resolved identifier is absent from the loaded catalog.
        if not chosen_id or chosen_id not in self.recipes:
            raise KeyError(f"Prompt recipe {chosen_id!r} not found for task {task!r}.")
        # Guard against cross-task misconfiguration such as assigning a SQL recipe to routing.
        spec = self.recipes[chosen_id]
        if spec.task != task:
            raise ValueError(f"Recipe {chosen_id!r} belongs to task {spec.task!r}, expected {task!r}.")
        return spec if spec.recipe_id == chosen_id else spec.model_copy(update={"recipe_id": chosen_id})

    def list_task_recipes(self, task: PromptTask) -> list[PromptRecipeSpec]:
        """Return all registered recipe variants for `task` sorted by `recipe_id`.

        Args:
            task: Target EduAI prompt task identifier to filter by.

        Returns:
            Alphabetically sorted list of `PromptRecipeSpec` variants belonging to `task`.
        """
        # Ensure every returned recipe carries its catalog key as `recipe_id`.
        return [
            (spec if spec.recipe_id == rid else spec.model_copy(update={"recipe_id": rid}))
            for rid, spec in sorted(self.recipes.items())
            if spec.task == task
        ]


def _merge_recipe_yaml(base_data: dict[str, object], overlay_path: Path) -> dict[str, object]:
    """Deep-merge `active_recipes`, `rag_config`, and `recipes` from an overlay YAML file onto `base_data`.

    Args:
        base_data: Previously merged catalog dictionary representing lower-precedence layers.
        overlay_path: Path to the higher-precedence YAML overlay file to merge.

    Returns:
        New merged catalog dictionary incorporating overlay definitions without mutating `base_data`.
    """
    # Parse the overlay YAML safely and ignore empty or non-mapping documents.
    raw = yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return base_data
    # Copy existing top-level sections before merging so caller dictionaries are not mutated in place.
    base_active = base_data.get("active_recipes")
    base_recipes = base_data.get("recipes")
    base_rag = base_data.get("rag_config")
    # Normalize each copied section into a fresh mutable dictionary.
    merged_active: dict[str, object] = dict(base_active) if isinstance(base_active, dict) else {}
    merged_recipes: dict[str, object] = dict(base_recipes) if isinstance(base_recipes, dict) else {}
    merged_rag: dict[str, object] = dict(base_rag) if isinstance(base_rag, dict) else {}
    # Overlay active task pointers and named recipe definitions by key.
    if isinstance(raw.get("active_recipes"), dict):
        merged_active.update(raw["active_recipes"])
    if isinstance(raw.get("recipes"), dict):
        merged_recipes.update(raw["recipes"])
    # Deep-merge RAG tuning knobs while preserving inherited campus glossary synonyms.
    raw_rag = raw.get("rag_config")
    if isinstance(raw_rag, dict):
        base_syns = merged_rag.get("domain_synonyms")
        merged_syns: dict[str, object] = dict(base_syns) if isinstance(base_syns, dict) else {}
        # Apply scalar RAG overrides first, then re-merge domain synonym mappings on top.
        merged_rag.update(raw_rag)
        if isinstance(raw_rag.get("domain_synonyms"), dict):
            merged_syns.update(raw_rag["domain_synonyms"])
            merged_rag["domain_synonyms"] = merged_syns
    # Return the combined catalog dictionary with the overlay schema version taking precedence.
    return {
        "version": int(raw.get("version", base_data.get("version", 1))),
        "active_recipes": merged_active,
        "rag_config": merged_rag,
        # Include all merged base and campus-specific prompt recipes.
        "recipes": merged_recipes,
    }


def load_prompt_catalog(
    recipes_path: Path | None = None,
    *,
    extra_overlay_path: Path | None = None,
) -> PromptRecipeCatalog:
    """Load and validate the layered Prompt & System-1 `noul` Recipe Catalog (`core -> blueprint -> override`).

    Args:
        recipes_path: Optional explicit base YAML path replacing the default core recipes file.
        extra_overlay_path: Optional highest-precedence YAML overlay merged after blueprint overrides.

    Returns:
        Validated `PromptRecipeCatalog` combining all active YAML layers.
    """
    # Start from the core repository recipe catalog before applying campus overlays.
    base_file = recipes_path or DEFAULT_PROMPT_RECIPES_PATH
    data: dict[str, object] = {"version": 1, "active_recipes": {}, "recipes": {}}
    if base_file.is_file():
        data = _merge_recipe_yaml(data, base_file)

    # Layer optional campus blueprint overlay (`$EDUOSS_BLUEPRINT_DIR/overrides/prompt_recipes.yaml` or resolved path).
    if recipes_path is None:
        bp_resolved = resolve_blueprint_path(str(DEFAULT_PROMPT_RECIPES_REL), REPO_ROOT)
        if bp_resolved.is_file() and bp_resolved.resolve() != base_file.resolve():
            data = _merge_recipe_yaml(data, bp_resolved)
        # Check the explicit campus overrides directory when a blueprint root is configured.
        bp_dir = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
        if bp_dir:
            override_file = Path(bp_dir) / "overrides" / "prompt_recipes.yaml"
            # Avoid double-merging if `resolve_blueprint_path` already loaded this exact file.
            if override_file.is_file() and override_file.resolve() != bp_resolved.resolve():
                data = _merge_recipe_yaml(data, override_file)

    # Apply any caller-supplied or environment-pinned overlay file last so experiments win.
    if extra_overlay_path is not None and extra_overlay_path.is_file():
        data = _merge_recipe_yaml(data, extra_overlay_path)

    # Stamp `recipe_id` onto each parsed recipe dictionary before Pydantic validation.
    raw_recipes = data.get("recipes")
    if isinstance(raw_recipes, dict):
        stamped: dict[str, object] = {}
        # Preserve the YAML mapping key as the canonical recipe identifier on each spec.
        for rid, entry in raw_recipes.items():
            if isinstance(entry, dict):
                stamped[str(rid)] = {"recipe_id": str(rid), **entry}
        data["recipes"] = stamped
    # Validate the fully merged catalog against strict Pydantic schemas.
    return PromptRecipeCatalog.model_validate(data)


def _path_mtime_ns(path: Path | None) -> int:
    """Return file mtime_ns (or 0 when absent) so VSCodium YAML edits hot-reload cleanly.

    Args:
        path: Optional filesystem path whose nanosecond modification timestamp should be read.

    Returns:
        File `st_mtime_ns` integer, or `0` if `path` is `None` or cannot be stat'd.
    """
    # Missing optional overlay paths contribute a zero timestamp to the cache key.
    if path is None:
        return 0
    try:
        # Read nanosecond modification time so rapid editor saves invalidate the LRU cache.
        return path.stat().st_mtime_ns
    except OSError:
        return 0


@lru_cache(maxsize=8)
def _cached_default_catalog(
    blueprint_dir: str,
    env_override: str,
    base_mtime_ns: int,
    bp_mtime_ns: int,
    env_mtime_ns: int,
) -> PromptRecipeCatalog:
    """Cache the default layered prompt catalog keyed by active paths and file mtimes.

    Args:
        blueprint_dir: Active `EDUOSS_BLUEPRINT_DIR` environment value.
        env_override: Active `EDUOSS_PROMPT_RECIPES_FILE` override path string.
        base_mtime_ns: Nanosecond mtime of the core `prompt_recipes.yaml` file.
        bp_mtime_ns: Nanosecond mtime of the campus blueprint override YAML file.
        env_mtime_ns: Nanosecond mtime of the environment override YAML file.

    Returns:
        Cached `PromptRecipeCatalog` instance for the current layer paths and timestamps.
    """
    # Bind mtime parameters into the LRU key so any YAML edit triggers a fresh catalog reload.
    _ = (base_mtime_ns, bp_mtime_ns, env_mtime_ns)
    override = Path(env_override) if env_override else None
    return load_prompt_catalog(extra_overlay_path=override)


def get_prompt_catalog(*, recipes_path: Path | None = None) -> PromptRecipeCatalog:
    """Return cached `PromptRecipeCatalog` with automatic mtime hot-reload on YAML edits.

    Args:
        recipes_path: Optional explicit base YAML path that bypasses the default LRU cache.

    Returns:
        Validated `PromptRecipeCatalog` reflecting the latest on-disk YAML layers.
    """
    # Bypass the default LRU cache when callers pass an explicit catalog path such as in tests.
    if recipes_path is not None:
        return load_prompt_catalog(recipes_path=recipes_path)
    # Resolve optional campus blueprint and environment override paths for cache-key fingerprinting.
    bp_dir = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
    env_override = os.getenv("EDUOSS_PROMPT_RECIPES_FILE", "").strip()
    bp_override = (Path(bp_dir) / "overrides" / "prompt_recipes.yaml") if bp_dir else None
    env_path = Path(env_override) if env_override else None
    # Key the LRU cache by every active layer's mtime_ns so YAML edits hot-reload automatically.
    return _cached_default_catalog(
        bp_dir,
        env_override,
        _path_mtime_ns(DEFAULT_PROMPT_RECIPES_PATH),
        # Track both campus blueprint and single-file override timestamps alongside the core file.
        _path_mtime_ns(bp_override),
        _path_mtime_ns(env_path),
    )


def clear_prompt_catalog_cache() -> None:
    """Clear cached prompt catalog after runtime prompt updates or during tests."""
    _cached_default_catalog.cache_clear()
