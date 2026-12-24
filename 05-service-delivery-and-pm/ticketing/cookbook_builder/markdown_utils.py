"""Shared fence-aware Markdown parsing & governance helpers for Cookbook, Audit, and RAG."""

from __future__ import annotations

import re
from collections.abc import Iterator

_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_ANCHOR_SUFFIX_RE = re.compile(r"\s*\{#([a-zA-Z0-9_-]+)\}\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_CHECKLIST_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(.+?)\s*$")
_MERMAID_ORDERED_LABEL_RE = re.compile(r'\[["\']\s*\d+\.\s+')


def slugify_heading(title: str) -> str:
    """Convert a Markdown heading into a lowercase URL-safe section slug.

    Args:
        title: Heading text stripped of leading ``##`` markers.

    Returns:
        Hyphenated lowercase slug defaulting to ``"section"`` when empty.
    """
    # Mirror Zensical/JS section slugification so backend and frontend keys align.
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"


def iter_non_fenced_lines(markdown_text: str) -> Iterator[tuple[int, str]]:
    """Yield ``(1-based line_no, line)`` pairs outside fenced code blocks.

    Args:
        markdown_text: Raw Markdown document content.

    Yields:
        Tuples of ``(line_no, line_text)`` skipping fenced code delimiters and bodies.
    """
    # Track opening/closing fence character (backtick vs tilde) across lines.
    in_fence = False
    fence_char = ""
    for line_no, line in enumerate(markdown_text.splitlines(), 1):
        fm = _FENCE_RE.match(line)
        # Toggle fence state only when matching opening or closing delimiter characters.
        if fm:
            marker = fm.group(1)[0]
            # Enter fenced state when encountering an opening delimiter outside a block.
            if not in_fence:
                in_fence = True
                fence_char = marker
            # Close active fence when matching closing marker is encountered.
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            continue
        # Emit line numbers and content strictly outside fenced blocks.
        if not in_fence:
            yield line_no, line


def extract_markdown_checklist_items(markdown_text: str) -> list[dict[str, object]]:
    """Extract non-fenced Markdown task-list items (``- [ ]`` / ``- [x]``) with owning section titles.

    Args:
        markdown_text: Raw Markdown source text for a Cookbook SOP or onboarding page.

    Returns:
        Ordered list of ``{"section": str, "checked": bool, "text": str}`` dictionaries.
    """
    # Track nearest enclosing H2 heading while collecting non-fenced checklist items.
    current_section = "Checklist"
    items: list[dict[str, object]] = []
    for _line_no, line in iter_non_fenced_lines(markdown_text):
        # Update active section title on every top-level `##` heading.
        hm = _HEADING_RE.match(line)
        if hm:
            current_section = _ANCHOR_SUFFIX_RE.sub("", hm.group(1).strip()).strip() or "Checklist"
            continue
        # Parse GitHub-flavored task-list syntax (`- [ ]` or `- [x]`).
        cm = _CHECKLIST_RE.match(line)
        if cm:
            items.append(
                {
                    # Capture enclosing H2 title, checked state, and trimmed item text.
                    "section": current_section,
                    "checked": cm.group(1).lower() == "x",
                    "text": cm.group(2).strip(),
                }
            )
    return items


def parse_markdown_sections(markdown_text: str) -> list[tuple[str, str, str]]:
    """Extract ``(section_key, title, normalized_body)`` tuples for top-level ``##`` headings.

    Args:
        markdown_text: Raw Markdown document content.

    Returns:
        Ordered list of ``(unique_section_key, clean_title, normalized_markdown_body)`` tuples.
    """
    # Initialize fence tracking and section accumulation buffers.
    lines = markdown_text.splitlines()
    in_fence = False
    fence_char = ""
    sections: list[tuple[str, str, list[str]]] = []
    # Track current H2 key, clean title, and Markdown body lines.
    current_key = ""
    current_title = ""
    current_buf: list[str] = []

    for line in lines:
        # Handle opening/closing code fences so `##` comments inside code never split cards.
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            # Enter fenced mode when opening delimiter appears outside an existing fence.
            if not in_fence:
                in_fence = True
                fence_char = marker
            # Exit fence mode only when closing delimiter matches opener.
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            # Retain fence delimiters inside the enclosing section body.
            if current_key:
                current_buf.append(line)
            continue

        # Detect top-level `##` heading boundaries outside fenced code blocks.
        if not in_fence:
            hm = _HEADING_RE.match(line)
            if hm:
                # Flush previous accumulated section before starting the new one.
                if current_key:
                    sections.append((current_key, current_title, current_buf))
                raw_title = hm.group(1).strip()
                # Prefer explicit `{#slug}` anchors over slugified titles.
                am = _ANCHOR_SUFFIX_RE.search(raw_title)
                if am:
                    current_key = am.group(1).strip()
                    current_title = _ANCHOR_SUFFIX_RE.sub("", raw_title).strip()
                else:
                    # Derive clean slug from heading text when no explicit anchor exists.
                    current_title = raw_title
                    current_key = slugify_heading(raw_title)
                current_buf = [line]
                continue

        # Append content lines to active section buffer.
        if current_key:
            current_buf.append(line)

    # Flush final trailing section at EOF.
    if current_key:
        sections.append((current_key, current_title, current_buf))

    # Disambiguate duplicate heading slugs deterministically (`slug-2`, etc.).
    seen: dict[str, int] = {}
    out: list[tuple[str, str, str]] = []
    for key, title, buf in sections:
        # Increment occurrence counter per slug to guarantee unique keys.
        count = seen.get(key, 0) + 1
        seen[key] = count
        unique_key = key if count == 1 else f"{key}-{count}"
        # Append trimmed section tuple to output list.
        out.append((unique_key, title, "\n".join(buf).strip()))
    return out


def find_oversized_table_rows(markdown_text: str, *, max_cols: int = 6) -> list[tuple[int, int]]:
    """Return ``(line_no, col_count)`` for every non-fenced Markdown table row exceeding ``max_cols``.

    Args:
        markdown_text: Raw Markdown document content.
        max_cols: Maximum permitted pipe-delimited columns per row (default 6).

    Returns:
        List of ``(1-based line_no, observed_col_count)`` violations.
    """
    # Inspect every non-fenced pipe table row excluding separator rows (`---`).
    violations: list[tuple[int, int]] = []
    for line_no, line in iter_non_fenced_lines(markdown_text):
        s_line = line.strip()
        # Count pipe-delimited cells and record any row exceeding `max_cols`.
        if s_line.startswith("|") and s_line.endswith("|") and "---" not in s_line:
            col_count = len(s_line.strip("|").split("|"))
            # Flag rows that exceed the configured screen-fit column budget.
            if col_count > max_cols:
                violations.append((line_no, col_count))
    return violations


def find_mermaid_ordered_list_labels(markdown_text: str) -> list[tuple[int, str]]:
    """Detect Mermaid node labels starting with ``1. `` etc. that Mermaid v11 rejects as markdown lists.

    Args:
        markdown_text: Raw Markdown document content.

    Returns:
        List of ``(1-based line_no, stripped_line)`` matches inside ``mermaid`` code fences.
    """
    # Track active `mermaid` fenced code blocks across the document.
    in_mermaid = False
    fence_char = ""
    issues: list[tuple[int, str]] = []
    # Scan lines sequentially for `["1. ..."]` labels inside mermaid fences.
    for line_no, line in enumerate(markdown_text.splitlines(), 1):
        # Inspect fence openings and closings to scope checks strictly to mermaid blocks.
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            lang = fm.group(2).strip().lower()
            # Enter mermaid block when fence info string starts with `mermaid`.
            if not in_mermaid and lang.startswith("mermaid"):
                in_mermaid = True
                fence_char = marker
            # Exit mermaid block on matching closing fence delimiter.
            elif in_mermaid and marker == fence_char:
                in_mermaid = False
                fence_char = ""
            continue
        # Flag any node label beginning with `<digits>. ` inside a Mermaid diagram.
        if in_mermaid and _MERMAID_ORDERED_LABEL_RE.search(line):
            issues.append((line_no, line.strip()))
    return issues
