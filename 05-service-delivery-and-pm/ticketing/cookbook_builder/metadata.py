r"""Pydantic-validated YAML frontmatter and typed SOP spec compiler for Cookbook metadata plumbing."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from cookbook_builder.markdown_utils import extract_markdown_checklist_items

REPO_ROOT = Path(__file__).resolve().parents[3]
from eduoss.core.env import resolve_blueprint_path

DEFAULT_SOP_SPECS_REL = Path("05-service-delivery-and-pm") / "kb-sops" / "sop_specs.yaml"
DEFAULT_SOP_SPECS_PATH = REPO_ROOT / DEFAULT_SOP_SPECS_REL
DEFAULT_FRONTMATTER_REL = Path("05-service-delivery-and-pm") / "kb-sops" / "cookbook_frontmatter.yaml"
DEFAULT_FRONTMATTER_PATH = REPO_ROOT / DEFAULT_FRONTMATTER_REL

FrappePriority = Literal["Low", "Medium", "High", "Urgent"]
ChecklistFormat = Literal["numbered_titled", "plain", "none"]
_STEP_ID_RE = re.compile(r"^[A-Z][A-Z0-9_-]{1,31}$")
_H1_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n)*", re.DOTALL)


class CookbookFrontmatter(BaseModel):
    """Typed native Zensical YAML frontmatter for Cookbook pages (allows extra Zensical keys)."""

    model_config = ConfigDict(extra="allow")

    brief: str = ""
    owner: str = ""
    owner_office: str = ""
    frappe_queue: str = ""
    priority: FrappePriority | None = None
    review_cycle: str = ""
    sop_id: str = ""
    rag_eligible: bool = False
    tags: tuple[str, ...] = ()

    @field_validator("brief", "owner", "owner_office", "frappe_queue", "review_cycle", "sop_id", mode="before")
    @classmethod
    def _strip_text(cls, value: object) -> str:
        """Normalize optional scalar frontmatter strings by trimming surrounding whitespace.

        Args:
            value: Raw YAML frontmatter scalar value or ``None``.

        Returns:
            Stripped string value, or ``""`` when ``None``.
        """
        # Convert absent YAML scalars to empty strings and strip outer whitespace.
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("tags", mode="before")
    @classmethod
    def _norm_tags(cls, value: object) -> tuple[str, ...]:
        """Normalize comma-separated or list-formatted frontmatter tags into a tuple.

        Args:
            value: Raw YAML tag string, sequence, or ``None``.

        Returns:
            Tuple of trimmed non-empty tag strings.
        """
        # Return empty tuple when tags are omitted or null.
        if not value:
            return ()
        # Split comma-delimited tag strings into trimmed non-empty tokens.
        if isinstance(value, str):
            return tuple(t.strip() for t in value.split(",") if t.strip())
        # Coerce list/tuple tag declarations to stripped string tuples.
        if isinstance(value, (list, tuple)):
            return tuple(str(t).strip() for t in value if str(t).strip())
        return ()


class CookbookFrontmatterCatalog(BaseModel):
    """Declarative registry mapping relative Cookbook page paths to validated frontmatter defaults."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    pages: dict[str, CookbookFrontmatter] = Field(default_factory=dict)

    def for_path(self, rel_path: str) -> CookbookFrontmatter | None:
        """Return declared ``CookbookFrontmatter`` for ``rel_path`` (case-insensitive), or ``None``.

        Args:
            rel_path: Relative Cookbook Markdown path (e.g., ``"runbooks/sop-01-ipeds-fall-enrollment.md"``).

        Returns:
            Matching ``CookbookFrontmatter`` model, or ``None`` if absent.
        """
        # Normalize leading slash and case before scanning declared catalog paths.
        norm = rel_path.strip().lstrip("/").lower()
        for key, fm in self.pages.items():
            # Return first case-insensitive path match.
            if key.strip().lstrip("/").lower() == norm:
                return fm
        return None


class SopHeaderField(BaseModel):
    """Key/value metadata line rendered inside a leading SOP header brief blockquote."""

    model_config = ConfigDict(extra="forbid")

    label: str
    value: str


class SopStepSpec(BaseModel):
    """Typed, stable-ID operational step inside a workflow-driving SOP runbook."""

    model_config = ConfigDict(extra="forbid")

    step_id: str
    section: str = "1. Pre-Submission Checklist"
    title: str
    detail: str = ""
    regulatory_track: str = ""
    model_refs: tuple[str, ...] = ()
    checked: bool = False

    @field_validator("step_id")
    @classmethod
    def _validate_step_id(cls, value: str) -> str:
        """Validate canonical uppercase ``step_id`` syntax.

        Args:
            value: Raw step identifier from ``sop_specs.yaml``.

        Returns:
            Stripped validated ``step_id`` string.

        Raises:
            ValueError: If ``value`` does not match ``^[A-Z][A-Z0-9_-]{1,31}$``.
        """
        # Enforce deterministic uppercase identifier syntax for Frappe and Gantt cross-references.
        cleaned = value.strip()
        if not _STEP_ID_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid step_id {value!r}; expected ^[A-Z][A-Z0-9_-]{{1,31}}$.")
        return cleaned


class SopSpec(BaseModel):
    """Typed YAML specification for a workflow-driving SOP runbook compiled one-way to Markdown."""

    model_config = ConfigDict(extra="forbid")

    id: str
    output_path: str
    title: str
    brief: str
    owner: str
    owner_office: str = ""
    cadence: str = ""
    authority: str = ""
    automation: str = ""
    header_fields: tuple[SopHeaderField, ...] = Field(default_factory=tuple)
    frappe_queue: str = "ir-core-analytics"
    priority: FrappePriority = "High"
    review_cycle: str = "annual"
    tags: tuple[str, ...] = ()
    checklist_format: ChecklistFormat = "numbered_titled"
    steps: tuple[SopStepSpec, ...] = Field(default_factory=tuple)
    body_sections_markdown: str = ""


class SopSpecCatalog(BaseModel):
    """Validated collection of workflow-driving Cookbook SOP specifications."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    sops: tuple[SopSpec, ...] = Field(default_factory=tuple)

    def by_output_path(self, rel_path: str) -> SopSpec | None:
        """Return matching ``SopSpec`` for a relative Cookbook path (case-insensitive).

        Args:
            rel_path: Relative Cookbook Markdown path.

        Returns:
            Matching ``SopSpec`` or ``None`` if no spec compiles to ``rel_path``.
        """
        # Normalize path and match against each SOP's compiled `output_path`.
        norm = rel_path.strip().lstrip("/").lower()
        for sop in self.sops:
            # Compare normalized relative paths case-insensitively.
            if sop.output_path.strip().lstrip("/").lower() == norm:
                return sop
        return None

    def by_id(self, sop_id: str) -> SopSpec | None:
        """Return matching ``SopSpec`` for a canonical SOP identifier (e.g. ``SOP-01``).

        Args:
            sop_id: Canonical SOP identifier string.

        Returns:
            Matching ``SopSpec`` or ``None`` if unknown.
        """
        # Match case-insensitively on canonical SOP ID.
        norm = sop_id.strip().upper()
        for sop in self.sops:
            # Return first matching uppercase SOP identifier.
            if sop.id.strip().upper() == norm:
                return sop
        return None


@dataclass(frozen=True)
class ResolvedPageMetadata:
    """Authoritative resolved metadata for a Cookbook page consumed by Frappe and RAG."""

    path: str
    title: str
    brief: str
    owner: str
    owner_office: str
    frappe_queue: str
    priority: FrappePriority
    review_cycle: str
    sop_id: str
    tags: tuple[str, ...]
    source: Literal["frontmatter", "sop_spec", "fallback"]
    rag_eligible: bool = False

    def to_dict(self) -> dict[str, object]:
        """Serialize resolved metadata to a JSON-friendly mapping.

        Returns:
            Dictionary containing all resolved metadata fields and ``tags`` list.
        """
        # Convert frozen dataclass fields into a JSON-serializable dictionary.
        return {
            "path": self.path,
            "title": self.title,
            "brief": self.brief,
            # Include stewardship, office desk, and Frappe ticket routing attributes.
            "owner": self.owner,
            "owner_office": self.owner_office,
            "frappe_queue": self.frappe_queue,
            "priority": self.priority,
            # Include governance review cadence, linked SOP ID, and RAG opt-in flag.
            "review_cycle": self.review_cycle,
            "sop_id": self.sop_id,
            "rag_eligible": self.rag_eligible,
            # Include normalized tag list and metadata resolution provenance.
            "tags": list(self.tags),
            "source": self.source,
        }


@dataclass(frozen=True)
class CookbookPageRecord:
    """Structured page record for downstream runtime consumers (Frappe Cycle Run, FTS5 RAG, audits)."""

    path: str
    metadata: ResolvedPageMetadata
    body_markdown: str
    steps: tuple[dict[str, object], ...]


def split_yaml_frontmatter(markdown_text: str) -> tuple[CookbookFrontmatter | None, str, str]:
    r"""Split optional leading YAML frontmatter from Markdown body and validate with Pydantic.

    Args:
        markdown_text: Raw Cookbook Markdown text with optional leading ``---`` YAML block.

    Returns:
        Tuple ``(parsed_frontmatter, raw_frontmatter_block, body_markdown)``.

    Raises:
        ValueError: When a leading frontmatter block contains invalid YAML or non-mapping data.
    """
    # Return body unchanged when no leading `---` YAML frontmatter block is present.
    match = _FRONTMATTER_RE.match(markdown_text)
    if match is None:
        return None, "", markdown_text
    # Parse YAML payload safely via `yaml.safe_load` and reject malformed syntax.
    raw_yaml = match.group(1)
    try:
        loaded = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise ValueError(f"Malformed YAML frontmatter: {exc}") from exc
    # Treat empty frontmatter blocks as an empty mapping and reject non-dict root nodes.
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ValueError("YAML frontmatter must decode to a mapping.")
    # Validate parsed mapping against `CookbookFrontmatter` and slice out the clean Markdown body.
    parsed = CookbookFrontmatter.model_validate(loaded)
    raw_block = match.group(0)
    body = markdown_text[match.end() :]
    return parsed, raw_block, body


def render_yaml_frontmatter_block(frontmatter: CookbookFrontmatter) -> str:
    r"""Serialize a ``CookbookFrontmatter`` model into a canonical Zensical ``---`` header block.

    Args:
        frontmatter: Validated ``CookbookFrontmatter`` instance.

    Returns:
        Formatted ``---\\n...\\n---\\n\\n`` header block, or ``""`` if all fields are empty.
    """
    # Omit empty/null fields and convert tuples to plain lists for clean YAML serialization.
    payload: dict[str, object] = {}
    for k, v in frontmatter.model_dump(exclude_none=True).items():
        if v == "" or v == () or v == [] or v is False:
            continue
        # Serialize tuples as plain YAML sequences for clean human-readable headers.
        payload[k] = list(v) if isinstance(v, tuple) else v
    # Return empty string when no populated metadata fields exist.
    if not payload:
        return ""
    dumped = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n\n"


def attach_yaml_frontmatter(
    body_markdown: str,
    frontmatter: str | CookbookFrontmatter | None,
) -> str:
    r"""Preserve or attach YAML frontmatter around a clean Markdown body (no double headers).

    Args:
        body_markdown: Markdown body text (with or without an existing frontmatter header).
        frontmatter: Existing raw frontmatter block, ``CookbookFrontmatter`` model, or ``None``.

    Returns:
        Markdown text prefixed cleanly with YAML frontmatter when provided.
    """
    # Skip attachment when no frontmatter was supplied or body already carries a `---` block.
    if not frontmatter:
        return body_markdown
    if _FRONTMATTER_RE.match(body_markdown):
        return body_markdown
    # Render model or normalize raw frontmatter block with a single blank separator line.
    if isinstance(frontmatter, CookbookFrontmatter):
        prefix = render_yaml_frontmatter_block(frontmatter)
    else:
        prefix = frontmatter.rstrip("\r\n") + "\n\n"
    # Strip leading blank lines from body so round-tripped documents stay byte-identical.
    body_clean = body_markdown.lstrip("\r\n")
    return f"{prefix}{body_clean}"


def _discover_layered_yaml_paths(
    core_path: Path,
    rel_path: Path,
    *,
    pack_glob: str,
) -> list[Path]:
    """Return ordered YAML overlay paths: core -> installed blueprint packs -> campus overrides.

    Args:
        core_path: Built-in repository YAML path.
        rel_path: Repo-relative YAML path used under ``$EDUOSS_BLUEPRINT_DIR``.
        pack_glob: Glob pattern relative to ``$EDUOSS_BLUEPRINT_DIR/packs/`` for installed packs.

    Returns:
        Deduplicated list of existing YAML ``Path`` objects in ascending precedence order.
    """
    # Start with the repository core YAML file when present.
    paths: list[Path] = []
    if core_path.is_file():
        paths.append(core_path.resolve())
    # Layer installed template packs and campus overrides when `EDUOSS_BLUEPRINT_DIR` is set.
    bp_raw = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
    if bp_raw:
        bp_root = Path(bp_raw).expanduser().resolve()
        packs_dir = bp_root / "packs"
        # Discover sorted pack YAML files so pack precedence is deterministic.
        if packs_dir.is_dir():
            for p_file in sorted(packs_dir.glob(pack_glob)):
                if p_file.is_file() and p_file.resolve() not in paths:
                    paths.append(p_file.resolve())
        # Append campus-local override files last so institutional rules always win.
        for cand in (
            bp_root / rel_path,
            # Also check dedicated `overrides/` directory with repo-relative or bare filename.
            bp_root / "overrides" / rel_path,
            bp_root / "overrides" / rel_path.name,
        ):
            # Deduplicate resolved paths before appending.
            if cand.is_file() and cand.resolve() not in paths:
                paths.append(cand.resolve())
    return paths


@lru_cache(maxsize=8)
def _load_frontmatter_catalog_cached(path_mtimes: tuple[tuple[str, int], ...]) -> CookbookFrontmatterCatalog:
    """Parse and merge ordered frontmatter YAML files keyed by ``(path, mtime_ns)``.

    Args:
        path_mtimes: Ordered tuple of ``(resolved_path, mtime_ns)`` pairs.

    Returns:
        Merged ``CookbookFrontmatterCatalog`` model.
    """
    # Overlay each YAML catalog in ascending precedence order so later files override earlier keys.
    merged: dict[str, CookbookFrontmatter] = {}
    for resolved_path, _mtime in path_mtimes:
        raw = yaml.safe_load(Path(resolved_path).read_text(encoding="utf-8")) or {}
        # Validate each layer via Pydantic before merging into the combined page map.
        cat = CookbookFrontmatterCatalog.model_validate(raw)
        merged.update(cat.pages)
    return CookbookFrontmatterCatalog(pages=merged)


def load_frontmatter_catalog(catalog_path: Path | None = None) -> CookbookFrontmatterCatalog:
    """Load and merge ``cookbook_frontmatter.yaml`` across core, installed packs, and campus overrides.

    Args:
        catalog_path: Optional explicit YAML file override bypassing layered discovery.

    Returns:
        Validated, merged ``CookbookFrontmatterCatalog``.
    """
    # Load explicit file directly when caller supplies `catalog_path`.
    if catalog_path is not None:
        if not catalog_path.is_file():
            return CookbookFrontmatterCatalog()
        # Cache parsed catalog by `(resolved_path, mtime_ns)` so edits reload automatically.
        resolved = catalog_path.resolve()
        return _load_frontmatter_catalog_cached(((str(resolved), resolved.stat().st_mtime_ns),))
    # Otherwise discover layered core, pack, and override frontmatter catalogs.
    paths = _discover_layered_yaml_paths(
        DEFAULT_FRONTMATTER_PATH,
        DEFAULT_FRONTMATTER_REL,
        pack_glob="*/cookbook_frontmatter.yaml",
    )
    # Return empty catalog cleanly if no YAML files exist on disk.
    if not paths:
        return CookbookFrontmatterCatalog()
    return _load_frontmatter_catalog_cached(tuple((str(p), p.stat().st_mtime_ns) for p in paths))


@lru_cache(maxsize=8)
def _load_sop_specs_cached(path_mtimes: tuple[tuple[str, int], ...]) -> SopSpecCatalog:
    """Parse and merge ordered SOP spec YAML files keyed by ``(path, mtime_ns)``.

    Args:
        path_mtimes: Ordered tuple of ``(resolved_path, mtime_ns)`` pairs.

    Returns:
        Merged ``SopSpecCatalog`` keyed deterministically by uppercase ``sop.id``.
    """
    # Merge SOP definitions by uppercase ID so packs and campus overrides can replace or add SOPs.
    merged_by_id: dict[str, SopSpec] = {}
    for resolved_path, _mtime in path_mtimes:
        raw = yaml.safe_load(Path(resolved_path).read_text(encoding="utf-8")) or {}
        cat = SopSpecCatalog.model_validate(raw)
        # Upsert each validated `SopSpec` in deterministic declaration order.
        for sop in cat.sops:
            merged_by_id[sop.id.strip().upper()] = sop
    return SopSpecCatalog(sops=tuple(merged_by_id.values()))


def load_sop_specs(specs_path: Path | None = None) -> SopSpecCatalog:
    """Load and merge ``sop_specs.yaml`` across core, installed packs, and campus overrides.

    Args:
        specs_path: Optional explicit SOP YAML file override bypassing layered discovery.

    Returns:
        Validated, merged ``SopSpecCatalog``.
    """
    # Load explicit single file directly when caller supplies `specs_path`.
    if specs_path is not None:
        if not specs_path.is_file():
            return SopSpecCatalog()
        # Cache parsed SOP catalog by `(resolved_path, mtime_ns)` for instant reloads.
        resolved = specs_path.resolve()
        return _load_sop_specs_cached(((str(resolved), resolved.stat().st_mtime_ns),))
    # Discover core, installed pack (`packs/*/sops/*.yaml`), and override SOP YAML files.
    paths = _discover_layered_yaml_paths(
        DEFAULT_SOP_SPECS_PATH,
        DEFAULT_SOP_SPECS_REL,
        pack_glob="*/sops/*.yaml",
    )
    # Also honor direct resolve_blueprint_path override if caller passed a custom path
    direct_bp = resolve_blueprint_path(DEFAULT_SOP_SPECS_REL.as_posix(), REPO_ROOT)
    if direct_bp.is_file() and direct_bp.resolve() not in paths:
        paths.append(direct_bp.resolve())
    # Return empty catalog when no SOP specs are present.
    if not paths:
        return SopSpecCatalog()
    return _load_sop_specs_cached(tuple((str(p), p.stat().st_mtime_ns) for p in paths))


def _format_step_text(step: SopStepSpec, idx: int, fmt: ChecklistFormat) -> str:
    """Format one SOP step line according to the spec's ``ChecklistFormat``."""
    if fmt == "plain" or not step.detail:
        return step.title
    return f"**{idx}. {step.title}:** {step.detail}"


def render_sop_markdown(spec: SopSpec) -> str:
    """Compile a typed ``SopSpec`` one-way into native-frontmatter Cookbook Markdown.

    Args:
        spec: Validated ``SopSpec`` definition from ``sop_specs.yaml``.

    Returns:
        Complete Markdown document beginning with validated YAML frontmatter.
    """
    # Build canonical YAML frontmatter model matching the typed SOP specification.
    fm = CookbookFrontmatter(
        brief=spec.brief,
        owner=spec.owner,
        owner_office=spec.owner_office,
        # Bind Frappe queue, priority, governance review cadence, SOP ID, and tags.
        frappe_queue=spec.frappe_queue,
        priority=spec.priority,
        review_cycle=spec.review_cycle,
        # Attach canonical SOP identifier and optional governance tags.
        sop_id=spec.id,
        tags=spec.tags,
    )
    # Build leading blockquote header metadata from explicit `header_fields` or legacy defaults.
    if spec.header_fields:
        header_pairs = [(f.label, f.value) for f in spec.header_fields]
    else:
        # Start with Owner and optional Cadence line when explicit `header_fields` is empty.
        header_pairs = [("Owner", spec.owner)]
        if spec.cadence:
            header_pairs.append(("Cadence", spec.cadence))
        # Append optional Authority or Automation line to match original runbook formatting.
        if spec.authority:
            header_pairs.append(("Authority", spec.authority))
        elif spec.automation:
            header_pairs.append(("Automation", spec.automation))

    # Format leading header brief blockquote with Markdown trailing two-space line breaks.
    quote_lines = [
        f"> **{label}:** {val}" + ("  " if i < len(header_pairs) - 1 else "")
        for i, (label, val) in enumerate(header_pairs)
    ]

    # Assemble YAML frontmatter, H1 title, and leading header brief blockquote.
    parts: list[str] = [
        render_yaml_frontmatter_block(fm).rstrip("\n"),
        "",
        f"# {spec.title}",
        # Separate H1 title from the leading header brief blockquote.
        "",
        "\n".join(quote_lines),
    ]

    # Group and render checklist sections preserving declaration order when `checklist_format != "none"`.
    if spec.checklist_format != "none" and spec.steps:
        sections_in_order: list[str] = []
        steps_by_sec: dict[str, list[SopStepSpec]] = {}
        for step in spec.steps:
            # Track first-seen order of distinct checklist section headings.
            if step.section not in steps_by_sec:
                sections_in_order.append(step.section)
                steps_by_sec[step.section] = []
            steps_by_sec[step.section].append(step)

        # Render each checklist H2 section and its formatted `- [ ]` task items.
        for sec_title in sections_in_order:
            sec_lines = [f"## {sec_title}", ""]
            for idx, step in enumerate(steps_by_sec[sec_title], 1):
                mark = "x" if step.checked else " "
                # Emit Markdown task-list line using the spec's configured checklist format.
                sec_lines.append(f"- [{mark}] {_format_step_text(step, idx, spec.checklist_format)}")
            parts.extend(["", "\n".join(sec_lines)])

    # Append remaining prose/table body sections and terminate with a trailing newline.
    if spec.body_sections_markdown.strip():
        parts.extend(["", spec.body_sections_markdown.strip()])

    return "\n".join(parts) + "\n"


def _fallback_queue_and_priority(rel_path: str) -> tuple[str, FrappePriority]:
    """Provide safe fallback Frappe queue and priority only for ad-hoc pages lacking frontmatter.

    Args:
        rel_path: Relative Cookbook Markdown path.

    Returns:
        Tuple ``(frappe_queue, priority)``.
    """
    # Route legacy ad-hoc pages lacking frontmatter by coarse section hints.
    lower_path = rel_path.lower()
    if "survey" in lower_path:
        queue = "ir-survey-irb"
    # Route statutory IPEDS/SLDS pages without explicit frontmatter to Registrar stewards.
    elif "ipeds" in lower_path or "slds" in lower_path:
        queue = "ir-steward-registrar"
    else:
        # Default unrecognized ad-hoc pages to `ir-core-analytics`.
        queue = "ir-core-analytics"
    priority: FrappePriority = "High" if lower_path.startswith("runbooks/sop-") else "Medium"
    return queue, priority


def resolve_page_metadata(
    rel_path: str,
    markdown_text: str,
    *,
    sop_catalog: SopSpecCatalog | None = None,
) -> ResolvedPageMetadata:
    """Resolve authoritative page metadata from YAML frontmatter, typed SOP specs, or safe defaults.

    Args:
        rel_path: Relative Cookbook Markdown path.
        markdown_text: Raw Markdown file text (with or without YAML frontmatter).
        sop_catalog: Optional preloaded ``SopSpecCatalog``.

    Returns:
        ``ResolvedPageMetadata`` instance prioritizing frontmatter > SOP spec > safe fallback.
    """
    # Split validated YAML frontmatter and look up any linked or path-matched typed `SopSpec`.
    fm, _raw_fm, body = split_yaml_frontmatter(markdown_text)
    catalog = load_sop_specs() if sop_catalog is None else sop_catalog
    sop = (catalog.by_id(fm.sop_id) if (fm and fm.sop_id) else None) or catalog.by_output_path(rel_path)

    # Extract H1 title from clean Markdown body and compute fallback routing defaults.
    h1_match = _H1_RE.search(body)
    title = (h1_match.group(1).strip() if h1_match else "") or (sop.title if sop else rel_path)
    fb_queue, fb_priority = _fallback_queue_and_priority(rel_path)

    # Determine whether authoritative metadata came from frontmatter, SOP spec, or fallback.
    has_fm = fm is not None and any(
        (fm.brief, fm.owner, fm.frappe_queue, fm.priority, fm.review_cycle, fm.sop_id)
    )
    source: Literal["frontmatter", "sop_spec", "fallback"] = (
        "frontmatter" if has_fm else ("sop_spec" if sop is not None else "fallback")
    )

    # Assemble frozen ResolvedPageMetadata prioritizing frontmatter fields over SOP spec defaults.
    return ResolvedPageMetadata(
        path=rel_path,
        title=title,
        # Prefer explicit YAML frontmatter brief and owner over SOP spec values.
        brief=(fm.brief if fm and fm.brief else (sop.brief if sop else "")),
        owner=(fm.owner if fm and fm.owner else (sop.owner if sop else "")),
        # Resolve modular office desk binding, Frappe steward queue, and ticket priority.
        owner_office=(fm.owner_office if fm and fm.owner_office else (sop.owner_office if sop else "")),
        frappe_queue=(fm.frappe_queue if fm and fm.frappe_queue else (sop.frappe_queue if sop else fb_queue)),
        priority=(fm.priority if fm and fm.priority else (sop.priority if sop else fb_priority)),
        # Resolve review cycle, linked SOP ID, and normalized tags.
        review_cycle=(fm.review_cycle if fm and fm.review_cycle else (sop.review_cycle if sop else "")),
        sop_id=(fm.sop_id if fm and fm.sop_id else (sop.id if sop else "")),
        tags=(fm.tags if fm and fm.tags else (sop.tags if sop else ())),
        # Propagate resolution provenance and fail-closed RAG eligibility flag.
        source=source,
        rag_eligible=bool(fm.rag_eligible) if fm is not None else False,
    )


def extract_cycle_checklist_items(
    rel_path: str,
    markdown_text: str,
    *,
    sop_catalog: SopSpecCatalog | None = None,
) -> list[dict[str, object]]:
    """Return structured SOP checklist items with stable ``step_id``s (or Markdown fallback for custom pages).

    Args:
        rel_path: Relative Cookbook Markdown path.
        markdown_text: Raw Markdown file text (with or without YAML frontmatter).
        sop_catalog: Optional preloaded ``SopSpecCatalog``.

    Returns:
        List of structured checklist step dictionaries consumed by Frappe Cycle Run and RAG.
    """
    # Resolve any linked typed `SopSpec` before falling back to Markdown task-list extraction.
    fm, _raw_fm, body = split_yaml_frontmatter(markdown_text)
    catalog = load_sop_specs() if sop_catalog is None else sop_catalog
    sop = (catalog.by_id(fm.sop_id) if (fm and fm.sop_id) else None) or catalog.by_output_path(rel_path)

    # Return typed `SopStepSpec` dictionaries with stable `step_id`, `regulatory_track`, and `model_refs`.
    if sop is not None and sop.steps:
        out: list[dict[str, object]] = []
        sec_counters: dict[str, int] = {}
        for step in sop.steps:
            # Increment per-section numbering so formatted text matches rendered SOP checklists.
            sec_idx = sec_counters.get(step.section, 0) + 1
            sec_counters[step.section] = sec_idx
            # Append structured step dict preserving stable `step_id` and governance refs.
            out.append(
                {
                    "step_id": step.step_id,
                    "section": step.section,
                    # Preserve checked state, concise title, and formatted display text.
                    "checked": step.checked,
                    "title": step.title,
                    "text": _format_step_text(step, sec_idx, sop.checklist_format),
                    # Attach regulatory track and dbt model references for governance/RAG queries.
                    "regulatory_track": step.regulatory_track,
                    "model_refs": list(step.model_refs),
                }
            )
        return out

    # Fall back to fence-aware Markdown task-list parsing only for ad-hoc user pages.
    return extract_markdown_checklist_items(body)


def iter_cookbook_page_records(
    source_dir: Path,
    *,
    sop_catalog: SopSpecCatalog | None = None,
) -> list[CookbookPageRecord]:
    """Return typed ``CookbookPageRecord`` entries for every Markdown page under ``source_dir``.

    Args:
        source_dir: Root directory containing Cookbook Markdown sources (e.g., ``docs/cookbook``).
        sop_catalog: Optional preloaded ``SopSpecCatalog``.

    Returns:
        Sorted list of ``CookbookPageRecord`` objects with validated metadata, clean bodies, and steps.
    """
    # Load SOP catalog once and short-circuit cleanly when `source_dir` does not exist.
    catalog = load_sop_specs() if sop_catalog is None else sop_catalog
    records: list[CookbookPageRecord] = []
    if not source_dir.is_dir():
        return records
    # Walk all Markdown pages in sorted order and assemble structured page records.
    for md_path in sorted(source_dir.rglob("*.md")):
        rel = md_path.relative_to(source_dir).as_posix()
        raw = md_path.read_text(encoding="utf-8")
        # Strip frontmatter, resolve authoritative metadata, and extract typed workflow steps.
        _fm, _raw_fm, body = split_yaml_frontmatter(raw)
        meta = resolve_page_metadata(rel, raw, sop_catalog=catalog)
        steps = tuple(extract_cycle_checklist_items(rel, raw, sop_catalog=catalog))
        # Append frozen page record for RAG indexing or workflow inspection.
        records.append(CookbookPageRecord(path=rel, metadata=meta, body_markdown=body, steps=steps))
    return records
