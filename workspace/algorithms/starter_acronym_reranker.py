"""Starter `rerank` stage plugin: higher-ed heading & acronym match booster.

Copy this file inside `workspace/algorithms/`, tune weights or domain acronyms, and benchmark with:
    python /app/scripts/eval_cookbook_rag.py --stage rerank --plugin <path> --mlflow
"""

from __future__ import annotations

import re
from typing import Any

_WORD_RE = re.compile(r"[a-z0-9_]{2,}")
_DEFAULT_ACRONYMS = frozenset({"ipeds", "ferpa", "slds", "nsc", "ftft", "sch", "dfw", "ntr", "irb", "hecvat", "rls", "sop"})


def rerank_hits(query: str, candidates: list[dict[str, Any]], params: dict[str, Any]) -> list[dict[str, Any]]:
    """Boost candidates matching query tokens and higher-ed acronyms in headings.

    Args:
        query: Raw user search query text.
        candidates: Candidate hit dictionaries carrying base scores and metadata.
        params: Tuning map supporting ``heading_weight``, ``acronym_weight``,
            and ``acronyms``.

    Returns:
        Rescored candidate copies sorted by descending score and ascending
        ``chunk_id``.
    """
    if not candidates:
        return []

    # Extract tuning weights and domain acronym set from plugin parameters.
    heading_weight = float(params.get("heading_weight", 0.25))
    acronym_weight = float(params.get("acronym_weight", 0.20))
    acronyms = {str(t).lower() for t in params.get("acronyms", _DEFAULT_ACRONYMS)}

    # Tokenize the query once and isolate recognized higher-ed acronyms.
    q_tokens = set(_WORD_RE.findall(query.lower()))
    q_acronyms = q_tokens & acronyms

    rescored: list[dict[str, Any]] = []
    for cand in candidates:
        # Tokenize candidate title, section heading, and SOP identifier metadata.
        base_score = float(cand.get("score", 0.0))
        heading_text = f"{cand.get('page_title', '')} {cand.get('section_title', '')} {cand.get('sop_id', '')}".lower()
        heading_tokens = set(_WORD_RE.findall(heading_text))

        # Compute normalized overlap ratios and apply multiplicative boost.
        heading_overlap = (len(q_tokens & heading_tokens) / len(q_tokens)) if q_tokens else 0.0
        acronym_overlap = (len(q_acronyms & heading_tokens) / len(q_acronyms)) if q_acronyms else 0.0
        new_score = round(base_score * (1.0 + heading_weight * heading_overlap + acronym_weight * acronym_overlap), 6)

        # Clone candidate dict to avoid mutating caller-owned score records.
        item = dict(cand)
        item["score"] = new_score
        rescored.append(item)

    # Sort deterministically by descending boosted score then chunk_id tie-break.
    rescored.sort(key=lambda row: (-float(row["score"]), str(row["chunk_id"])))
    return rescored
