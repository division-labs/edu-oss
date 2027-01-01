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
        if value is None:
            return ""
        return str(value).strip()

    @field_validator("tags", mode="before")
    @classmethod
    def _norm_tags(cls, value: object) -> tuple[str, ...]:
        if not value:
            return ()
        if isinstance(value, str):
            return tuple(t.strip() for t in value.split(",") if t.strip())
        if isinstance(value, (list, tuple)):
            return tuple(str(t).strip() for t in value if str(t).strip())
        return ()


class CookbookFrontmatterCatalog(BaseModel):
    """Declarative registry mapping relative Cookbook page paths to validated frontmatter defaults."""

    model_config = ConfigDict(extra="forbid")

    version: int = 1
    pages: dict[str, CookbookFrontmatter] = Field(default_factory=dict)

    def for_path(self, rel_path: str) -> CookbookFrontmatter | None:
        """Return declared ``CookbookFrontmatter`` for ``rel_path`` (case-insensitive), or ``None``."""
        norm = rel_path.strip().lstrip("/").lower()
        for key, fm in self.pages.items():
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
        """Return matching ``SopSpec`` for a relative Cookbook path (case-insensitive)."""
        norm = rel_path.strip().lstrip("/").lower()
        for sop in self.sops:
            if sop.output_path.strip().lstrip("/").lower() == norm:
                return sop
        return None

    def by_id(self, sop_id: str) -> SopSpec | None:
        """Return matching ``SopSpec`` for a canonical SOP identifier (e.g. ``SOP-01``)."""
        norm = sop_id.strip().upper()
        for sop in self.sops:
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
        """Serialize resolved metadata to a JSON-friendly mapping."""
        return {
            "path": self.path,
            "title": self.title,
            "brief": self.brief,
            "owner": self.owner,
            "owner_office": self.owner_office,
            "frappe_queue": self.frappe_queue,
            "priority": self.priority,
            "review_cycle": self.review_cycle,
            "sop_id": self.sop_id,
            "rag_eligible": self.rag_eligible,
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

    Returns ``(parsed_frontmatter, raw_frontmatter_block, body_markdown)``.
    Raises ``ValueError`` when a leading frontmatter block contains invalid YAML or schema errors.
    """
    match = _FRONTMATTER_RE.match(markdown_text)
    if match is None:
        return None, "", markdown_text
    raw_yaml = match.group(1)
    try:
        loaded = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise ValueError(f"Malformed YAML frontmatter: {exc}") from exc
    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise ValueError("YAML frontmatter must decode to a mapping.")
    parsed = CookbookFrontmatter.model_validate(loaded)
    raw_block = match.group(0)
    body = markdown_text[match.end() :]
    return parsed, raw_block, body


def render_yaml_frontmatter_block(frontmatter: CookbookFrontmatter) -> str:
    r"""Serialize a ``CookbookFrontmatter`` model into a canonical Zensical ``---`` header block."""
    payload: dict[str, object] = {}
    for k, v in frontmatter.model_dump(exclude_none=True).items():
        if v == "" or v == () or v == [] or v is False:
            continue
        payload[k] = list(v) if isinstance(v, tuple) else v
    if not payload:
        return ""
    dumped = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n\n"


def attach_yaml_frontmatter(
    body_markdown: str,
    frontmatter: str | CookbookFrontmatter | None,
) -> str:
    r"""Preserve or attach YAML frontmatter around a clean Markdown body (no double headers)."""
    if not frontmatter:
        return body_markdown
    if _FRONTMATTER_RE.match(body_markdown):
        return body_markdown
    if isinstance(frontmatter, CookbookFrontmatter):
        prefix = render_yaml_frontmatter_block(frontmatter)
    else:
        prefix = frontmatter.rstrip("\r\n") + "\n\n"
    body_clean = body_markdown.lstrip("\r\n")
    return f"{prefix}{body_clean}"


def _discover_layered_yaml_paths(
    core_path: Path,
    rel_path: Path,
    *,
    pack_glob: str,
) -> list[Path]:
    """Return ordered YAML overlay paths: core -> installed blueprint packs -> campus overrides."""
    paths: list[Path] = []
    if core_path.is_file():
        paths.append(core_path.resolve())
    bp_raw = os.getenv("EDUOSS_BLUEPRINT_DIR", "").strip()
    if bp_raw:
        bp_root = Path(bp_raw).expanduser().resolve()
        packs_dir = bp_root / "packs"
        if packs_dir.is_dir():
            for p_file in sorted(packs_dir.glob(pack_glob)):
                if p_file.is_file() and p_file.resolve() not in paths:
                    paths.append(p_file.resolve())
        for cand in (
            bp_root / rel_path,
            bp_root / "overrides" / rel_path,
            bp_root / "overrides" / rel_path.name,
        ):
            if cand.is_file() and cand.resolve() not in paths:
                paths.append(cand.resolve())
    return paths


@lru_cache(maxsize=8)
def _load_frontmatter_catalog_cached(path_mtimes: tuple[tuple[str, int], ...]) -> CookbookFrontmatterCatalog:
    merged: dict[str, CookbookFrontmatter] = {}
    for resolved_path, _mtime in path_mtimes:
        raw = yaml.safe_load(Path(resolved_path).read_text(encoding="utf-8")) or {}
        cat = CookbookFrontmatterCatalog.model_validate(raw)
        merged.update(cat.pages)
    return CookbookFrontmatterCatalog(pages=merged)


def load_frontmatter_catalog(catalog_path: Path | None = None) -> CookbookFrontmatterCatalog:
    """Load and merge ``cookbook_frontmatter.yaml`` across core, installed packs, and campus overrides."""
    if catalog_path is not None:
        if not catalog_path.is_file():
            return CookbookFrontmatterCatalog()
        resolved = catalog_path.resolve()
        return _load_frontmatter_catalog_cached(((str(resolved), resolved.stat().st_mtime_ns),))
    paths = _discover_layered_yaml_paths(
        DEFAULT_FRONTMATTER_PATH,
        DEFAULT_FRONTMATTER_REL,
        pack_glob="*/cookbook_frontmatter.yaml",
    )
    if not paths:
        return CookbookFrontmatterCatalog()
    return _load_frontmatter_catalog_cached(tuple((str(p), p.stat().st_mtime_ns) for p in paths))


@lru_cache(maxsize=8)
def _load_sop_specs_cached(path_mtimes: tuple[tuple[str, int], ...]) -> SopSpecCatalog:
    merged_by_id: dict[str, SopSpec] = {}
    for resolved_path, _mtime in path_mtimes:
        raw = yaml.safe_load(Path(resolved_path).read_text(encoding="utf-8")) or {}
        cat = SopSpecCatalog.model_validate(raw)
        for sop in cat.sops:
            merged_by_id[sop.id.strip().upper()] = sop
    return SopSpecCatalog(sops=tuple(merged_by_id.values()))


def load_sop_specs(specs_path: Path | None = None) -> SopSpecCatalog:
    """Load and merge ``sop_specs.yaml`` across core, installed packs, and campus overrides."""
    if specs_path is not None:
        if not specs_path.is_file():
            return SopSpecCatalog()
        resolved = specs_path.resolve()
        return _load_sop_specs_cached(((str(resolved), resolved.stat().st_mtime_ns),))
    paths = _discover_layered_yaml_paths(
        DEFAULT_SOP_SPECS_PATH,
        DEFAULT_SOP_SPECS_REL,
        pack_glob="*/sops/*.yaml",
    )
    # Also honor direct resolve_blueprint_path override if caller passed a custom path
    direct_bp = resolve_blueprint_path(DEFAULT_SOP_SPECS_REL.as_posix(), REPO_ROOT)
    if direct_bp.is_file() and direct_bp.resolve() not in paths:
        paths.append(direct_bp.resolve())
    if not paths:
        return SopSpecCatalog()
    return _load_sop_specs_cached(tuple((str(p), p.stat().st_mtime_ns) for p in paths))


def _format_step_text(step: SopStepSpec, idx: int, fmt: ChecklistFormat) -> str:
    if fmt == "plain" or not step.detail:
        return step.title
    return f"**{idx}. {step.title}:** {step.detail}"


def render_sop_markdown(spec: SopSpec) -> str:
    r"""Compile a typed ``SopSpec`` one-way into native-frontmatter Cookbook Markdown."""
    fm = CookbookFrontmatter(
        brief=spec.brief,
        owner=spec.owner,
        owner_office=spec.owner_office,
        frappe_queue=spec.frappe_queue,
        priority=spec.priority,
        review_cycle=spec.review_cycle,
        sop_id=spec.id,
        tags=spec.tags,
    )
    if spec.header_fields:
        header_pairs = [(f.label, f.value) for f in spec.header_fields]
    else:
        header_pairs = [("Owner", spec.owner)]
        if spec.cadence:
            header_pairs.append(("Cadence", spec.cadence))
        if spec.authority:
            header_pairs.append(("Authority", spec.authority))
        elif spec.automation:
            header_pairs.append(("Automation", spec.automation))

    quote_lines = [
        f"> **{label}:** {val}" + ("  " if i < len(header_pairs) - 1 else "")
        for i, (label, val) in enumerate(header_pairs)
    ]

    parts: list[str] = [
        render_yaml_frontmatter_block(fm).rstrip("\n"),
        "",
        f"# {spec.title}",
        "",
        "\n".join(quote_lines),
    ]

    if spec.checklist_format != "none" and spec.steps:
        sections_in_order: list[str] = []
        steps_by_sec: dict[str, list[SopStepSpec]] = {}
        for step in spec.steps:
            if step.section not in steps_by_sec:
                sections_in_order.append(step.section)
                steps_by_sec[step.section] = []
            steps_by_sec[step.section].append(step)

        for sec_title in sections_in_order:
            sec_lines = [f"## {sec_title}", ""]
            for idx, step in enumerate(steps_by_sec[sec_title], 1):
                mark = "x" if step.checked else " "
                sec_lines.append(f"- [{mark}] {_format_step_text(step, idx, spec.checklist_format)}")
            parts.extend(["", "\n".join(sec_lines)])

    if spec.body_sections_markdown.strip():
        parts.extend(["", spec.body_sections_markdown.strip()])

    return "\n".join(parts) + "\n"


def _fallback_queue_and_priority(rel_path: str) -> tuple[str, FrappePriority]:
    lower_path = rel_path.lower()
    if "survey" in lower_path:
        queue = "ir-survey-irb"
    elif "ipeds" in lower_path or "slds" in lower_path:
        queue = "ir-steward-registrar"
    else:
        queue = "ir-core-analytics"
    priority: FrappePriority = "High" if lower_path.startswith("runbooks/sop-") else "Medium"
    return queue, priority


def resolve_page_metadata(
    rel_path: str,
    markdown_text: str,
    *,
    sop_catalog: SopSpecCatalog | None = None,
) -> ResolvedPageMetadata:
    """Resolve authoritative page metadata from YAML frontmatter, typed SOP specs, or safe defaults."""
    fm, _raw_fm, body = split_yaml_frontmatter(markdown_text)
    catalog = load_sop_specs() if sop_catalog is None else sop_catalog
    sop = (catalog.by_id(fm.sop_id) if (fm and fm.sop_id) else None) or catalog.by_output_path(rel_path)

    h1_match = _H1_RE.search(body)
    title = (h1_match.group(1).strip() if h1_match else "") or (sop.title if sop else rel_path)
    fb_queue, fb_priority = _fallback_queue_and_priority(rel_path)

    has_fm = fm is not None and any(
        (fm.brief, fm.owner, fm.frappe_queue, fm.priority, fm.review_cycle, fm.sop_id)
    )
    source: Literal["frontmatter", "sop_spec", "fallback"] = (
        "frontmatter" if has_fm else ("sop_spec" if sop is not None else "fallback")
    )

    return ResolvedPageMetadata(
        path=rel_path,
        title=title,
        brief=(fm.brief if fm and fm.brief else (sop.brief if sop else "")),
        owner=(fm.owner if fm and fm.owner else (sop.owner if sop else "")),
        owner_office=(fm.owner_office if fm and fm.owner_office else (sop.owner_office if sop else "")),
        frappe_queue=(fm.frappe_queue if fm and fm.frappe_queue else (sop.frappe_queue if sop else fb_queue)),
        priority=(fm.priority if fm and fm.priority else (sop.priority if sop else fb_priority)),
        review_cycle=(fm.review_cycle if fm and fm.review_cycle else (sop.review_cycle if sop else "")),
        sop_id=(fm.sop_id if fm and fm.sop_id else (sop.id if sop else "")),
        tags=(fm.tags if fm and fm.tags else (sop.tags if sop else ())),
        source=source,
        rag_eligible=bool(fm.rag_eligible) if fm is not None else False,
    )


def extract_cycle_checklist_items(
    rel_path: str,
    markdown_text: str,
    *,
    sop_catalog: SopSpecCatalog | None = None,
) -> list[dict[str, object]]:
    """Return structured SOP checklist items with stable ``step_id``s (or Markdown fallback for custom pages)."""
    fm, _raw_fm, body = split_yaml_frontmatter(markdown_text)
    catalog = load_sop_specs() if sop_catalog is None else sop_catalog
    sop = (catalog.by_id(fm.sop_id) if (fm and fm.sop_id) else None) or catalog.by_output_path(rel_path)

    if sop is not None and sop.steps:
        out: list[dict[str, object]] = []
        sec_counters: dict[str, int] = {}
        for step in sop.steps:
            sec_idx = sec_counters.get(step.section, 0) + 1
            sec_counters[step.section] = sec_idx
            out.append(
                {
                    "step_id": step.step_id,
                    "section": step.section,
                    "checked": step.checked,
                    "title": step.title,
                    "text": _format_step_text(step, sec_idx, sop.checklist_format),
                    "regulatory_track": step.regulatory_track,
                    "model_refs": list(step.model_refs),
                }
            )
        return out

    return extract_markdown_checklist_items(body)


def iter_cookbook_page_records(
    source_dir: Path,
    *,
    sop_catalog: SopSpecCatalog | None = None,
) -> list[CookbookPageRecord]:
    """Return typed ``CookbookPageRecord`` entries for every Markdown page under ``source_dir``."""
    catalog = load_sop_specs() if sop_catalog is None else sop_catalog
    records: list[CookbookPageRecord] = []
    if not source_dir.is_dir():
        return records
    for md_path in sorted(source_dir.rglob("*.md")):
        rel = md_path.relative_to(source_dir).as_posix()
        raw = md_path.read_text(encoding="utf-8")
        _fm, _raw_fm, body = split_yaml_frontmatter(raw)
        meta = resolve_page_metadata(rel, raw, sop_catalog=catalog)
        steps = tuple(extract_cycle_checklist_items(rel, raw, sop_catalog=catalog))
        records.append(CookbookPageRecord(path=rel, metadata=meta, body_markdown=body, steps=steps))
    return records
