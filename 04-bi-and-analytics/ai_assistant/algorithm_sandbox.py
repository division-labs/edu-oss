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
    """Validate that `value` is a finite numeric scalar and return it as `float`.

    Args:
        value: Numeric candidate to validate.
        field_name: Field name used in validation error messages.

    Returns:
        Finite floating-point value.
    """
    # Reject booleans explicitly because `bool` subclasses `int` in Python.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    out = float(value)
    # Reject NaN and +/-Infinity before returning.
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
        """Trim surrounding whitespace and reject blank strings.

        Args:
            v: Raw input string field.

        Returns:
            Stripped non-empty string.
        """
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("must be non-empty")
        return cleaned

    @field_validator("anchor")
    @classmethod
    def _validate_anchor(cls, v: str) -> str:
        """Normalize an optional anchor slug and enforce lowercase slug syntax.

        Args:
            v: Raw anchor string.

        Returns:
            Normalized lowercase anchor slug or empty string.
        """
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
        """Validate that `term_coverage` is a finite float in `[0.0, 1.0]`.

        Args:
            v: Raw term coverage score.

        Returns:
            Validated coverage score within `[0.0, 1.0]`.
        """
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
    """Format the first Pydantic validation error into a single actionable line.

    Args:
        stage: Algorithm stage name (`chunk`, `fuse`, `rerank`, or `pack`).
        exc: Raised Pydantic `ValidationError`.

    Returns:
        Single-line formatted error string.
    """
    first = exc.errors()[0] if exc.errors() else {"loc": (), "msg": str(exc)}
    loc = ".".join(str(part) for part in first.get("loc", ())) or "payload"
    msg = str(first.get("msg", "validation failed")).replace("\n", " ")
    return f"Plugin stage '{stage}' failed host validation at '{loc}': {msg}"


def load_stage_plugin(plugin_path: Path | str, stage: AlgorithmStage) -> tuple[Callable[..., Any], str]:
    """Load a plain-Python stage function from disk and return `(callable, sha256_prefix)`.

    Args:
        plugin_path: Filesystem path to the `.py` plugin module.
        stage: Target RAG pipeline stage name.

    Returns:
        Tuple containing the resolved entrypoint callable and 12-char SHA-256 prefix.
    """
    # Validate requested pipeline stage against supported entrypoint map.
    if stage not in STAGE_ENTRYPOINT_NAMES:
        raise PluginValidationError(
            f"Unsupported stage {stage!r}; choose from {', '.join(STAGE_ENTRYPOINT_NAMES)}."
        )
    # Resolve plugin path and verify it points to a Python file.
    path = Path(plugin_path).resolve()
    if not path.is_file():
        raise PluginValidationError(f"Plugin file not found: {path}")
    # Restrict stage plugins to `.py` source files on disk.
    if path.suffix != ".py":
        raise PluginValidationError(f"Plugin must be a .py file (got {path.name!r}).")

    # Hash source bytes to create a unique module name and provenance prefix.
    source_bytes = path.read_bytes()
    digest = hashlib.sha256(source_bytes).hexdigest()[:12]
    mod_name = f"eduoss_algo_plugin_{stage}_{digest}"
    # Load module spec directly from file without mutating sys.path.
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise PluginValidationError(f"Could not import plugin module from {path}")
    module = importlib.util.module_from_spec(spec)
    # Execute module body and wrap import failures in PluginValidationError.
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise PluginValidationError(f"Plugin {path.name} raised during import: {type(exc).__name__}: {exc}") from exc

    # Look up and verify the stage-specific entrypoint function.
    fn_name = STAGE_ENTRYPOINT_NAMES[stage]
    fn = getattr(module, fn_name, None)
    # Require the expected stage function name to be callable on the module.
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
    """Run a `chunk_section` plugin and validate non-empty bounded chunk payloads.

    Args:
        plugin_fn: Loaded `chunk_section` callable.
        text: Raw section prose to split into chunks.
        meta: Page and section metadata passed to the plugin.
        params: Optional runtime parameters dictionary.
        max_chunks: Maximum permitted chunk count per section.
        max_chunk_chars: Maximum permitted character length per chunk.

    Returns:
        List of validated `ChunkSpec` models.
    """
    try:
        raw = plugin_fn(str(text), dict(meta), dict(params or {}))
    except Exception as exc:
        raise PluginValidationError(f"Plugin stage 'chunk' raised {type(exc).__name__}: {exc}") from exc

    # Verify container type and enforce upper bound on returned chunk count.
    if not isinstance(raw, list):
        raise PluginValidationError(f"Plugin stage 'chunk' must return list[dict], got {type(raw).__name__}.")
    if len(raw) > max_chunks:
        raise PluginValidationError(f"Plugin stage 'chunk' returned {len(raw)} chunks, exceeding max_chunks={max_chunks}.")

    # Validate each chunk item against ChunkSpec and character budget.
    validated: list[ChunkSpec] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise PluginValidationError(f"Plugin stage 'chunk' item[{idx}] must be a dict, got {type(item).__name__}.")
        # Validate fields via Pydantic v2 and format schema errors cleanly.
        try:
            spec = ChunkSpec.model_validate(item)
        except ValidationError as exc:
            raise PluginValidationError(_compact_validation_error("chunk", exc)) from exc
        # Enforce per-chunk character cap after stripping whitespace.
        if len(spec.content) > max_chunk_chars:
            raise PluginValidationError(
                f"Plugin stage 'chunk' item[{idx}] content length {len(spec.content)} exceeds max_chunk_chars={max_chunk_chars}."
            )
        # Collect validated chunk specification.
        validated.append(spec)
    return validated


def _validate_scored_candidates_with_provenance(
    stage: Literal["fuse", "rerank"],
    raw: Any,
    *,
    host_candidates: Mapping[str, Mapping[str, Any]],
    max_k: int,
) -> list[ScoredCandidate]:
    """Enforce Pydantic schema, finite scores, `max_k`, and strict host-supplied citation provenance.

    Args:
        stage: Pipeline stage name (`fuse` or `rerank`).
        raw: Untrusted return value produced by the plugin.
        host_candidates: Mapping of host-provided `chunk_id` to source candidate dicts.
        max_k: Maximum permitted number of returned candidates.

    Returns:
        Validated list of `ScoredCandidate` objects preserving host provenance.
    """
    # Ensure plugin returned a bounded list before iterating elements.
    if not isinstance(raw, list):
        raise PluginValidationError(f"Plugin stage '{stage}' must return list[dict], got {type(raw).__name__}.")
    if len(raw) > max_k:
        raise PluginValidationError(f"Plugin stage '{stage}' returned {len(raw)} candidates, exceeding max_k={max_k}.")

    # Track seen IDs to reject duplicates and verify each item against host candidates.
    seen_ids: set[str] = set()
    validated: list[ScoredCandidate] = []
    for idx, item in enumerate(raw):
        # Reject non-dict candidate items before accessing fields.
        if not isinstance(item, dict):
            raise PluginValidationError(f"Plugin stage '{stage}' item[{idx}] must be a dict, got {type(item).__name__}.")
        # Reject unknown or duplicate chunk IDs fabricated by the plugin.
        cid = str(item.get("chunk_id") or "")
        host_src = host_candidates.get(cid)
        if host_src is None:
            # Fail immediately if the plugin returns a chunk_id not provided by the host.
            raise PluginValidationError(
                f"Plugin stage '{stage}' fabricated unknown chunk_id {cid!r} not present in host candidates."
            )
        # Disallow repeated chunk IDs in a single stage output.
        if cid in seen_ids:
            raise PluginValidationError(f"Plugin stage '{stage}' returned duplicate chunk_id {cid!r}.")
        seen_ids.add(cid)

        # Provenance lock: plugins may reorder, rescore, drop, or narrow snippet/content within the
        # host chunk, but must never fabricate or alter page_path, anchor, or citation URL.
        for locked_key in ("page_path", "anchor", "url"):
            if locked_key in item and str(item[locked_key]) != str(host_src[locked_key]):
                # Reject any mutation of immutable citation provenance metadata.
                raise PluginValidationError(
                    f"Plugin stage '{stage}' altered provenance field '{locked_key}' for chunk_id {cid!r}: "
                    f"got {item[locked_key]!r}, expected {host_src[locked_key]!r}."
                )

        # Merge plugin overrides onto host defaults so omitted fields stay intact.
        merged = dict(host_src)
        merged.update(item)
        # Allow excerpt window narrowing within host content, never arbitrary fabricated prose.
        host_content = str(host_src.get("content", ""))
        cand_content = str(merged.get("content", ""))
        # Ensure candidate text remains a literal substring of host chunk content.
        if cand_content and host_content and cand_content not in host_content:
            raise PluginValidationError(
                f"Plugin stage '{stage}' fabricated content not present in host chunk {cid!r}."
            )
        # Validate merged payload via ScoredCandidate Pydantic schema.
        try:
            spec = ScoredCandidate.model_validate(merged)
        except ValidationError as exc:
            raise PluginValidationError(_compact_validation_error(stage, exc)) from exc
        # Append provenance-verified candidate to output list.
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
    """Run a `fuse_candidates` plugin with strict provenance and score validation.

    Args:
        plugin_fn: Loaded `fuse_candidates` callable.
        bm25_hits: Lexical BM25 candidate hits from the host.
        vec_hits: Dense vector candidate hits from the host.
        params: Optional runtime parameters dictionary.
        max_k: Maximum permitted fused candidates.

    Returns:
        Validated list of fused `ScoredCandidate` objects.
    """
    # Build defensive payload copies and index host candidates for provenance checks.
    host_map: dict[str, dict[str, Any]] = {}
    bm25_payload = [dict(h) for h in bm25_hits]
    vec_payload = [dict(h) for h in vec_hits]
    # Populate host candidate lookup map preserving first-seen entries.
    for h in (*bm25_payload, *vec_payload):
        host_map.setdefault(str(h["chunk_id"]), h)
    # Invoke plugin and validate returned scored candidates against host_map.
    try:
        raw = plugin_fn(bm25_payload, vec_payload, dict(params or {}))
    except Exception as exc:
        raise PluginValidationError(f"Plugin stage 'fuse' raised {type(exc).__name__}: {exc}") from exc
    # Enforce provenance lock and score finiteness on fused candidates.
    return _validate_scored_candidates_with_provenance("fuse", raw, host_candidates=host_map, max_k=max_k)


def execute_rerank_plugin(
    plugin_fn: Callable[..., Any],
    *,
    query: str,
    candidates: Sequence[Mapping[str, Any]],
    params: Mapping[str, Any] | None = None,
    max_k: int = 25,
) -> list[ScoredCandidate]:
    """Run a `rerank_hits` plugin with strict provenance and score validation.

    Args:
        plugin_fn: Loaded `rerank_hits` callable.
        query: User query string.
        candidates: Candidate hits supplied by the host fusion stage.
        params: Optional runtime parameters dictionary.
        max_k: Maximum permitted reranked candidates.

    Returns:
        Validated list of reranked `ScoredCandidate` objects.
    """
    # Copy candidate dicts and index by chunk_id for provenance verification.
    cand_payload = [dict(h) for h in candidates]
    host_map = {str(h["chunk_id"]): h for h in cand_payload}
    # Execute rerank plugin and enforce host provenance invariants.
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
    """Run a `pack_context` plugin and enforce character budget and chunk provenance.

    Args:
        plugin_fn: Loaded `pack_context` callable.
        query: User query string.
        hits: Ranked hits passed into context packing.
        params: Optional runtime parameters dictionary.
        max_chars: Maximum permitted character count for packed context.

    Returns:
        Validated `PackedContext` object within budget.
    """
    # Snapshot host hits and collect valid chunk IDs for provenance enforcement.
    hit_payload = [dict(h) for h in hits]
    valid_ids = {str(h["chunk_id"]) for h in hit_payload}
    # Execute pack plugin and wrap any runtime exception.
    try:
        raw = plugin_fn(str(query), hit_payload, dict(params or {}))
    except Exception as exc:
        raise PluginValidationError(f"Plugin stage 'pack' raised {type(exc).__name__}: {exc}") from exc
    # Ensure pack plugin returned a dictionary payload.
    if not isinstance(raw, dict):
        raise PluginValidationError(f"Plugin stage 'pack' must return dict, got {type(raw).__name__}.")

    # Backfill char_count when omitted and validate against PackedContext schema.
    payload = dict(raw)
    if "char_count" not in payload and isinstance(payload.get("context_text"), str):
        payload["char_count"] = len(payload["context_text"])
    # Validate pack output structure with Pydantic v2.
    try:
        spec = PackedContext.model_validate(payload)
    except ValidationError as exc:
        raise PluginValidationError(_compact_validation_error("pack", exc)) from exc

    # Verify all cited chunk_ids came from host hits and context fits budget.
    unknown_ids = [cid for cid in spec.used_chunk_ids if cid not in valid_ids]
    if unknown_ids:
        raise PluginValidationError(
            f"Plugin stage 'pack' referenced unknown chunk_id(s) {unknown_ids!r} absent from host hits."
        )
    # Enforce hard character limit on packed prompt context.
    if len(spec.context_text) > max_chars:
        raise PluginValidationError(
            f"Plugin stage 'pack' context_text length {len(spec.context_text)} exceeds max_chars={max_chars}."
        )
    # Reconcile reported char_count with actual context_text length.
    if spec.char_count != len(spec.context_text):
        spec = spec.model_copy(update={"char_count": len(spec.context_text)})
    # Return validated context payload.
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
        """Load and bind a stage plugin file with its runtime parameter dictionary.

        Args:
            stage: Target pipeline stage (`chunk`, `fuse`, `rerank`, or `pack`).
            plugin_path: Filesystem path to the plugin `.py` file.
            params: Optional runtime parameters dictionary.
        """
        # Resolve path, copy params, and load the validated callable + digest.
        self.stage: AlgorithmStage = stage
        self.plugin_path: Path = Path(plugin_path).resolve()
        self.params: dict[str, Any] = dict(params or {})
        # Import plugin module and compute immutable version tag.
        self.fn, self.sha256_prefix = load_stage_plugin(self.plugin_path, stage)
        self.name: str = f"{self.plugin_path.stem}@{self.sha256_prefix}"
