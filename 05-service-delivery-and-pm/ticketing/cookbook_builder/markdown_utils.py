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
    """Convert a Markdown heading into a lowercase URL-safe section slug."""
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"


def iter_non_fenced_lines(markdown_text: str) -> Iterator[tuple[int, str]]:
    """Yield `(1-based line_no, line)` pairs outside fenced code blocks."""
    in_fence = False
    fence_char = ""
    for line_no, line in enumerate(markdown_text.splitlines(), 1):
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            continue
        if not in_fence:
            yield line_no, line


def extract_markdown_checklist_items(markdown_text: str) -> list[dict[str, object]]:
    """Extract non-fenced Markdown task-list items (`- [ ]` / `- [x]`) with owning section titles."""
    current_section = "Checklist"
    items: list[dict[str, object]] = []
    for _line_no, line in iter_non_fenced_lines(markdown_text):
        hm = _HEADING_RE.match(line)
        if hm:
            current_section = _ANCHOR_SUFFIX_RE.sub("", hm.group(1).strip()).strip() or "Checklist"
            continue
        cm = _CHECKLIST_RE.match(line)
        if cm:
            items.append(
                {
                    "section": current_section,
                    "checked": cm.group(1).lower() == "x",
                    "text": cm.group(2).strip(),
                }
            )
    return items


def parse_markdown_sections(markdown_text: str) -> list[tuple[str, str, str]]:
    """Extract `(section_key, title, normalized_body)` tuples for top-level `##` headings."""
    lines = markdown_text.splitlines()
    in_fence = False
    fence_char = ""
    sections: list[tuple[str, str, list[str]]] = []
    current_key = ""
    current_title = ""
    current_buf: list[str] = []

    for line in lines:
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            if not in_fence:
                in_fence = True
                fence_char = marker
            elif marker == fence_char:
                in_fence = False
                fence_char = ""
            if current_key:
                current_buf.append(line)
            continue

        if not in_fence:
            hm = _HEADING_RE.match(line)
            if hm:
                if current_key:
                    sections.append((current_key, current_title, current_buf))
                raw_title = hm.group(1).strip()
                am = _ANCHOR_SUFFIX_RE.search(raw_title)
                if am:
                    current_key = am.group(1).strip()
                    current_title = _ANCHOR_SUFFIX_RE.sub("", raw_title).strip()
                else:
                    current_title = raw_title
                    current_key = slugify_heading(raw_title)
                current_buf = [line]
                continue

        if current_key:
            current_buf.append(line)

    if current_key:
        sections.append((current_key, current_title, current_buf))

    seen: dict[str, int] = {}
    out: list[tuple[str, str, str]] = []
    for key, title, buf in sections:
        count = seen.get(key, 0) + 1
        seen[key] = count
        unique_key = key if count == 1 else f"{key}-{count}"
        out.append((unique_key, title, "\n".join(buf).strip()))
    return out


def find_oversized_table_rows(markdown_text: str, *, max_cols: int = 6) -> list[tuple[int, int]]:
    """Return `(line_no, col_count)` for every non-fenced Markdown table row exceeding `max_cols`."""
    violations: list[tuple[int, int]] = []
    for line_no, line in iter_non_fenced_lines(markdown_text):
        s_line = line.strip()
        if s_line.startswith("|") and s_line.endswith("|") and "---" not in s_line:
            col_count = len(s_line.strip("|").split("|"))
            if col_count > max_cols:
                violations.append((line_no, col_count))
    return violations


def find_mermaid_ordered_list_labels(markdown_text: str) -> list[tuple[int, str]]:
    """Detect Mermaid node labels starting with `1. ` etc. that Mermaid v11 rejects as markdown lists."""
    in_mermaid = False
    fence_char = ""
    issues: list[tuple[int, str]] = []
    for line_no, line in enumerate(markdown_text.splitlines(), 1):
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)[0]
            lang = fm.group(2).strip().lower()
            if not in_mermaid and lang.startswith("mermaid"):
                in_mermaid = True
                fence_char = marker
            elif in_mermaid and marker == fence_char:
                in_mermaid = False
                fence_char = ""
            continue
        if in_mermaid and _MERMAID_ORDERED_LABEL_RE.search(line):
            issues.append((line_no, line.strip()))
    return issues
