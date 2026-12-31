"""Offline Algorithm Playground host seam: plain-Python stage plugins validated by Pydantic v2.

Authors write ordinary Python functions accepting and returning plain JSON-serializable
`dict` / `list[dict]` payloads inside `workspace/algorithms/` without touching live `eduai`
serving code. This module enforces strict Pydantic v2 boundary validation, finite numeric
bounds, character budgets, and citation provenance integrity at the host seam.
"""

from __future__ import annotations

import hashlib
import importlib.util
import math
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

AlgorithmStage = Literal["chunk", "fuse", "rerank", "pack"]

STAGE_ENTRYPOINT_NAMES: dict[AlgorithmStage, str] = {
    "chunk": "chunk_section",
    "fuse": "fuse_candidates",
    "rerank": "rerank_hits",
    "pack": "pack_context",
}

_ANCHOR_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,127}$")


class PluginValidationError(ValueError):
    """Single-line actionable host-boundary error raised when a stage plugin violates invariants."""


def _assert_finite_float(value: float, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{field_name} must be finite (got {value!r})")
    return out


class ChunkSpec(BaseModel):
    """Pydantic v2 contract for a single chunk returned by a `chunk_section` plugin."""

    model_config = ConfigDict(extra="forbid")

    section_title: str = Field(..., min_length=1, max_length=240)
    anchor: str = Field(default="", max_length=128)
    content: str = Field(..., min_length=1, max_length=8000)

    @field_validator("section_title", "content")
    @classmethod
    def _strip_nonempty(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("must be non-empty")
        return cleaned

    @field_validator("anchor")
    @classmethod
    def _validate_anchor(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if cleaned and not _ANCHOR_SLUG_RE.match(cleaned):
            raise ValueError(f"invalid anchor slug {v!r}; use lowercase letters, digits, hyphens, or underscores")
        return cleaned


class ScoredCandidate(BaseModel):
    """Pydantic v2 contract for a scored retrieval candidate across `fuse` and `rerank` stages."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(..., min_length=1, max_length=128)
    page_path: str = Field(..., min_length=1, max_length=260)
    anchor: str = Field(default="", max_length=128)
    url: str = Field(..., min_length=1, max_length=400)
    page_title: str = Field(default="", max_length=240)
    section_title: str = Field(default="", max_length=240)
    office_id: str = Field(default="", max_length=64)
    sop_id: str = Field(default="", max_length=64)
    score: float
    term_coverage: float = Field(default=0.0, ge=0.0, le=1.0)
    snippet: str = Field(default="", max_length=1200)
    content: str = Field(default="", max_length=8000)
    retrieval_mode: str = Field(default="hybrid", max_length=32)

    @field_validator("score")
    @classmethod
    def _finite_score(cls, v: float) -> float:
        return _assert_finite_float(v, "score")

    @field_validator("term_coverage")
    @classmethod
    def _finite_coverage(cls, v: float) -> float:
        val = _assert_finite_float(v, "term_coverage")
        if val < 0.0 or val > 1.0:
            raise ValueError(f"term_coverage must lie in [0.0, 1.0], got {val}")
        return val


class PackedContext(BaseModel):
    """Pydantic v2 contract for context assembled by a `pack_context` plugin."""

    model_config = ConfigDict(extra="forbid")

    context_text: str = Field(default="")
    used_chunk_ids: list[str] = Field(default_factory=list)
    char_count: int = Field(default=0, ge=0)


@runtime_checkable
class ChunkPlugin(Protocol):
    """Optional typing Protocol for IDE autocomplete on `chunk_section` plugins."""

    def __call__(self, text: str, meta: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]: ...


@runtime_checkable
class FusePlugin(Protocol):
    """Optional typing Protocol for IDE autocomplete on `fuse_candidates` plugins."""

    def __call__(
        self, bm25_hits: list[dict[str, Any]], vec_hits: list[dict[str, Any]], params: dict[str, Any]
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class RerankPlugin(Protocol):
    """Optional typing Protocol for IDE autocomplete on `rerank_hits` plugins."""

    def __call__(
        self, query: str, candidates: list[dict[str, Any]], params: dict[str, Any]
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class PackPlugin(Protocol):
    """Optional typing Protocol for IDE autocomplete on `pack_context` plugins."""

    def __call__(self, query: str, hits: list[dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]: ...


def _compact_validation_error(stage: AlgorithmStage, exc: ValidationError) -> str:
    first = exc.errors()[0] if exc.errors() else {"loc": (), "msg": str(exc)}
    loc = ".".join(str(part) for part in first.get("loc", ())) or "payload"
    msg = str(first.get("msg", "validation failed")).replace("\n", " ")
    return f"Plugin stage '{stage}' failed host validation at '{loc}': {msg}"


def load_stage_plugin(plugin_path: Path | str, stage: AlgorithmStage) -> tuple[Callable[..., Any], str]:
    """Load a plain-Python stage function from disk and return `(callable, sha256_prefix)`."""
    if stage not in STAGE_ENTRYPOINT_NAMES:
        raise PluginValidationError(
            f"Unsupported stage {stage!r}; choose from {', '.join(STAGE_ENTRYPOINT_NAMES)}."
        )
    path = Path(plugin_path).resolve()
    if not path.is_file():
        raise PluginValidationError(f"Plugin file not found: {path}")
    if path.suffix != ".py":
        raise PluginValidationError(f"Plugin must be a .py file (got {path.name!r}).")

    source_bytes = path.read_bytes()
    digest = hashlib.sha256(source_bytes).hexdigest()[:12]
    mod_name = f"eduoss_algo_plugin_{stage}_{digest}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise PluginValidationError(f"Could not import plugin module from {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise PluginValidationError(f"Plugin {path.name} raised during import: {type(exc).__name__}: {exc}") from exc

    fn_name = STAGE_ENTRYPOINT_NAMES[stage]
    fn = getattr(module, fn_name, None)
    if not callable(fn):
        raise PluginValidationError(
            f"Plugin {path.name} must define callable `{fn_name}(...)` for stage '{stage}'."
        )
    return fn, digest


def execute_chunk_plugin(
    plugin_fn: Callable[..., Any],
    *,
    text: str,
    meta: Mapping[str, Any],
    params: Mapping[str, Any] | None = None,
    max_chunks: int = 128,
    max_chunk_chars: int = 8000,
) -> list[ChunkSpec]:
    """Run a `chunk_section` plugin and validate non-empty bounded chunk payloads."""
    try:
        raw = plugin_fn(str(text), dict(meta), dict(params or {}))
    except Exception as exc:
        raise PluginValidationError(f"Plugin stage 'chunk' raised {type(exc).__name__}: {exc}") from exc

    if not isinstance(raw, list):
        raise PluginValidationError(f"Plugin stage 'chunk' must return list[dict], got {type(raw).__name__}.")
    if len(raw) > max_chunks:
        raise PluginValidationError(f"Plugin stage 'chunk' returned {len(raw)} chunks, exceeding max_chunks={max_chunks}.")

    validated: list[ChunkSpec] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise PluginValidationError(f"Plugin stage 'chunk' item[{idx}] must be a dict, got {type(item).__name__}.")
        try:
            spec = ChunkSpec.model_validate(item)
        except ValidationError as exc:
            raise PluginValidationError(_compact_validation_error("chunk", exc)) from exc
        if len(spec.content) > max_chunk_chars:
            raise PluginValidationError(
                f"Plugin stage 'chunk' item[{idx}] content length {len(spec.content)} exceeds max_chunk_chars={max_chunk_chars}."
            )
        validated.append(spec)
    return validated


def _validate_scored_candidates_with_provenance(
    stage: Literal["fuse", "rerank"],
    raw: Any,
    *,
    host_candidates: Mapping[str, Mapping[str, Any]],
    max_k: int,
) -> list[ScoredCandidate]:
    """Enforce Pydantic schema, finite scores, `max_k`, and strict host-supplied citation provenance."""
    if not isinstance(raw, list):
        raise PluginValidationError(f"Plugin stage '{stage}' must return list[dict], got {type(raw).__name__}.")
    if len(raw) > max_k:
        raise PluginValidationError(f"Plugin stage '{stage}' returned {len(raw)} candidates, exceeding max_k={max_k}.")

    seen_ids: set[str] = set()
    validated: list[ScoredCandidate] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise PluginValidationError(f"Plugin stage '{stage}' item[{idx}] must be a dict, got {type(item).__name__}.")
        cid = str(item.get("chunk_id") or "")
        host_src = host_candidates.get(cid)
        if host_src is None:
            raise PluginValidationError(
                f"Plugin stage '{stage}' fabricated unknown chunk_id {cid!r} not present in host candidates."
            )
        if cid in seen_ids:
            raise PluginValidationError(f"Plugin stage '{stage}' returned duplicate chunk_id {cid!r}.")
        seen_ids.add(cid)

        # Provenance lock: plugins may reorder, rescore, drop, or narrow snippet/content within the
        # host chunk, but must never fabricate or alter page_path, anchor, or citation URL.
        for locked_key in ("page_path", "anchor", "url"):
            if locked_key in item and str(item[locked_key]) != str(host_src[locked_key]):
                raise PluginValidationError(
                    f"Plugin stage '{stage}' altered provenance field '{locked_key}' for chunk_id {cid!r}: "
                    f"got {item[locked_key]!r}, expected {host_src[locked_key]!r}."
                )

        merged = dict(host_src)
        merged.update(item)
        # Allow excerpt window narrowing within host content, never arbitrary fabricated prose.
        host_content = str(host_src.get("content", ""))
        cand_content = str(merged.get("content", ""))
        if cand_content and host_content and cand_content not in host_content:
            raise PluginValidationError(
                f"Plugin stage '{stage}' fabricated content not present in host chunk {cid!r}."
            )
        try:
            spec = ScoredCandidate.model_validate(merged)
        except ValidationError as exc:
            raise PluginValidationError(_compact_validation_error(stage, exc)) from exc
        validated.append(spec)
    return validated


def execute_fuse_plugin(
    plugin_fn: Callable[..., Any],
    *,
    bm25_hits: Sequence[Mapping[str, Any]],
    vec_hits: Sequence[Mapping[str, Any]],
    params: Mapping[str, Any] | None = None,
    max_k: int = 25,
) -> list[ScoredCandidate]:
    """Run a `fuse_candidates` plugin with strict provenance and score validation."""
    host_map: dict[str, dict[str, Any]] = {}
    bm25_payload = [dict(h) for h in bm25_hits]
    vec_payload = [dict(h) for h in vec_hits]
    for h in (*bm25_payload, *vec_payload):
        host_map.setdefault(str(h["chunk_id"]), h)
    try:
        raw = plugin_fn(bm25_payload, vec_payload, dict(params or {}))
    except Exception as exc:
        raise PluginValidationError(f"Plugin stage 'fuse' raised {type(exc).__name__}: {exc}") from exc
    return _validate_scored_candidates_with_provenance("fuse", raw, host_candidates=host_map, max_k=max_k)


def execute_rerank_plugin(
    plugin_fn: Callable[..., Any],
    *,
    query: str,
    candidates: Sequence[Mapping[str, Any]],
    params: Mapping[str, Any] | None = None,
    max_k: int = 25,
) -> list[ScoredCandidate]:
    """Run a `rerank_hits` plugin with strict provenance and score validation."""
    cand_payload = [dict(h) for h in candidates]
    host_map = {str(h["chunk_id"]): h for h in cand_payload}
    try:
        raw = plugin_fn(str(query), cand_payload, dict(params or {}))
    except Exception as exc:
        raise PluginValidationError(f"Plugin stage 'rerank' raised {type(exc).__name__}: {exc}") from exc
    return _validate_scored_candidates_with_provenance("rerank", raw, host_candidates=host_map, max_k=max_k)


def execute_pack_plugin(
    plugin_fn: Callable[..., Any],
    *,
    query: str,
    hits: Sequence[Mapping[str, Any]],
    params: Mapping[str, Any] | None = None,
    max_chars: int = 4500,
) -> PackedContext:
    """Run a `pack_context` plugin and enforce character budget and chunk provenance."""
    hit_payload = [dict(h) for h in hits]
    valid_ids = {str(h["chunk_id"]) for h in hit_payload}
    try:
        raw = plugin_fn(str(query), hit_payload, dict(params or {}))
    except Exception as exc:
        raise PluginValidationError(f"Plugin stage 'pack' raised {type(exc).__name__}: {exc}") from exc
    if not isinstance(raw, dict):
        raise PluginValidationError(f"Plugin stage 'pack' must return dict, got {type(raw).__name__}.")

    payload = dict(raw)
    if "char_count" not in payload and isinstance(payload.get("context_text"), str):
        payload["char_count"] = len(payload["context_text"])
    try:
        spec = PackedContext.model_validate(payload)
    except ValidationError as exc:
        raise PluginValidationError(_compact_validation_error("pack", exc)) from exc

    unknown_ids = [cid for cid in spec.used_chunk_ids if cid not in valid_ids]
    if unknown_ids:
        raise PluginValidationError(
            f"Plugin stage 'pack' referenced unknown chunk_id(s) {unknown_ids!r} absent from host hits."
        )
    if len(spec.context_text) > max_chars:
        raise PluginValidationError(
            f"Plugin stage 'pack' context_text length {len(spec.context_text)} exceeds max_chars={max_chars}."
        )
    if spec.char_count != len(spec.context_text):
        spec = spec.model_copy(update={"char_count": len(spec.context_text)})
    return spec


class StagePluginBinding:
    """Immutable host binding pairing a validated stage plugin with runtime parameters."""

    def __init__(
        self,
        *,
        stage: AlgorithmStage,
        plugin_path: Path | str,
        params: Mapping[str, Any] | None = None,
    ) -> None:
        self.stage: AlgorithmStage = stage
        self.plugin_path: Path = Path(plugin_path).resolve()
        self.params: dict[str, Any] = dict(params or {})
        self.fn, self.sha256_prefix = load_stage_plugin(self.plugin_path, stage)
        self.name: str = f"{self.plugin_path.stem}@{self.sha256_prefix}"
