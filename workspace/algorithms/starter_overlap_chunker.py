"""Starter `chunk` stage plugin: paragraph-aware overlapping window section chunker.

Copy this file inside `workspace/algorithms/`, adjust window/overlap heuristics, and benchmark with:
    python /app/scripts/eval_cookbook_rag.py --stage chunk --plugin <path> --mlflow
"""

from __future__ import annotations

from typing import Any


def chunk_section(text: str, meta: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    """Split long Cookbook sections along paragraph boundaries with overlap.

    Args:
        text: Raw Markdown or prose body for one Cookbook section.
        meta: Section metadata containing ``section_title``, ``page_title``,
            and ``anchor`` keys.
        params: Chunking configuration supporting ``window_chars`` and
            ``overlap_chars``.

    Returns:
        Ordered list of chunk dictionaries with ``section_title``, ``anchor``,
        and ``content``.
    """
    # Return early when the section body contains only whitespace.
    cleaned = text.strip()
    if not cleaned:
        return []

    # Resolve display heading, anchor slug, and clamped window/overlap sizes.
    section_title = str(meta.get("section_title") or meta.get("page_title") or "Overview").strip()
    anchor = str(meta.get("anchor") or "").strip().lower()
    window_chars = max(300, int(params.get("window_chars", 1400)))
    overlap_chars = max(0, min(window_chars // 2, int(params.get("overlap_chars", 220))))

    # Emit a single chunk without splitting when text fits within the window.
    if len(cleaned) <= window_chars:
        return [{"section_title": section_title, "anchor": anchor, "content": cleaned}]

    # Split content on blank lines so paragraph boundaries are preserved.
    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    chunks: list[dict[str, Any]] = []
    current = ""

    for para in paragraphs:
        # Greedily append paragraphs until the next addition exceeds window_chars.
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= window_chars:
            current = candidate
            continue
        # Flush buffered chunk when adding the next paragraph overflows window_chars.
        if current:
            # Carry trailing overlap into the start of the new chunk.
            chunks.append({"section_title": section_title, "anchor": anchor, "content": current})
            tail = current[-overlap_chars:].lstrip() if overlap_chars > 0 else ""
            current = f"{tail}\n\n{para}".strip() if tail else para
        else:
            # Single paragraph exceeds window_chars: slice cleanly at word boundaries.
            start = 0
            while start < len(para):
                # Prefer breaking at the last space after a minimum prefix length.
                end = min(len(para), start + window_chars)
                if end < len(para):
                    # Search backward for whitespace before hard-splitting the word.
                    ws = para.rfind(" ", start + 150, end)
                    if ws != -1:
                        end = ws
                # Append non-empty slice and advance cursor with overlap margin.
                part = para[start:end].strip()
                if part:
                    chunks.append({"section_title": section_title, "anchor": anchor, "content": part})
                # Stop once the end of the paragraph is reached; otherwise advance with overlap.
                if end >= len(para):
                    break
                start = max(start + 150, end - overlap_chars)
            current = ""

    # Flush any trailing buffered paragraphs as the final chunk.
    if current:
        chunks.append({"section_title": section_title, "anchor": anchor, "content": current})
    return chunks
