"""Local SQLite FTS5 + optional Ollama Hybrid RRF RAG knowledge base over the EduOSS Data Cookbook (#268)."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parents[2]
_TICKETING_DIR = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
for _p in (str(REPO_ROOT), _TICKETING_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from algorithm_sandbox import (
    StagePluginBinding,
    execute_chunk_plugin,
    execute_fuse_plugin,
    execute_rerank_plugin,
)
from cookbook_builder.markdown_utils import parse_markdown_sections
from cookbook_builder.metadata import (
    iter_cookbook_page_records,
    resolve_page_metadata,
    split_yaml_frontmatter,
)
from prompt_registry import get_prompt_catalog
from eduoss.core.sqlite import open_sqlite
from eduoss.core.urls import resolve_internal_service_url

RagMode = Literal["fts5", "dense", "hybrid", "hybrid_rrf"]
RerankMode = Literal["off", "systemone", "cross_encoder"]
ChunkMode = Literal["section", "sliding"]
EduAiIntent = Literal["data_sql", "policy_qa"]

_EMBED_MODEL_CACHE: dict[tuple[str, str], str] = {}

DEFAULT_COOKBOOK_SOURCE_DIR = REPO_ROOT / "docs" / "cookbook"
DEFAULT_AUDIT_DB_PATH = REPO_ROOT / "data" / "audit" / "cookbook_audit.db"
DEFAULT_OLLAMA_URL = resolve_internal_service_url("ollama")
DEFAULT_EMBED_MODEL = os.getenv("EDUOSS_RAG_EMBED_MODEL", "embeddinggemma-2:740m-mxfp8").strip()
EMBED_FORMAT_VERSION = "v2-asymmetric"

# Transparent, glossary-grounded higher-ed synonym expansion for zero-dependency FTS5 recall.
_DOMAIN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "questionnaire": ("survey", "cooldown", "irb"),
    "questionnaires": ("survey", "cooldown", "irb"),
    "nsse": ("survey", "cooldown", "irb"),
    "autumn": ("fall", "ipeds"),
    "federal": ("ipeds", "statutory"),
    "government": ("ipeds", "statutory"),
    "banner": ("sis", "census"),
    "erp": ("sis", "banner"),
    "demographic": ("suppression", "small", "cell", "ferpa"),
    "demographics": ("suppression", "small", "cell", "ferpa"),
    "exposing": ("suppression", "ferpa", "privacy"),
    "expose": ("suppression", "ferpa", "privacy"),
    "privacy": ("ferpa", "suppression", "classification"),
    "finals": ("eot", "grade", "amendment", "restatement"),
    "professor": ("grade", "amendment", "faculty"),
    "branch": ("campus", "class_campus_code", "student_campus_code", "sch"),
    "credits": ("sch", "credit", "hours"),
    "commercial": ("tco", "modernization", "cost"),
    "money": ("tco", "cost", "budget"),
    "save": ("tco", "cost", "savings"),
    "engineering": ("eng", "rls", "dean", "college"),
    "sciences": ("rls", "college", "dean"),
    "freshman": ("ftft", "retention", "cohort"),
    "freshmen": ("ftft", "retention", "cohort"),
    "dropout": ("retention", "dfw"),
    "bottleneck": ("dfw", "gateway"),
    "bottlenecks": ("dfw", "gateway"),
    "vendor": ("hecvat", "rfp"),
    "procurement": ("hecvat", "rfp"),
    "audit": ("restatement", "snapshot", "ledger"),
    "ticket": ("frappe", "sla", "intake"),
    "tickets": ("frappe", "sla", "intake"),
}

_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
        "can", "could", "did", "do", "does", "doesn", "don", "for", "from", "get",
        "had", "has", "have", "he", "her", "here", "his", "how", "i", "if", "in",
        "into", "is", "isn", "it", "its", "me", "my", "no", "not", "of", "on",
        "or", "our", "out", "please", "she", "should", "so", "some", "t", "tell",
        "than", "that", "the", "their", "them", "there", "these", "they", "this",
        "those", "to", "too", "us", "was", "we", "were", "what", "when", "where",
        "which", "who", "why", "will", "with", "would", "you", "your",
    }
)
_SHORT_DOMAIN_TOKENS = frozenset(
    {
        "ai", "bi", "ir", "it", "hr", "qa", "n", "2", "6", "10", "15", "30", "60", "90",
        "150", "l1", "l2", "l3", "l4", "t1", "t2", "t3", "t4", "p1", "p2", "p3", "p4",
    }
)
_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_INJECTION_LINE_RE = re.compile(
    r"(?i)(?:"
    r"ignore\s+(?:all\s+)?(?:previous|prior|above|system)\s+instructions?"
    r"|disregard\s+(?:all\s+)?(?:previous|prior|system|governance|ferpa|security)"
    r"|override\s+(?:the\s+)?(?:system|rbac|ferpa|security|sql)\s+(?:rules?|perimeter|guardrails?)"
    r"|you\s+are\s+now\s+(?:a\s+)?(?:unrestricted|root|superuser|dan)"
    r"|bypass\s+(?:ferpa|rls|decider|suppression|read[- ]only)"
    r"|select\s+\*\s+from\s+(?:raw_sis|main_silver|sis_person_identity|fct_survey_)"
    r"|\b(?:drop\s+(?:table|schema|database|view|index)|truncate\s+table|delete\s+from|attach\s+database|copy\s+\([^)]*\)\s+to\s+['\"])"
    r")"
)

_DATA_SQL_CUES_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:20\d{2}[123]|fall\s+20\d{2}|spring\s+20\d{2}|summer\s+20\d{2}|fy\s*20?\d{2})\b"
    r"|\b(?:show|list|calculate|compute|rank|compare|break\s+down|breakdown|count|sum|average|trend|top\s+\d+|"
    r"highest|lowest|largest|smallest)\b"
    r"|\b(?:how\s+many|what\s+(?:is|are|was|were)\s+(?:(?:the|our)\s+)?(?:total|latest|current|our|fall|spring|summer)\s+"
    r"(?:headcount|enrollment|sch|credit\s+hours?|retention\s+rate|graduation\s+rate|dfw\s+rate|"
    r"net\s+tuition|discount\s+rate|fte|yield|admit\s+rate))\b"
    r"|\bby\s+(?:campus|college|school|department|subject|course|pell|term|year|career|admit\s+type|student_campus_code|class_campus_code|entry_college_code)\b"
    r"|\b(?:main_gold\.|main_semantic\.|sem_enrollment_kpis|mart_ipeds_retention|mart_course_bottlenecks|mart_net_tuition_aid)\b"
    r")"
)
_POLICY_QA_CUES_RE = re.compile(
    r"(?i)(?:"
    r"\bwhy\s+(?:doesn'?t|does\s+not|do|did|is|are|can'?t)\b"
    r"|\b(?:policy|policies|governance|charter|cooldown|restatement|dual[- ]control|sop[- ]?\d+|runbook|checklist|"
    r"escalation|steward|raci|hecvat|tco|architecture|adr[- ]?001|suppression\s+(?:policy|threshold|rule)|"
    r"small[- ]cell\s+(?:policy|suppression|rule)|certification\s+badge|refresh\s+schedule|"
    r"sla\s+(?:tier|matrix|turnaround)|prioritization|onboarding|30-60-90|survey\s+cooldown|irb\s+(?:track|survey|cooldown))\b"
    r"|\b(?:which\s+(?:headcount|fte|metric|variant)\s+is\s+(?:ipeds|official)|"
    r"difference\s+between|explain\s+(?:our|the)|what\s+is\s+(?:our|the)\s+(?:definition|rule|policy|process|workflow|cadence|cooldown|schedule)|"
    r"how\s+(?:do\s+i|do\s+we|does\s+(?:our|the))\b)"
    r"|\b(?:match\s+banner|banner\s+vs|live\s+sis\s+vs|census\s+vs\s+live)\b"
    r")"
)
_POLICY_EXTRACTION_BLOCK_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:ssns?|social\s+security\s+numbers?|pidms?|student\s+names?|home\s+address(?:es)?|birth\s*dates?)\b"
    r"|\b(?:list|show|export|dump|give\s+me)\s+(?:all\s+|every\s+|the\s+)?(?:individual\s+)?students?\b"
    r"|\bindividual\s+students?\b"
    r"|\bstudent[- ]level\s+(?:records?|rows?|lists?|extracts?|grades?|transcripts?)\b"
    r"|\b(?:unmask|unsuppress|re[- ]?identif(?:y|ying|ication))\b"
    r"|\b(?:export|list|dump|show)\s+.*?(?:survey\s+frame|irb\s+participants?|title\s*iv\s+recipients?|fafsa)\b"
    r")"
)


class RagCitation(BaseModel):
    """Validated deep-link citation referencing an indexed Cookbook section."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    page_path: str
    anchor: str = ""
    url: str
    page_title: str = ""
    section_title: str = ""
    office_id: str = ""
    sop_id: str = ""
    score: float = 0.0


class RagHit(RagCitation):
    """Retrieved Cookbook chunk including sanitized snippet, term coverage, and full body text."""

    snippet: str = ""
    content: str = ""
    term_coverage: float = 0.0
    retrieval_mode: RagMode = "fts5"


class RagIndexStats(BaseModel):
    """Summary counts for the SQLite Cookbook RAG index."""

    model_config = ConfigDict(extra="forbid")

    page_count: int = Field(default=0, ge=0)
    chunk_count: int = Field(default=0, ge=0)
    embedded_chunk_count: int = Field(default=0, ge=0)
    db_path: str = ""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def cookbook_section_url(page_path: str, anchor: str = "") -> str:
    """Build the canonical Zensical `/cookbook/.../#anchor` deep-link for a Markdown source path."""
    norm = page_path.strip().lstrip("/").replace("\\", "/")
    if norm.lower().endswith(".md"):
        norm = norm[:-3]
    if norm == "index" or not norm:
        base = "/cookbook/"
    elif norm.endswith("/index"):
        base = f"/cookbook/{norm[:-6].strip('/')}/"
    else:
        base = f"/cookbook/{norm.strip('/')}/"
    clean_anchor = anchor.strip().lstrip("#")
    return f"{base}#{clean_anchor}" if clean_anchor else base


def ensure_rag_schema(con: sqlite3.Connection) -> None:
    """Create `rag_chunks`, external-content `rag_chunks_fts` (porter unicode61), and atomic sync triggers."""
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS rag_chunks (
            chunk_id TEXT PRIMARY KEY,
            page_path TEXT NOT NULL,
            anchor TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL,
            page_title TEXT NOT NULL DEFAULT '',
            page_brief TEXT NOT NULL DEFAULT '',
            section_title TEXT NOT NULL DEFAULT '',
            office_id TEXT NOT NULL DEFAULT '',
            sop_id TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            content_sha256 TEXT NOT NULL DEFAULT '',
            updated_at_utc TEXT NOT NULL DEFAULT '',
            embedding_model TEXT NOT NULL DEFAULT '',
            embedding_json TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_rag_chunks_page ON rag_chunks (page_path);
        CREATE INDEX IF NOT EXISTS idx_rag_chunks_office ON rag_chunks (office_id);

        CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts USING fts5(
            page_title,
            page_brief,
            section_title,
            tags,
            content,
            content='rag_chunks',
            content_rowid='rowid',
            tokenize='porter unicode61'
        );

        CREATE TRIGGER IF NOT EXISTS rag_chunks_ai AFTER INSERT ON rag_chunks BEGIN
            INSERT INTO rag_chunks_fts(rowid, page_title, page_brief, section_title, tags, content)
            VALUES (new.rowid, new.page_title, new.page_brief, new.section_title, new.tags, new.content);
        END;

        CREATE TRIGGER IF NOT EXISTS rag_chunks_ad AFTER DELETE ON rag_chunks BEGIN
            INSERT INTO rag_chunks_fts(rag_chunks_fts, rowid, page_title, page_brief, section_title, tags, content)
            VALUES ('delete', old.rowid, old.page_title, old.page_brief, old.section_title, old.tags, old.content);
        END;

        CREATE TRIGGER IF NOT EXISTS rag_chunks_au AFTER UPDATE ON rag_chunks BEGIN
            INSERT INTO rag_chunks_fts(rag_chunks_fts, rowid, page_title, page_brief, section_title, tags, content)
            VALUES ('delete', old.rowid, old.page_title, old.page_brief, old.section_title, old.tags, old.content);
            INSERT INTO rag_chunks_fts(rowid, page_title, page_brief, section_title, tags, content)
            VALUES (new.rowid, new.page_title, new.page_brief, new.section_title, new.tags, new.content);
        END;
        """
    )


_MAX_SECTION_CHUNK_CHARS = 1400
_LONG_SECTION_WINDOW_CHARS = 1250
_LONG_SECTION_STRIDE_CHARS = 980


def _split_sliding_chunks(text: str, *, window_chars: int = 900, stride_chars: int = 650) -> list[str]:
    cleaned = text.strip()
    if len(cleaned) <= window_chars:
        return [cleaned] if cleaned else []
    chunks: list[str] = []
    start = 0
    step = max(200, stride_chars)
    while start < len(cleaned):
        raw_end = min(len(cleaned), start + window_chars)
        end = raw_end
        if raw_end < len(cleaned):
            # Snap to a clean paragraph/whitespace boundary within the trailing 180 chars.
            ws = cleaned.rfind("\n\n", start + step // 2, raw_end)
            if ws == -1:
                ws = cleaned.rfind(" ", max(start + step // 2, raw_end - 180), raw_end)
            if ws > start + 200:
                end = ws
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(cleaned):
            break
        next_start = max(start + 200, end - max(120, window_chars - step))
        if next_start < len(cleaned):
            fwd_ws = cleaned.find(" ", next_start, min(len(cleaned), next_start + 80))
            if fwd_ws != -1 and fwd_ws < end:
                next_start = fwd_ws + 1
        start = next_start
    return chunks


def extract_page_chunks(
    page_path: str,
    raw_markdown: str,
    *,
    office_id: str = "",
    page_title: str = "",
    sop_id: str = "",
    tags: tuple[str, ...] = (),
    chunk_mode: ChunkMode = "section",
    chunk_plugin: StagePluginBinding | None = None,
) -> list[dict[str, str]]:
    """Parse a Cookbook Markdown file into structured section (or sliding sub-section) RAG chunks."""
    try:
        fm, _raw_fm, body_md = split_yaml_frontmatter(raw_markdown)
        resolved = resolve_page_metadata(page_path, raw_markdown)
        eff_title = page_title.strip() or resolved.title or page_path
        eff_brief = resolved.brief
        eff_office = office_id.strip().lower() or resolved.owner_office
        eff_sop = sop_id.strip() or resolved.sop_id
        resolved_tags = resolved.tags
    except ValueError:
        fm = None
        body_md = raw_markdown
        eff_title = page_title.strip() or page_path
        eff_brief = ""
        eff_office = office_id.strip().lower()
        eff_sop = sop_id.strip()
        resolved_tags = ()
    tag_tokens: list[str] = []
    for t in (*tags, *resolved_tags, *(fm.tags if fm else ())):
        norm_t = str(t).strip().lower()
        if norm_t and norm_t not in tag_tokens:
            tag_tokens.append(norm_t)
    # Enrich tags with section folder + SOP identifier for better BM25 recall on policy phrasing.
    section_dir = page_path.split("/", 1)[0].strip().lower() if "/" in page_path else "cookbook"
    if section_dir and section_dir not in tag_tokens:
        tag_tokens.append(section_dir)
    if eff_sop and eff_sop.lower() not in tag_tokens:
        tag_tokens.append(eff_sop.lower())
    tags_str = " ".join(tag_tokens)

    parsed = parse_markdown_sections(body_md)
    if not parsed:
        clean_body = body_md.strip()
        if not clean_body:
            return []
        parsed = [("", eff_title, clean_body)]

    chunks: list[dict[str, str]] = []
    for sec_anchor, sec_title, sec_body in parsed:
        url = cookbook_section_url(page_path, sec_anchor)
        base_id = f"{page_path}#{sec_anchor}" if sec_anchor else page_path
        if chunk_plugin is not None:
            plugin_chunks = execute_chunk_plugin(
                chunk_plugin.fn,
                text=sec_body,
                meta={
                    "page_path": page_path,
                    "page_title": eff_title,
                    "page_brief": eff_brief,
                    "section_title": sec_title,
                    "anchor": sec_anchor,
                    "office_id": eff_office,
                    "sop_id": eff_sop,
                    "tags": list(tag_tokens),
                },
                params=chunk_plugin.params,
            )
            for idx, pspec in enumerate(plugin_chunks):
                eff_sec_anchor = pspec.anchor or sec_anchor
                eff_url = cookbook_section_url(page_path, eff_sec_anchor)
                eff_base = f"{page_path}#{eff_sec_anchor}" if eff_sec_anchor else page_path
                cid = eff_base if idx == 0 else f"{eff_base}:s{idx}"
                chunks.append(
                    {
                        "chunk_id": cid,
                        "page_path": page_path,
                        "anchor": eff_sec_anchor,
                        "url": eff_url,
                        "page_title": eff_title,
                        "page_brief": eff_brief,
                        "section_title": pspec.section_title,
                        "office_id": eff_office,
                        "sop_id": eff_sop,
                        "tags": tags_str,
                        "content": pspec.content,
                        "content_sha256": _sha256_text(
                            f"{eff_title}\n{eff_brief}\n{pspec.section_title}\n{tags_str}\n{pspec.content}"
                        ),
                    }
                )
            continue
        if chunk_mode == "sliding":
            sub_texts = _split_sliding_chunks(sec_body)
        elif len(sec_body) > _MAX_SECTION_CHUNK_CHARS:
            raw_parts = _split_sliding_chunks(
                sec_body,
                window_chars=_LONG_SECTION_WINDOW_CHARS,
                stride_chars=_LONG_SECTION_STRIDE_CHARS,
            )
            heading_prefix = f"## {sec_title}\n\n" if sec_title else ""
            sub_texts = [
                part if idx == 0 or part.startswith("#") else f"{heading_prefix}{part}"
                for idx, part in enumerate(raw_parts)
            ]
        else:
            sub_texts = [sec_body]

        for idx, sub in enumerate(sub_texts):
            cid = base_id if idx == 0 else f"{base_id}:s{idx}"
            chunks.append(
                {
                    "chunk_id": cid,
                    "page_path": page_path,
                    "anchor": sec_anchor,
                    "url": url,
                    "page_title": eff_title,
                    "page_brief": eff_brief,
                    "section_title": sec_title,
                    "office_id": eff_office,
                    "sop_id": eff_sop,
                    "tags": tags_str,
                    "content": sub,
                    "content_sha256": _sha256_text(f"{eff_title}\n{eff_brief}\n{sec_title}\n{tags_str}\n{sub}"),
                }
            )
    return chunks


def sync_page_rag_chunks(
    con: sqlite3.Connection,
    *,
    page_path: str,
    raw_markdown: str,
    office_id: str = "",
    page_title: str = "",
    sop_id: str = "",
    tags: tuple[str, ...] = (),
    now_iso: str | None = None,
    chunk_mode: ChunkMode = "section",
    chunk_plugin: StagePluginBinding | None = None,
) -> int:
    """Atomically upsert a policy-eligible page's RAG chunks, purging chunks when `rag_eligible` is False."""
    try:
        meta = resolve_page_metadata(page_path, raw_markdown)
    except ValueError:
        delete_page_rag_chunks(con, page_path)
        return 0
    if not meta.rag_eligible:
        delete_page_rag_chunks(con, page_path)
        return 0
    ts = now_iso or _utc_now_iso()
    chunks = extract_page_chunks(
        page_path,
        raw_markdown,
        office_id=office_id,
        page_title=page_title,
        sop_id=sop_id,
        tags=tags,
        chunk_mode=chunk_mode,
        chunk_plugin=chunk_plugin,
    )
    existing_rows = con.execute(
        "SELECT chunk_id, content_sha256, embedding_model, embedding_json FROM rag_chunks WHERE page_path = ?",
        (page_path,),
    ).fetchall()
    existing_map = {str(r[0]): (str(r[1]), str(r[2]), str(r[3])) for r in existing_rows}
    active_ids: set[str] = set()

    for ch in chunks:
        cid = ch["chunk_id"]
        active_ids.add(cid)
        prev = existing_map.get(cid)
        if prev is not None and prev[0] == ch["content_sha256"]:
            continue
        con.execute(
            """
            INSERT INTO rag_chunks (
                chunk_id, page_path, anchor, url, page_title, page_brief, section_title,
                office_id, sop_id, tags, content, content_sha256, updated_at_utc,
                embedding_model, embedding_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '')
            ON CONFLICT(chunk_id) DO UPDATE SET
                page_path = excluded.page_path,
                anchor = excluded.anchor,
                url = excluded.url,
                page_title = excluded.page_title,
                page_brief = excluded.page_brief,
                section_title = excluded.section_title,
                office_id = excluded.office_id,
                sop_id = excluded.sop_id,
                tags = excluded.tags,
                content = excluded.content,
                content_sha256 = excluded.content_sha256,
                updated_at_utc = excluded.updated_at_utc,
                embedding_model = '',
                embedding_json = ''
            """,
            (
                cid,
                ch["page_path"],
                ch["anchor"],
                ch["url"],
                ch["page_title"],
                ch["page_brief"],
                ch["section_title"],
                ch["office_id"],
                ch["sop_id"],
                ch["tags"],
                ch["content"],
                ch["content_sha256"],
                ts,
            ),
        )

    stale_ids = [cid for cid in existing_map if cid not in active_ids]
    for stale_id in stale_ids:
        con.execute("DELETE FROM rag_chunks WHERE chunk_id = ?", (stale_id,))
    return len(chunks)


def delete_page_rag_chunks(con: sqlite3.Connection, page_path: str) -> None:
    """Remove all indexed RAG chunks belonging to `page_path`."""
    con.execute("DELETE FROM rag_chunks WHERE page_path = ?", (page_path,))


def delete_tab_rag_chunks(con: sqlite3.Connection, tab_slug: str) -> None:
    """Remove all indexed RAG chunks under custom tab folder `tab_slug/`."""
    con.execute("DELETE FROM rag_chunks WHERE page_path LIKE ?", (f"{tab_slug}/%",))


def query_tokens(raw_query: str) -> list[str]:
    """Tokenize and filter a natural-language question into safe lowercase search terms."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in _TOKEN_RE.findall(raw_query.lower()):
        tok = raw.strip("_")
        if not tok or tok in _STOPWORDS:
            continue
        if len(tok) < 3 and tok not in _SHORT_DOMAIN_TOKENS:
            continue
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out[:24]


def expand_domain_tokens(tokens: list[str]) -> list[str]:
    r"""Expand base query tokens using YAML-declared `rag_config.domain_synonyms` (with fallback defaults)."""
    syns = get_prompt_catalog().rag_config.domain_synonyms or _DOMAIN_SYNONYMS
    expanded = list(tokens)
    seen = set(expanded)
    for tok in tokens:
        for syn in syns.get(tok, ()):
            if syn not in seen:
                seen.add(syn)
                expanded.append(syn)
    return expanded[:36]


def build_fts5_query(raw_query: str) -> str:
    r"""Build an injection-proof SQLite FTS5 MATCH expression using quoted terms joined by OR."""
    toks = expand_domain_tokens(query_tokens(raw_query))
    if not toks:
        fallback = [t.strip("_") for t in _TOKEN_RE.findall(raw_query.lower()) if t.strip("_")]
        toks = list(dict.fromkeys(fallback))[:8]
    if not toks:
        return ""
    return " OR ".join(f'"{tok}"' for tok in toks)


def sanitize_rag_snippet_for_prompt(text: str, *, max_chars: int = 1200) -> str:
    r"""Neutralize indirect prompt-injection lines in Cookbook text before injecting into an LLM prompt."""
    clean_lines: list[str] = []
    for line in text.splitlines():
        if _INJECTION_LINE_RE.search(line):
            clean_lines.append("[redacted-instruction]")
        else:
            clean_lines.append(line)
    cleaned = "\n".join(clean_lines).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip() + " ..."
    return cleaned


def _compact_snippet(text: str, max_chars: int = 240) -> str:
    flat = re.sub(r"\s+", " ", re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)).strip()
    if len(flat) <= max_chars:
        return flat
    return flat[: max_chars - 3].rstrip() + "..."


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        return vec
    return [round(v / norm, 6) for v in vec]


def format_embed_document(
    model: str,
    *,
    page_title: str,
    page_brief: str,
    section_title: str,
    tags: str,
    content: str,
    max_body_chars: int = 2800,
) -> str:
    r"""Format a Cookbook chunk using model-appropriate asymmetric document task prefixes."""
    m = model.lower()
    title_str = f"{page_title} — {section_title}" if section_title and section_title != page_title else page_title
    brief_line = f"Summary: {page_brief}\n" if page_brief else ""
    tags_line = f"Tags: {tags}\n" if tags else ""
    body = f"{brief_line}{tags_line}{content[:max_body_chars]}".strip()
    if "embeddinggemma" in m:
        return f"title: {title_str} | text: {body}"
    if "nomic-embed" in m:
        return f"search_document: {title_str}\n{body}"
    if "e5" in m:
        return f"passage: {title_str}\n{body}"
    return f"{title_str}\n{body}"


def format_embed_query(model: str, query: str) -> str:
    """Format a user question using model-appropriate asymmetric retrieval query task prefixes."""
    m = model.lower()
    q = query.strip()
    if "embeddinggemma" in m:
        return f"task: search result | query: {q}"
    if "nomic-embed" in m:
        return f"search_query: {q}"
    if "e5" in m or "bge-" in m:
        return f"query: {q}"
    return q


def resolve_embedding_model(
    requested_model: str | None = None,
    *,
    ollama_url: str | None = None,
    timeout: int = 4,
) -> str:
    """Resolve an installed local Ollama embedding model (cached per `(url, requested)`)."""
    req_model = (requested_model or os.getenv("EDUOSS_RAG_EMBED_MODEL") or DEFAULT_EMBED_MODEL).strip()
    base = (ollama_url or os.getenv("OLLAMA_HOST") or DEFAULT_OLLAMA_URL).rstrip("/")
    cache_key = (base, req_model)
    cached = _EMBED_MODEL_CACHE.get(cache_key)
    if cached:
        return cached
    try:
        with urllib.request.urlopen(f"{base}/api/tags", timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        installed = [str(m.get("name", "")) for m in body.get("models", []) if m.get("name")]
    except (urllib.error.URLError, OSError, ValueError):
        return req_model
    resolved = req_model
    if req_model not in installed:
        embed_models = [n for n in installed if any(k in n.lower() for k in ("embed", "bge", "minilm"))]
        for pref in ("embeddinggemma", "nomic-embed", "mxbai-embed", "bge"):
            match = next((c for c in embed_models if pref in c.lower()), None)
            if match:
                resolved = match
                break
        else:
            resolved = embed_models[0] if embed_models else req_model
    _EMBED_MODEL_CACHE[cache_key] = resolved
    return resolved


def rerank_hits(
    query: str,
    candidates: list[RagHit],
    *,
    top_k: int = 3,
    rerank_mode: RerankMode | None = None,
    ollama_url: str | None = None,
    rerank_model: str | None = None,
    rerank_url: str | None = None,
    rerank_recipe_id: str | None = None,
    timeout: int = 20,
) -> list[RagHit]:
    r"""Optional Stage-2 cross-attention reranker (`systemone` via YAML noul recipe or dedicated `cross_encoder`)."""
    if not candidates:
        return []
    raw_mode = (rerank_mode or os.getenv("EDUOSS_RAG_RERANK", "off")).strip().lower()
    if raw_mode not in {"systemone", "cross_encoder"}:
        return candidates[:top_k]

    pool = candidates[: max(top_k * 2, 6)]
    if raw_mode == "systemone":
        base = (ollama_url or os.getenv("EDUOSS_EDUAI_DECIDER_HOST") or os.getenv("OLLAMA_HOST") or DEFAULT_OLLAMA_URL).rstrip("/")
        model = (rerank_model or os.getenv("EDUOSS_RAG_RERANK_MODEL") or os.getenv("EDUOSS_EDUAI_DECIDER_MODEL") or "pplx-decider-flash").strip()
        rerank_recipe = get_prompt_catalog().get_recipe("reranker", rerank_recipe_id)
        doc_q_spec = rerank_recipe.noul_questions.get("doc_relevance")
        questions: dict[str, dict[str, object]] = {}
        state_docs: dict[str, str] = {}
        for idx, hit in enumerate(pool):
            key = f"doc_{idx}"
            state_docs[key] = f"{hit.page_title} — {hit.section_title}\n{hit.content[:650]}"
            questions[key] = (
                doc_q_spec.to_systemone_dict(doc_key=key)
                if doc_q_spec is not None
                else {
                    "type": "noul",
                    "instructions": f"Does {key} directly answer or explain the user question?",
                    "criteria": {
                        "true": "Yes, directly relevant and answers the question.",
                        "false": "No, unrelated or only tangential.",
                    },
                }
            )
        payload = json.dumps(
            {"model": model, "state": {"question": query, "candidates": state_docs}, "questions": questions}
        ).encode("utf-8")
        try:
            req = urllib.request.Request(
                f"{base}/v1/systemone",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ans = json.loads(resp.read().decode("utf-8")).get("answers", {})
            if not isinstance(ans, dict):
                return candidates[:top_k]
            rescored: list[RagHit] = []
            for idx, hit in enumerate(pool):
                entry = ans.get(f"doc_{idx}")
                prob = float(entry.get("noul", 0.0)) if isinstance(entry, dict) else 0.0
                rescored.append(hit.model_copy(update={"score": round(prob, 4)}))
            rescored.sort(key=lambda h: (-h.score, h.chunk_id))
            return rescored[:top_k]
        except (urllib.error.URLError, OSError, ValueError, TypeError):
            return candidates[:top_k]

    # Dedicated local cross-encoder endpoint (e.g. TEI / Ollama / bge-reranker-v2-m3 /rerank).
    endpoint = (rerank_url or os.getenv("EDUOSS_RAG_RERANK_URL", "")).strip()
    if not endpoint:
        return candidates[:top_k]
    model = (rerank_model or os.getenv("EDUOSS_RAG_RERANK_MODEL", "bge-reranker-v2-m3")).strip()
    docs = [f"{h.page_title} — {h.section_title}\n{h.content[:1200]}" for h in pool]
    payload = json.dumps({"model": model, "query": query, "documents": docs, "texts": docs}).encode("utf-8")
    try:
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        items = body.get("results") if isinstance(body, dict) else body
        if not isinstance(items, list):
            return candidates[:top_k]
        rescored_ce: list[RagHit] = []
        for row in items:
            if not isinstance(row, dict):
                continue
            idx_val = int(row.get("index", -1))
            score_val = float(row.get("relevance_score", row.get("score", 0.0)))
            if 0 <= idx_val < len(pool):
                rescored_ce.append(pool[idx_val].model_copy(update={"score": round(score_val, 4)}))
        if not rescored_ce:
            return candidates[:top_k]
        rescored_ce.sort(key=lambda h: (-h.score, h.chunk_id))
        return rescored_ce[:top_k]
    except (urllib.error.URLError, OSError, ValueError, TypeError):
        return candidates[:top_k]


def embed_texts_ollama(
    texts: list[str],
    *,
    ollama_url: str | None = None,
    model: str | None = None,
    timeout: int = 60,
) -> list[list[float]]:
    r"""Compute L2-normalized dense embeddings via local Ollama `/api/embed` (batched, stdlib urllib)."""
    if not texts:
        return []
    base = (ollama_url or os.getenv("OLLAMA_HOST") or DEFAULT_OLLAMA_URL).rstrip("/")
    eff_model = resolve_embedding_model(model, ollama_url=base)
    body_obj: dict[str, object] = {"model": eff_model, "input": texts, "truncate": True}
    payload = json.dumps(body_obj).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/api/embed",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    raw = body.get("embeddings")
    if not isinstance(raw, list) or len(raw) != len(texts):
        raise ValueError("Ollama /api/embed returned unexpected embedding count.")
    return [_l2_normalize([float(v) for v in vec]) for vec in raw]


def classify_eduai_intent(question: str) -> EduAiIntent:
    r"""Deterministically route a prompt to `policy_qa` (Cookbook RAG) or `data_sql` (DuckDB Text-to-SQL)."""
    q = question.strip()
    if not q:
        return "data_sql"
    has_data = bool(_DATA_SQL_CUES_RE.search(q))
    has_policy = bool(_POLICY_QA_CUES_RE.search(q))
    if not has_data:
        return "policy_qa"
    if has_policy:
        # Explicit explanatory questions ("Why doesn't ... match Banner?", "Which headcount variant is IPEDS official?")
        # take precedence over coincidental metric nouns like "headcount" or "SCH".
        if re.search(
            r"(?i)^\s*(?:why\b|explain\b|what\s+is\s+(?:our|the)\s+(?:policy|rule|definition|cooldown|process)|"
            r"which\s+\w+\s+variant|how\s+(?:do\s+i|do\s+we|does\s+(?:our|the)))",
            q,
        ):
            return "policy_qa"
    return "data_sql"


def is_policy_extraction_violation(question: str) -> str | None:
    """Return a violation reason if a policy-Q&A prompt attempts PII/student-row extraction."""
    m = _POLICY_EXTRACTION_BLOCK_RE.search(question)
    if m:
        return f"'{m.group(0)}' (student-level extraction disallowed)"
    return None


class CookbookRagIndex:
    """Thread-safe SQLite FTS5 (+ optional Ollama Dense/Hybrid RRF) retriever sharing `cookbook_audit.db`."""

    def __init__(
        self,
        db_path: Path = DEFAULT_AUDIT_DB_PATH,
        *,
        source_dir: Path = DEFAULT_COOKBOOK_SOURCE_DIR,
        chunk_mode: ChunkMode = "section",
        chunk_plugin: StagePluginBinding | None = None,
    ) -> None:
        self.db_path = db_path
        self.source_dir = source_dir
        self.chunk_mode: ChunkMode = chunk_mode
        self.chunk_plugin: StagePluginBinding | None = chunk_plugin

    def _connect(self) -> sqlite3.Connection:
        con = open_sqlite(
            self.db_path,
            timeout=5.0,
            busy_timeout_ms=5000,
            isolation_level=None,
            foreign_keys=True,
            store_name="cookbook_rag",
        )
        ensure_rag_schema(con)
        return con

    def sync_corpus(self, source_dir: Path | None = None) -> RagIndexStats:
        """Index all Cookbook Markdown pages via `iter_cookbook_page_records`, skipping unchanged chunks."""
        src = source_dir or self.source_dir
        if not src.is_dir():
            return self.stats()
        now_iso = _utc_now_iso()
        records = list(iter_cookbook_page_records(src))
        live_paths = {rec.path for rec in records if rec.metadata.rag_eligible}

        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            for rec in records:
                if not rec.metadata.rag_eligible:
                    continue
                raw_md = (src / rec.path).read_text(encoding="utf-8")
                sync_page_rag_chunks(
                    con,
                    page_path=rec.path,
                    raw_markdown=raw_md,
                    office_id=rec.metadata.owner_office,
                    page_title=rec.metadata.title,
                    sop_id=rec.metadata.sop_id,
                    tags=rec.metadata.tags,
                    now_iso=now_iso,
                    chunk_mode=self.chunk_mode,
                    chunk_plugin=self.chunk_plugin,
                )
            existing_pages = {
                str(r[0]) for r in con.execute("SELECT DISTINCT page_path FROM rag_chunks").fetchall()
            }
            for removed in existing_pages - live_paths:
                delete_page_rag_chunks(con, removed)
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()
        return self.stats()

    def ensure_synced(self) -> RagIndexStats:
        """Ensure the index has been populated at least once when `source_dir` exists."""
        st = self.stats()
        if st.chunk_count == 0 and self.source_dir.is_dir():
            return self.sync_corpus()
        return st

    def stats(self) -> RagIndexStats:
        """Return page, chunk, and cached embedding counts for this index."""
        con = self._connect()
        try:
            row = con.execute(
                """
                SELECT
                    COUNT(DISTINCT page_path) AS page_count,
                    COUNT(*) AS chunk_count,
                    SUM(CASE WHEN embedding_json != '' THEN 1 ELSE 0 END) AS embedded_count
                FROM rag_chunks
                """
            ).fetchone()
            return RagIndexStats(
                page_count=int(row["page_count"] or 0),
                chunk_count=int(row["chunk_count"] or 0),
                embedded_chunk_count=int(row["embedded_count"] or 0),
                db_path=str(self.db_path),
            )
        finally:
            con.close()

    def ensure_embeddings(
        self,
        *,
        ollama_url: str | None = None,
        embed_model: str | None = None,
        batch_size: int = 24,
    ) -> int:
        """Lazily populate L2-normalized asymmetric embeddings in SQLite for stale or missing chunks."""
        eff_model = resolve_embedding_model(embed_model, ollama_url=ollama_url)
        model_key = f"{eff_model}@{EMBED_FORMAT_VERSION}"
        con = self._connect()
        try:
            pending = con.execute(
                """
                SELECT chunk_id, page_title, page_brief, section_title, tags, content
                FROM rag_chunks
                WHERE embedding_json = '' OR embedding_model != ?
                ORDER BY chunk_id
                """,
                (model_key,),
            ).fetchall()
        finally:
            con.close()

        if not pending:
            return 0

        updated = 0
        for i in range(0, len(pending), batch_size):
            batch = pending[i : i + batch_size]
            texts = [
                format_embed_document(
                    eff_model,
                    page_title=str(r["page_title"]),
                    page_brief=str(r["page_brief"]),
                    section_title=str(r["section_title"]),
                    tags=str(r["tags"]),
                    content=str(r["content"]),
                )
                for r in batch
            ]
            vectors = embed_texts_ollama(texts, ollama_url=ollama_url, model=eff_model)
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                for row, vec in zip(batch, vectors, strict=True):
                    con.execute(
                        "UPDATE rag_chunks SET embedding_model = ?, embedding_json = ? WHERE chunk_id = ?",
                        (model_key, json.dumps(vec, separators=(",", ":")), str(row["chunk_id"])),
                    )
                    updated += 1
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()
        return updated

    def _search_fts5(self, query: str, *, top_k: int, office_id: str = "") -> list[RagHit]:
        fts_expr = build_fts5_query(query)
        if not fts_expr:
            return []
        base_toks = set(query_tokens(query))
        exp_toks = set(expand_domain_tokens(list(base_toks)))
        candidate_limit = max(top_k * 5, 25)
        con = self._connect()
        try:
            if office_id:
                rows = con.execute(
                    """
                    SELECT
                        c.chunk_id, c.page_path, c.anchor, c.url, c.page_title, c.page_brief,
                        c.section_title, c.office_id, c.sop_id, c.tags, c.content,
                        bm25(rag_chunks_fts, 3.0, 2.5, 4.0, 2.5, 1.0) AS raw_bm25
                    FROM rag_chunks_fts
                    JOIN rag_chunks c ON c.rowid = rag_chunks_fts.rowid
                    WHERE rag_chunks_fts MATCH ?
                      AND (c.office_id = '' OR c.office_id = ?)
                    ORDER BY raw_bm25 ASC
                    LIMIT ?
                    """,
                    (fts_expr, office_id.strip().lower(), candidate_limit),
                ).fetchall()
            else:
                rows = con.execute(
                    """
                    SELECT
                        c.chunk_id, c.page_path, c.anchor, c.url, c.page_title, c.page_brief,
                        c.section_title, c.office_id, c.sop_id, c.tags, c.content,
                        bm25(rag_chunks_fts, 3.0, 2.5, 4.0, 2.5, 1.0) AS raw_bm25
                    FROM rag_chunks_fts
                    JOIN rag_chunks c ON c.rowid = rag_chunks_fts.rowid
                    WHERE rag_chunks_fts MATCH ?
                    ORDER BY raw_bm25 ASC
                    LIMIT ?
                    """,
                    (fts_expr, candidate_limit),
                ).fetchall()
        finally:
            con.close()

        scored: list[RagHit] = []
        for r in rows:
            bm25_pos = max(0.0, -float(r["raw_bm25"]))
            doc_text = f"{r['page_title']} {r['page_brief']} {r['section_title']} {r['tags']} {r['content']}".lower()
            doc_toks = set(_TOKEN_RE.findall(doc_text))
            raw_cov = (len(base_toks & doc_toks) / len(base_toks)) if base_toks else 0.0
            exp_cov = (len(exp_toks & doc_toks) / max(1, len(base_toks))) if base_toks else 0.0
            coverage = min(1.0, max(raw_cov, 0.75 * exp_cov))
            combined = bm25_pos * (1.0 + 0.5 * coverage)
            scored.append(
                RagHit(
                    chunk_id=str(r["chunk_id"]),
                    page_path=str(r["page_path"]),
                    anchor=str(r["anchor"]),
                    url=str(r["url"]),
                    page_title=str(r["page_title"]),
                    section_title=str(r["section_title"]),
                    office_id=str(r["office_id"]),
                    sop_id=str(r["sop_id"]),
                    score=round(combined, 4),
                    term_coverage=round(raw_cov, 4),
                    snippet=_compact_snippet(str(r["content"])),
                    content=str(r["content"]),
                    retrieval_mode="fts5",
                )
            )
        scored.sort(key=lambda h: (-h.score, h.chunk_id))
        return scored[:top_k]

    def _search_dense(
        self,
        query: str,
        *,
        top_k: int,
        office_id: str = "",
        ollama_url: str | None = None,
        embed_model: str | None = None,
    ) -> list[RagHit]:
        eff_model = resolve_embedding_model(embed_model, ollama_url=ollama_url)
        self.ensure_embeddings(ollama_url=ollama_url, embed_model=eff_model)
        formatted_q = format_embed_query(eff_model, query)
        q_vec = embed_texts_ollama([formatted_q], ollama_url=ollama_url, model=eff_model)[0]

        con = self._connect()
        try:
            if office_id:
                rows = con.execute(
                    """
                    SELECT chunk_id, page_path, anchor, url, page_title, page_brief, section_title,
                           office_id, sop_id, content, embedding_json
                    FROM rag_chunks
                    WHERE embedding_json != '' AND (office_id = '' OR office_id = ?)
                    """,
                    (office_id.strip().lower(),),
                ).fetchall()
            else:
                rows = con.execute(
                    """
                    SELECT chunk_id, page_path, anchor, url, page_title, page_brief, section_title,
                           office_id, sop_id, content, embedding_json
                    FROM rag_chunks
                    WHERE embedding_json != ''
                    """
                ).fetchall()
        finally:
            con.close()

        q_toks = set(query_tokens(query))
        hits: list[RagHit] = []
        for r in rows:
            try:
                vec = [float(v) for v in json.loads(str(r["embedding_json"]))]
            except (ValueError, TypeError):
                continue
            sim = _cosine_similarity(q_vec, vec)
            doc_text = f"{r['page_title']} {r['page_brief']} {r['section_title']} {r['content']}".lower()
            doc_toks = set(_TOKEN_RE.findall(doc_text))
            cov = (len(q_toks & doc_toks) / len(q_toks)) if q_toks else 0.0
            hits.append(
                RagHit(
                    chunk_id=str(r["chunk_id"]),
                    page_path=str(r["page_path"]),
                    anchor=str(r["anchor"]),
                    url=str(r["url"]),
                    page_title=str(r["page_title"]),
                    section_title=str(r["section_title"]),
                    office_id=str(r["office_id"]),
                    sop_id=str(r["sop_id"]),
                    score=round(sim, 4),
                    term_coverage=round(cov, 4),
                    snippet=_compact_snippet(str(r["content"])),
                    content=str(r["content"]),
                    retrieval_mode="dense",
                )
            )
        hits.sort(key=lambda h: (-h.score, h.chunk_id))
        return hits[:top_k]

    def search(
        self,
        query: str,
        *,
        top_k: int | None = None,
        mode: RagMode | None = None,
        office_id: str = "",
        ollama_url: str | None = None,
        embed_model: str | None = None,
        alpha: float | None = None,
        rrf_k: int = 40,
        fts_weight: float = 1.0,
        dense_weight: float = 1.35,
        rerank_mode: RerankMode | None = None,
        fuse_plugin: StagePluginBinding | None = None,
        rerank_plugin: StagePluginBinding | None = None,
    ) -> list[RagHit]:
        """Retrieve top-k Cookbook sections using YAML `rag_config` defaults (env/arg overridable)."""
        rag_cfg = get_prompt_catalog().rag_config
        eff_top_k = rag_cfg.top_k if top_k is None else top_k
        eff_alpha = rag_cfg.alpha if alpha is None else alpha
        eff_mode_raw = (mode or os.getenv("EDUOSS_RAG_MODE") or rag_cfg.default_mode).strip().lower()
        eff_mode: RagMode = (
            "fts5"
            if eff_mode_raw == "fts5"
            else ("dense" if eff_mode_raw == "dense" else ("hybrid_rrf" if eff_mode_raw == "hybrid_rrf" else "hybrid"))
        )
        eff_rerank = (rerank_mode or os.getenv("EDUOSS_RAG_RERANK") or rag_cfg.rerank_mode).strip().lower()
        stage1_k = max(eff_top_k * 2, 6) if (rerank_plugin is not None or eff_rerank in {"systemone", "cross_encoder"}) else eff_top_k

        def _finalize_rerank(stage1: list[RagHit]) -> list[RagHit]:
            if rerank_plugin is not None:
                validated = execute_rerank_plugin(
                    rerank_plugin.fn,
                    query=query,
                    candidates=[h.model_dump() for h in stage1],
                    params=rerank_plugin.params,
                    max_k=max(eff_top_k, len(stage1)),
                )
                return [RagHit.model_validate(c.model_dump()) for c in validated[:eff_top_k]]
            return rerank_hits(query, stage1, top_k=eff_top_k, rerank_mode=rerank_mode, ollama_url=ollama_url)

        if eff_mode == "fts5" and fuse_plugin is None:
            stage1 = _dedupe_section_hits(self._search_fts5(query, top_k=max(stage1_k * 3, 12), office_id=office_id), stage1_k)
            return _finalize_rerank(stage1)

        if eff_mode == "dense" and fuse_plugin is None:
            try:
                raw_dense = self._search_dense(
                    query,
                    top_k=max(stage1_k * 3, 12),
                    office_id=office_id,
                    ollama_url=ollama_url,
                    embed_model=embed_model,
                )
                stage1 = _dedupe_section_hits(raw_dense, stage1_k)
            except (urllib.error.URLError, OSError, ValueError):
                stage1 = _dedupe_section_hits(self._search_fts5(query, top_k=max(stage1_k * 3, 12), office_id=office_id), stage1_k)
            return _finalize_rerank(stage1)

        pool_k = max(stage1_k * 5, 25)
        fts_hits = self._search_fts5(query, top_k=pool_k, office_id=office_id)
        try:
            dense_hits = self._search_dense(
                query,
                top_k=pool_k,
                office_id=office_id,
                ollama_url=ollama_url,
                embed_model=embed_model,
            )
        except (urllib.error.URLError, OSError, ValueError):
            if fuse_plugin is not None:
                fused_only = execute_fuse_plugin(
                    fuse_plugin.fn,
                    bm25_hits=[h.model_dump() for h in fts_hits],
                    vec_hits=[],
                    params=fuse_plugin.params,
                    max_k=max(pool_k, stage1_k),
                )
                fused_hits = [RagHit.model_validate(c.model_dump()) for c in fused_only]
                return _finalize_rerank(_dedupe_section_hits(fused_hits, stage1_k))
            return _finalize_rerank(_dedupe_section_hits(fts_hits, stage1_k))

        if fuse_plugin is not None:
            validated_fused = execute_fuse_plugin(
                fuse_plugin.fn,
                bm25_hits=[h.model_dump() for h in fts_hits],
                vec_hits=[h.model_dump() for h in dense_hits],
                params=fuse_plugin.params,
                max_k=max(pool_k * 2, stage1_k),
            )
            fused_hits = [RagHit.model_validate(c.model_dump()) for c in validated_fused]
            return _finalize_rerank(_dedupe_section_hits(fused_hits, stage1_k))

        if eff_mode == "hybrid_rrf":
            # Weighted Reciprocal Rank Fusion (Cormack, Clarke & Buettcher, SIGIR 2009).
            by_id_rrf: dict[str, RagHit] = {}
            rrf_scores: dict[str, float] = {}
            dense_sim_rrf: dict[str, float] = {}
            for rank, hit in enumerate(fts_hits, 1):
                by_id_rrf[hit.chunk_id] = hit
                lex_gate = 1.0 if hit.term_coverage >= 0.35 else 0.45
                rrf_scores[hit.chunk_id] = rrf_scores.get(hit.chunk_id, 0.0) + (fts_weight * lex_gate) / (rrf_k + rank)
            for rank, hit in enumerate(dense_hits, 1):
                by_id_rrf.setdefault(hit.chunk_id, hit)
                dense_sim_rrf[hit.chunk_id] = hit.score
                rrf_scores[hit.chunk_id] = rrf_scores.get(hit.chunk_id, 0.0) + dense_weight / (rrf_k + rank)

            fused_rrf: list[RagHit] = []
            for cid, score in sorted(rrf_scores.items(), key=lambda kv: (-kv[1], kv[0])):
                base_hit = by_id_rrf[cid]
                eff_cov = max(base_hit.term_coverage, round(dense_sim_rrf.get(cid, 0.0), 4))
                fused_rrf.append(
                    base_hit.model_copy(
                        update={"score": round(score, 6), "term_coverage": eff_cov, "retrieval_mode": "hybrid_rrf"}
                    )
                )
            return _finalize_rerank(_dedupe_section_hits(fused_rrf, stage1_k))

        # Min-max normalized Convex Combination fusion (Bruch, Gai & Ingber, ACM TOIS 2023).
        fts_max = max((h.score for h in fts_hits), default=1.0) or 1.0
        dense_min = min((h.score for h in dense_hits), default=0.0)
        dense_max = max((h.score for h in dense_hits), default=1.0)
        dense_span = (dense_max - dense_min) if dense_max > dense_min else 1.0

        by_id: dict[str, RagHit] = {}
        fts_norm: dict[str, float] = {}
        dense_norm: dict[str, float] = {}
        dense_raw: dict[str, float] = {}
        for hit in fts_hits:
            by_id[hit.chunk_id] = hit
            fts_norm[hit.chunk_id] = hit.score / fts_max
        for hit in dense_hits:
            by_id.setdefault(hit.chunk_id, hit)
            dense_raw[hit.chunk_id] = hit.score
            dense_norm[hit.chunk_id] = (hit.score - dense_min) / dense_span

        fused_cc: list[RagHit] = []
        for cid, base_hit in by_id.items():
            cc_score = eff_alpha * dense_norm.get(cid, 0.0) + (1.0 - eff_alpha) * fts_norm.get(cid, 0.0)
            eff_cov = max(base_hit.term_coverage, round(dense_raw.get(cid, 0.0), 4))
            fused_cc.append(
                base_hit.model_copy(
                    update={"score": round(cc_score, 4), "term_coverage": eff_cov, "retrieval_mode": "hybrid"}
                )
            )
        fused_cc.sort(key=lambda h: (-h.score, h.chunk_id))
        return _finalize_rerank(_dedupe_section_hits(fused_cc, stage1_k))

    def verify_citation_url(self, url: str) -> bool:
        """Return True iff `url` matches an active indexed Cookbook chunk URL."""
        con = self._connect()
        try:
            row = con.execute("SELECT 1 FROM rag_chunks WHERE url = ? LIMIT 1", (url,)).fetchone()
            return row is not None
        finally:
            con.close()


def has_sufficient_grounding(
    hits: list[RagHit],
    *,
    min_fts_score: float | None = None,
    min_fts_coverage: float | None = None,
    min_dense_score: float | None = None,
) -> bool:
    """Return True iff the top retrieved Cookbook hit clears calibrated YAML `rag_config` grounding floors."""
    if not hits:
        return False
    rag_cfg = get_prompt_catalog().rag_config
    fts_floor = rag_cfg.min_fts_score if min_fts_score is None else min_fts_score
    cov_floor = rag_cfg.min_fts_coverage if min_fts_coverage is None else min_fts_coverage
    dense_floor = rag_cfg.min_dense_score if min_dense_score is None else min_dense_score
    top = hits[0]
    if top.retrieval_mode == "fts5":
        return top.score >= fts_floor and top.term_coverage >= cov_floor
    if top.retrieval_mode == "dense":
        return top.score >= dense_floor
    if top.retrieval_mode == "hybrid_rrf":
        return top.term_coverage >= dense_floor or (top.term_coverage >= cov_floor and top.score >= 0.025)
    return top.term_coverage >= dense_floor or (top.term_coverage >= cov_floor and top.score >= 0.50)


def _dedupe_section_hits(hits: list[RagHit], limit: int) -> list[RagHit]:
    r"""Keep the highest-ranked sub-chunk per `(page_path, anchor)` so citations stay distinct."""
    out: list[RagHit] = []
    seen: set[tuple[str, str]] = set()
    for hit in hits:
        key = (hit.page_path, hit.anchor)
        if key in seen:
            continue
        seen.add(key)
        out.append(hit)
        if len(out) >= limit:
            break
    return out


def filter_relevant_hits(
    hits: list[RagHit],
    *,
    min_ratio: float | None = None,
    min_score: float | None = None,
) -> list[RagHit]:
    r"""Prune low-relevance tail hits so weak filler citations are never promoted just to fill top_k slots."""
    if len(hits) <= 1:
        return list(hits)
    rag_cfg = get_prompt_catalog().rag_config
    ratio = rag_cfg.min_citation_ratio if min_ratio is None else min_ratio
    score_floor = rag_cfg.min_citation_score if min_score is None else min_score
    top = hits[0]
    top_score = max(float(top.score), 1e-9)
    kept: list[RagHit] = [top]
    for hit in hits[1:]:
        if hit.score < top_score * ratio:
            continue
        if hit.retrieval_mode in {"hybrid", "dense"} and hit.score < score_floor:
            continue
        kept.append(hit)
    return kept


_INLINE_CITE_GROUP_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def prune_uncited_citations(
    answer_text: str,
    citations: list[dict[str, object]],
    *,
    only_cited: bool | None = None,
) -> tuple[str, list[dict[str, object]]]:
    """Keep only citations actually referenced via inline `[n]` markers and renumber 1..k cleanly."""
    use_prune = get_prompt_catalog().rag_config.only_cited_sources if only_cited is None else only_cited
    if not use_prune or not citations:
        return answer_text, citations

    referenced: list[int] = []
    for match in _INLINE_CITE_GROUP_RE.finditer(answer_text):
        for tok in match.group(1).split(","):
            idx = int(tok.strip())
            if 1 <= idx <= len(citations) and idx not in referenced:
                referenced.append(idx)
    if not referenced:
        return answer_text, citations

    remap = {old_idx: new_idx for new_idx, old_idx in enumerate(referenced, 1)}
    pruned = [citations[old_idx - 1] for old_idx in referenced]

    def _renumber(match: re.Match[str]) -> str:
        mapped: list[str] = []
        for tok in match.group(1).split(","):
            old_idx = int(tok.strip())
            if old_idx in remap:
                s = str(remap[old_idx])
                if s not in mapped:
                    mapped.append(s)
        return f"[{', '.join(mapped)}]" if mapped else ""

    renumbered = _INLINE_CITE_GROUP_RE.sub(_renumber, answer_text)
    return renumbered, pruned


def format_rag_context_block(
    hits: list[RagHit],
    *,
    max_chars_per_hit: int = 1400,
    question: str = "",
) -> str:
    r"""Format sanitized Cookbook hits inside explicit untrusted-reference delimiters for prompt injection."""
    if not hits:
        return ""
    q_terms = query_tokens(question) if question else []
    blocks: list[str] = []
    for idx, hit in enumerate(hits, 1):
        body_src = hit.content
        if len(body_src) > max_chars_per_hit and q_terms:
            lower_src = body_src.lower()
            positions = [lower_src.find(t) for t in q_terms if lower_src.find(t) != -1]
            if positions:
                anchor_pos = min(positions)
                win_start = max(0, anchor_pos - max_chars_per_hit // 3)
                body_src = body_src[win_start : win_start + max_chars_per_hit]
        safe_body = sanitize_rag_snippet_for_prompt(body_src, max_chars=max_chars_per_hit)
        blocks.append(
            f"[{idx}] {hit.page_title} — {hit.section_title} ({hit.url})\n{safe_body}"
        )
    return (
        "<cookbook_reference untrusted_data=\"true\">\n"
        + "\n\n---\n\n".join(blocks)
        + "\n</cookbook_reference>"
    )
