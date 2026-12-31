"""Starter `chunk` stage plugin: paragraph-aware overlapping window section chunker.

Copy this file inside `workspace/algorithms/`, adjust window/overlap heuristics, and benchmark with:
    python /app/scripts/eval_cookbook_rag.py --stage chunk --plugin <path> --mlflow
"""

from __future__ import annotations

from typing import Any


def chunk_section(text: str, meta: dict[str, Any], params: dict[str, Any]) -> list[dict[str, Any]]:
    """Split long Cookbook sections along paragraph boundaries with configurable character overlap."""
    cleaned = text.strip()
    if not cleaned:
        return []

    section_title = str(meta.get("section_title") or meta.get("page_title") or "Overview").strip()
    anchor = str(meta.get("anchor") or "").strip().lower()
    window_chars = max(300, int(params.get("window_chars", 1400)))
    overlap_chars = max(0, min(window_chars // 2, int(params.get("overlap_chars", 220))))

    if len(cleaned) <= window_chars:
        return [{"section_title": section_title, "anchor": anchor, "content": cleaned}]

    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    chunks: list[dict[str, Any]] = []
    current = ""

    for para in paragraphs:
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= window_chars:
            current = candidate
            continue
        if current:
            chunks.append({"section_title": section_title, "anchor": anchor, "content": current})
            tail = current[-overlap_chars:].lstrip() if overlap_chars > 0 else ""
            current = f"{tail}\n\n{para}".strip() if tail else para
        else:
            # Single paragraph exceeds window_chars: slice cleanly at word boundaries.
            start = 0
            while start < len(para):
                end = min(len(para), start + window_chars)
                if end < len(para):
                    ws = para.rfind(" ", start + 150, end)
                    if ws != -1:
                        end = ws
                part = para[start:end].strip()
                if part:
                    chunks.append({"section_title": section_title, "anchor": anchor, "content": part})
                if end >= len(para):
                    break
                start = max(start + 150, end - overlap_chars)
            current = ""

    if current:
        chunks.append({"section_title": section_title, "anchor": anchor, "content": current})
    return chunks
