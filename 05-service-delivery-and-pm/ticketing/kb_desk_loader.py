"""Load and render version-controlled Frappe Helpdesk KB articles and Saved Replies."""

from __future__ import annotations

import html as _html
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from markdown_it import MarkdownIt
from pydantic import BaseModel, ConfigDict, Field, field_validator
import yaml

KB_TEMPLATES_DIR = Path(__file__).resolve().parent / "kb_templates"

# Legacy Cookbook-duplicated KB article titles retired during template consolidation.
RETIRED_KB_ARTICLE_TITLES: tuple[str, ...] = (
    "Introduction",
    "FAQ: Why Certified Census Differs from Live Banner",
    "Policy: Data Request Prioritization & 4-Tier SLAs",
    "Guide: Campus Data Literacy & 3-Tier BI Certification",
    "Guide: Using EduAI & Submitting Requests for Verification",
)

# Legacy monolithic Saved Reply titles replaced by structured kb_templates/ entries.
RETIRED_SAVED_REPLY_TITLES: tuple[str, ...] = (
    "Census vs Live Banner Delta",
    "FERPA Small-Cell (n under 10) Suppression",
    "Campus Survey IRB and Cooldown Gate",
    "Dual-Control Census Snapshot Restatement",
    "Title IV and GLBA Restricted Data Boundary",
    "Unmapped Program or CIP Crosswalk Triage",
)

_MD_RENDERER = MarkdownIt("commonmark").enable("table").enable("strikethrough")
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n(.*)\Z", re.DOTALL)
_TOKEN_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
_INLINE_BACKTICK_RE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
_TABLE_CELL_RE = re.compile(r"<(th|td)([^>]*)>(.*?)</\1>", re.DOTALL)
_EXTERNAL_ANCHOR_RE = re.compile(r'<a href="(https?://[^"]+)">')


class KbCategorySpec(BaseModel):
    """Schema for one Frappe Helpdesk KB category declared in `categories.yaml`."""

    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=2, max_length=64)
    category_name: str = Field(min_length=3, max_length=140)
    directory: str = Field(min_length=2, max_length=80)
    default_visibility: Literal["Public", "Customers", "Private"] = "Customers"
    is_response_template_category: bool = False
    order: int = Field(ge=1, le=50)
    description: str = Field(min_length=10, max_length=400)


class SavedReplySpec(BaseModel):
    """Schema for a 1-click Frappe `HD Saved Reply` derived from a KB template."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=140)
    markdown_body: str = Field(min_length=20)
    source_article: str = Field(min_length=3, max_length=180)
    category_name: str = Field(min_length=3, max_length=140)
    scope: Literal["Global", "Team", "Personal"] = "Global"
    teams: list[str] = Field(default_factory=list)

    @field_validator("title", "markdown_body")
    @classmethod
    def _strip_nonempty(cls, value: str) -> str:
        """Trim surrounding whitespace and reject blank Saved Reply fields.

        Args:
            value: Raw Saved Reply title or Markdown body string.

        Returns:
            Stripped non-empty string value.
        """
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Saved Reply fields cannot be blank.")
        return cleaned

    @field_validator("teams")
    @classmethod
    def _clean_teams(cls, values: list[str]) -> list[str]:
        return [t.strip() for t in values if t.strip()]


class KbArticleSpec(BaseModel):
    """Schema for one version-controlled Frappe Helpdesk KB article."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3, max_length=180)
    category_slug: str = Field(min_length=2, max_length=64)
    category_name: str = Field(min_length=3, max_length=140)
    visibility: Literal["Public", "Customers", "Private"] = "Customers"
    order: int = Field(ge=1, le=99)
    source_file: str = Field(min_length=3, max_length=200)
    markdown_body: str = Field(min_length=40)
    saved_replies: list[SavedReplySpec] = Field(default_factory=list)


class KbSynonymSpec(BaseModel):
    """Schema for a Frappe Helpdesk `HD Synonyms` RediSearch deflection group."""

    model_config = ConfigDict(extra="forbid")

    word: str = Field(min_length=2, max_length=64)
    synonyms: list[str] = Field(min_length=1, max_length=20)

    @field_validator("word")
    @classmethod
    def _clean_word(cls, value: str) -> str:
        """Normalize a synonym headword to trimmed lowercase text.

        Args:
            value: Raw headword configured in the synonym manifest.

        Returns:
            Lowercase non-empty headword string.
        """
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("Synonym headword cannot be blank.")
        return cleaned

    @field_validator("synonyms")
    @classmethod
    def _clean_synonyms(cls, values: list[str]) -> list[str]:
        """Normalize synonym terms and ensure each group has at least one entry.

        Args:
            values: Raw synonym term strings associated with a headword.

        Returns:
            List of trimmed, lowercase, non-empty synonym strings.
        """
        cleaned = [v.strip().lower() for v in values if v.strip()]
        if not cleaned:
            raise ValueError("Each synonym group requires at least one non-empty synonym.")
        return cleaned


class KbDeskBundle(BaseModel):
    """Validated bundle of all Helpdesk KB categories, articles, Saved Replies, and synonyms."""

    model_config = ConfigDict(extra="forbid")

    categories: list[KbCategorySpec]
    articles: list[KbArticleSpec]
    saved_replies: list[SavedReplySpec]
    synonyms: list[KbSynonymSpec] = Field(default_factory=list)


def substitute_placeholders(text: str, placeholders: Mapping[str, str] | None = None) -> str:
    """Replace `{{TOKEN}}` placeholders with live platform URLs or campus settings.

    Args:
        text: Markdown or HTML template text containing `{{TOKEN}}` markers.
        placeholders: Optional mapping of uppercase token names to replacement values.

    Returns:
        Template text with recognized tokens substituted and unknown tokens preserved.
    """
    if not placeholders:
        return text

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return str(placeholders.get(key, match.group(0)))

    return _TOKEN_RE.sub(_replace, text)


def _wrap_table_cells_for_tiptap(html_text: str) -> str:
    """Wrap bare `<th>`/`<td>` text in `<p>` so Frappe TipTap preserves table cell layout.

    Args:
        html_text: Rendered HTML fragment produced from Markdown.

    Returns:
        HTML fragment with table cell content wrapped in paragraph tags when needed.
    """

    def _wrap(match: re.Match[str]) -> str:
        """Wrap an individual table cell's inner HTML unless it starts with a block tag.

        Args:
            match: Regex match capturing tag name, attributes, and inner cell HTML.

        Returns:
            Reconstructed `<th>` or `<td>` HTML element.
        """
        tag, attrs, inner = match.group(1), match.group(2), match.group(3).strip()
        if inner.startswith("<p") or inner.startswith("<ul") or inner.startswith("<ol"):
            return f"<{tag}{attrs}>{inner}</{tag}>"
        return f"<{tag}{attrs}><p>{inner}</p></{tag}>"

    return _TABLE_CELL_RE.sub(_wrap, html_text)


def _convert_residual_inline_backticks(html_text: str) -> str:
    """Convert any stray inline backtick pairs outside existing `<code>` tags into `<code>`.

    Args:
        html_text: Rendered HTML fragment that may contain unconverted backticks.

    Returns:
        HTML fragment with stray inline code spans converted and orphan backticks stripped.
    """
    # Split on existing code and pre blocks so already-escaped snippets stay untouched.
    parts = re.split(r"(<code\b[^>]*>.*?</code>|<pre\b[^>]*>.*?</pre>)", html_text, flags=re.DOTALL)
    out: list[str] = []
    for idx, segment in enumerate(parts):
        # Odd-indexed segments are captured code/pre blocks, even segments are prose HTML.
        if idx % 2 == 1:
            out.append(segment)
        else:
            # Wrap matched backtick pairs in HTML-escaped code tags and drop lone backticks.
            converted = _INLINE_BACKTICK_RE.sub(
                lambda m: f"<code>{_html.escape(m.group(1), quote=False)}</code>",
                segment,
            )
            # Strip any unpaired trailing backticks so raw Markdown never leaks into TipTap.
            out.append(converted.replace("`", ""))
    return "".join(out)


def render_tiptap_html(markdown_text: str, *, placeholders: Mapping[str, str] | None = None) -> str:
    """Render Markdown into clean Frappe Helpdesk TipTap HTML with zero raw backtick leakage.

    Args:
        markdown_text: Source Markdown document for a KB article or Saved Reply.
        placeholders: Optional mapping of campus tokens such as portal URLs.

    Returns:
        Sanitized TipTap-compatible HTML string ready for Frappe Helpdesk storage.
    """
    # Expand campus placeholders first so links and labels render through Markdown.
    expanded = substitute_placeholders(markdown_text, placeholders).strip()
    rendered = _MD_RENDERER.render(expanded)
    # Apply TipTap table wrapping, inline code cleanup, and safe external link targets.
    rendered = _wrap_table_cells_for_tiptap(rendered)
    rendered = _convert_residual_inline_backticks(rendered)
    rendered = _EXTERNAL_ANCHOR_RE.sub(r'<a href="\1" target="_blank" rel="noopener noreferrer">', rendered)
    return rendered.strip()


def render_saved_reply_html(markdown_text: str, *, placeholders: Mapping[str, str] | None = None) -> str:
    """Render a Saved Reply template into clean TipTap HTML ready for 1-click insertion."""
    return render_tiptap_html(markdown_text, placeholders=placeholders)


def ensure_tiptap_html(content: str) -> str:
    """Convert plain text or Markdown into clean TipTap HTML while leaving existing HTML intact.

    Args:
        content: Raw plain text, Markdown, or already-rendered HTML string.

    Returns:
        Normalized TipTap-safe HTML string.
    """
    # Return early when input is blank or already formatted as HTML markup.
    stripped = str(content or "").strip()
    if not stripped:
        # Continue building structured Frappe ticket payload and metadata fields.
        return ""
    if stripped.startswith("<") and ">" in stripped:
        return stripped
    # Render plain text or Markdown through our single TipTap HTML pipeline.
    return render_tiptap_html(stripped)


def build_ticket_brief_markdown(
    *,
    summary: str,
    deliverable: str = "",
    details: Sequence[tuple[str, str]] = (),
    next_steps: Sequence[str] = (),
    links: Sequence[tuple[str, str]] = (),
    code_label: str = "",
    code_excerpt: str = "",
    closing: str = "",
) -> str:
    """Compose a calm, practical, deliverable-focused Markdown brief for automated tickets and emails.

    Args:
        summary: Concise factual statement of what happened.
        deliverable: Explicit outcome or action needed to close the item.
        details: Ordered key/value metadata pairs.
        next_steps: Ordered actionable steps when applicable.
        links: Ordered `(label, url)` reference links.
        code_label: Optional heading for an attached code or error block.
        code_excerpt: Optional SQL or diagnostic error excerpt.
        closing: Optional closing reference line.

    Returns:
        Structured Markdown document ready for TipTap HTML conversion.
    """
    # Lead with the factual summary and optional deliverable line.
    blocks: list[str] = []
    if summary.strip():
        # Continue building structured Frappe ticket payload and metadata fields.
        blocks.append(summary.strip())
    if deliverable.strip():
        blocks.append(f"Deliverable: {deliverable.strip()}")

    # Append bulleted metadata pairs when provided.
    detail_lines = [f"- {label.strip()}: {val.strip()}" for label, val in details if label.strip() and val.strip()]
    if detail_lines:
        blocks.append("\n".join(detail_lines))

    # Append numbered next steps when provided.
    step_lines = [f"{idx}. {step.strip()}" for idx, step in enumerate(next_steps, 1) if step.strip()]
    if step_lines:
        blocks.append("Next steps:\n\n" + "\n".join(step_lines))

    # Fence diagnostic or SQL excerpts safely so triple backticks never escape the block.
    if code_excerpt.strip():
        heading = f"{code_label.strip()}:\n\n" if code_label.strip() else ""
        excerpt = code_excerpt.strip().replace("```", "'''")
        blocks.append(f"{heading}```\n{excerpt}\n```")

    # Append clickable Markdown reference links and optional closing tag.
    link_lines = [f"- [{label.strip()}]({url.strip()})" for label, url in links if label.strip() and url.strip()]
    if link_lines:
        blocks.append("Links:\n\n" + "\n".join(link_lines))
# Continue building structured Frappe ticket payload and metadata fields.

    if closing.strip():
        blocks.append(closing.strip())

    # Join non-empty sections with double newlines for clean paragraph spacing.
    return "\n\n".join(blocks).strip()


def render_ticket_brief_html(
    *,
    summary: str,
    deliverable: str = "",
    details: Sequence[tuple[str, str]] = (),
    next_steps: Sequence[str] = (),
    links: Sequence[tuple[str, str]] = (),
    code_label: str = "",
    code_excerpt: str = "",
    closing: str = "",
) -> str:
    """Render a structured automated process brief into native Frappe TipTap HTML.

    Args:
        summary: Concise factual statement of what happened.
        deliverable: Explicit outcome or action needed.
        details: Ordered key/value metadata pairs.
        next_steps: Ordered actionable steps.
        links: Ordered `(label, url)` reference links.
        code_label: Optional heading for an attached code or error block.
        code_excerpt: Optional SQL or diagnostic error excerpt.
        closing: Optional closing reference line.

    Returns:
        TipTap-compatible HTML string.
    """
    # Build canonical Markdown brief first so HTML and plain text stay structurally aligned.
    md = build_ticket_brief_markdown(
        summary=summary,
        # Continue building structured Frappe ticket payload and metadata fields.
        deliverable=deliverable,
        details=details,
        next_steps=next_steps,
        # Forward reference links, diagnostic excerpt, and closing line cleanly.
        links=links,
        code_label=code_label,
        code_excerpt=code_excerpt,
        closing=closing,
    )
    # Convert Markdown into TipTap-safe HTML via our single shared renderer.
    return render_tiptap_html(md)


def render_ticket_brief_text(
    *,
    summary: str,
    deliverable: str = "",
    details: Sequence[tuple[str, str]] = (),
    next_steps: Sequence[str] = (),
    links: Sequence[tuple[str, str]] = (),
    code_label: str = "",
    code_excerpt: str = "",
    closing: str = "",
) -> str:
    """Render the plain-text companion of a structured automated process brief.

    Args:
        summary: Concise factual statement of what happened.
        deliverable: Explicit outcome or action needed.
        details: Ordered key/value metadata pairs.
        next_steps: Ordered actionable steps.
        links: Ordered `(label, url)` reference links.
        code_label: Optional heading for an attached code or error block.
        code_excerpt: Optional SQL or diagnostic error excerpt.
        closing: Optional closing reference line.

    Returns:
        Plain-text email/notification string paired with the HTML brief.
    """
    # Lead with the factual summary and explicit deliverable line.
    blocks: list[str] = []
    if summary.strip():
        # Continue building structured Frappe ticket payload and metadata fields.
        blocks.append(summary.strip())
    if deliverable.strip():
        blocks.append(f"Deliverable: {deliverable.strip()}")

    # Append plain-text metadata bullet lines when supplied.
    detail_lines = [f"- {label.strip()}: {val.strip()}" for label, val in details if label.strip() and val.strip()]
    if detail_lines:
        blocks.append("\n".join(detail_lines))

    # Append numbered next steps when supplied.
    step_lines = [f"{idx}. {step.strip()}" for idx, step in enumerate(next_steps, 1) if step.strip()]
    if step_lines:
        blocks.append("Next steps:\n" + "\n".join(step_lines))

    # Append unformatted diagnostic/SQL excerpt block for plain-text email clients.
    if code_excerpt.strip():
        heading = f"{code_label.strip()}:\n" if code_label.strip() else ""
        blocks.append(f"{heading}{code_excerpt.strip()}")

    # Append labeled URLs and optional closing reference line.
    link_lines = [f"- {label.strip()}: {url.strip()}" for label, url in links if label.strip() and url.strip()]
    if link_lines:
        blocks.append("Links:\n" + "\n".join(link_lines))
# Continue building structured Frappe ticket payload and metadata fields.

    if closing.strip():
        blocks.append(closing.strip())

    # Join non-empty plain-text sections cleanly.
    return "\n\n".join(blocks).strip()


def _parse_markdown_with_frontmatter(path: Path) -> tuple[dict[str, object], str]:
    """Parse a KB Markdown file with required leading YAML frontmatter.

    Args:
        path: Filesystem path to a `.md` KB template file.

    Returns:
        Tuple of the parsed frontmatter metadata dictionary and stripped Markdown body.
    """
    # Read template source and require standard `---` YAML frontmatter delimiters.
    raw = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(raw)
    if not match:
        raise ValueError(f"KB template {path} is missing YAML frontmatter delimited by '---'.")
    # Parse YAML metadata and verify it forms a key-value mapping.
    meta = yaml.safe_load(match.group(1))
    if not isinstance(meta, dict):
        raise ValueError(f"KB template {path} frontmatter must parse as a YAML mapping.")
    # Ensure the article body beneath frontmatter contains substantive content.
    body = match.group(2).strip()
    if not body:
        raise ValueError(f"KB template {path} has an empty Markdown body.")
    return {str(k): v for k, v in meta.items()}, body


def _extract_reply_block(body: str) -> str:
    """Extract the `## Template` section when present, falling back to the full body.

    Args:
        body: Full Markdown body of a KB article containing an optional reply block.

    Returns:
        Extracted Saved Reply Markdown text with optional blockquote framing removed.
    """
    # Locate the dedicated `## Template` section used by response-template articles.
    marker = re.search(r"^##\s+Template\s*$", body, flags=re.MULTILINE)
    if not marker:
        return body.strip()
    # Slice content from `## Template` up to the next level-2 heading, if any.
    after = body[marker.end() :].lstrip("\n")
    next_heading = re.search(r"^##\s+", after, flags=re.MULTILINE)
    section = after[: next_heading.start()] if next_heading else after
    # Unwrap leading blockquote markers (`> `) if the template is framed as a blockquote.
    lines = section.strip().splitlines()
    if lines and all((not ln.strip()) or ln.lstrip().startswith(">") for ln in lines):
        # Strip one optional blockquote prefix per line for clean 1-click reply insertion.
        unwrapped = [re.sub(r"^\s*>\s?", "", ln) for ln in lines]
        return "\n".join(unwrapped).strip()
    return section.strip()


def load_kb_desk_bundle(
    templates_dir: Path | None = None,
    *,
    override_dir: Path | None = None,
) -> KbDeskBundle:
    """Load and validate all 4 Helpdesk KB categories, articles, and Saved Replies.

    Supports per-file campus overrides via ``override_dir`` (for example under
    ``EDUOSS_BLUEPRINT_DIR``) so an institution can customize a single policy
    article or add local templates without duplicating the entire directory.

    Args:
        templates_dir: Optional base directory containing `categories.yaml` and KB folders.
        override_dir: Optional campus overlay directory overriding individual manifests or files.

    Returns:
        Validated `KbDeskBundle` containing ordered categories, articles, replies, and synonyms.
    """
    # Resolve base template root and optional campus blueprint override root.
    root = (templates_dir or KB_TEMPLATES_DIR).resolve()
    ov_root = override_dir.resolve() if (override_dir is not None and override_dir.is_dir()) else None

    # Prefer a campus-level categories manifest when provided, otherwise load the default.
    cat_file = (ov_root / "categories.yaml") if (ov_root and (ov_root / "categories.yaml").is_file()) else (root / "categories.yaml")
    if not cat_file.is_file():
        raise FileNotFoundError(f"Missing Helpdesk KB category manifest: {cat_file}")

    # Validate the top-level YAML structure before instantiating Pydantic schemas.
    raw_cats = yaml.safe_load(cat_file.read_text(encoding="utf-8"))
    if not isinstance(raw_cats, dict) or not isinstance(raw_cats.get("categories"), list):
        raise ValueError(f"{cat_file} must contain a top-level 'categories' list.")

    # Sort categories by display order for deterministic Frappe Helpdesk navigation.
    categories = sorted(
        (KbCategorySpec.model_validate(item) for item in raw_cats["categories"]),
        key=lambda c: c.order,
    )
    # Parse optional RediSearch synonym groups used for ticket deflection search.
    raw_syns = raw_cats.get("synonyms")
    # Default to an empty list when the manifest omits synonym definitions.
    synonyms = (
        [KbSynonymSpec.model_validate(item) for item in raw_syns]
        if isinstance(raw_syns, list)
        else []
    )
    # Initialize flat accumulators across all KB categories.
    articles: list[KbArticleSpec] = []
    saved_replies: list[SavedReplySpec] = []

    for cat in categories:
        # Ensure at least one of the base or override directories exists for each category.
        cat_dir = root / cat.directory
        ov_cat_dir = (ov_root / cat.directory) if ov_root else None
        if not cat_dir.is_dir() and not (ov_cat_dir and ov_cat_dir.is_dir()):
            raise FileNotFoundError(f"Missing KB template directory for category {cat.slug!r}: {cat_dir}")

        # Merge base and campus-override files by filename so a campus can override 1 file or add new ones.
        merged_files: dict[str, tuple[Path, str]] = {}
        if cat_dir.is_dir():
            for md_path in sorted(cat_dir.glob("*.md")):
                merged_files[md_path.name] = (md_path, f"{cat.directory}/{md_path.name}")
        # Overlay campus-specific Markdown files on top of matching base filenames.
        if ov_cat_dir and ov_cat_dir.is_dir():
            for md_path in sorted(ov_cat_dir.glob("*.md")):
                merged_files[md_path.name] = (md_path, f"{cat.directory}/{md_path.name}")

        # Parse each merged Markdown template into a validated article and optional Saved Replies.
        cat_articles: list[KbArticleSpec] = []
        for _fname, (md_path, rel_source) in sorted(merged_files.items()):
            # Extract YAML frontmatter fields and raw Markdown content for this article.
            meta, body = _parse_markdown_with_frontmatter(md_path)
            title = str(meta.get("title") or "").strip()
            raw_order = meta.get("order")
            # Default unspecified article sort order to 50 so explicitly ordered guides appear first.
            order = int(raw_order) if isinstance(raw_order, (int, str)) else 50
            # Inherit category visibility when the article omits an explicit setting.
            visibility_raw = str(meta.get("visibility") or cat.default_visibility).strip()
            # Reject unsupported visibility strings before constructing Pydantic models.
            if visibility_raw not in {"Public", "Customers", "Private"}:
                raise ValueError(
                    f"KB template {md_path} has invalid Frappe visibility {visibility_raw!r}; "
                    "expected 'Public', 'Customers', or 'Private'."
                )
            # Narrow validated string to the Literal visibility type expected by KbArticleSpec.
            visibility: Literal["Public", "Customers", "Private"] = (
                "Public"
                if visibility_raw == "Public"
                else ("Private" if visibility_raw == "Private" else "Customers")
            )

            # Inspect frontmatter for either a list of replies or a single inline Saved Reply.
            article_replies: list[SavedReplySpec] = []
            raw_multi = meta.get("saved_replies")
            single_reply_title = str(meta.get("saved_reply_title") or "").strip()

            if isinstance(raw_multi, list):
                # Multi-reply articles declare one or more scoped Saved Replies in frontmatter.
                for entry in raw_multi:
                    if not isinstance(entry, dict):
                        raise ValueError(f"{md_path} saved_replies entries must be mappings.")
                    # Default scope to Team whenever explicit Frappe agent teams are configured.
                    raw_teams = entry.get("teams")
                    entry_teams = [str(t) for t in raw_teams] if isinstance(raw_teams, list) else []
                    entry_scope_raw = str(entry.get("scope") or ("Team" if entry_teams else "Global")).strip()
                    # Narrow scope string to the Literal value accepted by SavedReplySpec.
                    entry_scope: Literal["Global", "Team", "Personal"] = (
                        "Team" if entry_scope_raw == "Team" else ("Personal" if entry_scope_raw == "Personal" else "Global")
                    )
                    # Build and validate the structured Saved Reply entry for this article.
                    article_replies.append(
                        SavedReplySpec(
                            title=str(entry.get("title") or ""),
                            markdown_body=str(entry.get("body") or ""),
                            # Link each reply back to its source article, parent category, and scope.
                            source_article=title,
                            category_name=cat.category_name,
                            scope=entry_scope,
                            teams=entry_teams,
                        )
                    )
            # Handle articles declaring a single Saved Reply via saved_reply_title.
            elif single_reply_title:
                # Fall back to the article's `## Template` block when no inline body is set.
                reply_body = str(meta.get("saved_reply_body") or "").strip() or _extract_reply_block(body)
                raw_teams = meta.get("saved_reply_teams")
                single_teams = [str(t) for t in raw_teams] if isinstance(raw_teams, list) else []
                single_scope_raw = str(meta.get("saved_reply_scope") or ("Team" if single_teams else "Global")).strip()
                # Narrow scope string to the Literal value accepted by SavedReplySpec.
                single_scope: Literal["Global", "Team", "Personal"] = (
                    "Team" if single_scope_raw == "Team" else ("Personal" if single_scope_raw == "Personal" else "Global")
                )
                # Build and validate the single Saved Reply derived from this KB template.
                article_replies.append(
                    SavedReplySpec(
                        title=single_reply_title,
                        markdown_body=reply_body,
                        # Preserve source article linkage, category, and team visibility settings.
                        source_article=title,
                        category_name=cat.category_name,
                        scope=single_scope,
                        teams=single_teams,
                    )
                )

            # Construct the validated KB article specification and collect its Saved Replies.
            spec = KbArticleSpec(
                title=title,
                category_slug=cat.slug,
                category_name=cat.category_name,
                # Apply resolved visibility, ordering, source provenance, and reply bindings.
                visibility=visibility,
                order=order,
                source_file=rel_source,
                markdown_body=body,
                # Attach all Saved Replies associated with this KB article.
                saved_replies=article_replies,
            )
            cat_articles.append(spec)
            saved_replies.extend(article_replies)

        # Sort articles within each category by numeric order, then alphabetically by title.
        cat_articles.sort(key=lambda a: (a.order, a.title))
        articles.extend(cat_articles)

    # Return the validated Helpdesk KB bundle ready for Frappe desk provisioning.
    return KbDeskBundle(
        categories=categories,
        articles=articles,
        # Include all derived Saved Replies and RediSearch deflection synonyms.
        saved_replies=saved_replies,
        synonyms=synonyms,
    )
