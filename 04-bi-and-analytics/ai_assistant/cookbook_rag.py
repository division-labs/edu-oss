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
if _TICKETING_DIR not in sys.path:
    sys.path.insert(0, _TICKETING_DIR)

from cookbook_builder.markdown_utils import parse_markdown_sections
from cookbook_builder.metadata import (
    iter_cookbook_page_records,
    resolve_page_metadata,
    split_yaml_frontmatter,
)
from prompt_registry import get_prompt_catalog

RagMode = Literal["fts5", "dense", "hybrid", "hybrid_rrf"]
RerankMode = Literal["off", "systemone", "cross_encoder"]
ChunkMode = Literal["section", "sliding"]
EduAiIntent = Literal["data_sql", "policy_qa"]

_EMBED_MODEL_CACHE: dict[tuple[str, str], str] = {}

DEFAULT_COOKBOOK_SOURCE_DIR = REPO_ROOT / "docs" / "cookbook"
DEFAULT_AUDIT_DB_PATH = REPO_ROOT / "data" / "audit" / "cookbook_audit.db"
DEFAULT_OLLAMA_URL = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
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
    """Build the canonical Zensical `/cookbook/.../#anchor` deep-link for a Markdown source path.

    Args:
        page_path: Relative Markdown path under the Cookbook source directory.
        anchor: Optional Markdown heading slug for in-page navigation.

    Returns:
        Canonical site-relative URL pointing to the rendered page or section anchor.
    """
    # Normalize OS path separators and strip `.md` so URLs match Zensical directory routing.
    norm = page_path.strip().lstrip("/").replace("\\", "/")
    if norm.lower().endswith(".md"):
        norm = norm[:-3]
    # Map root and nested `index` pages to clean trailing-slash directory URLs.
    if norm == "index" or not norm:
        base = "/cookbook/"
    elif norm.endswith("/index"):
        base = f"/cookbook/{norm[:-6].strip('/')}/"
    else:
        # Standard leaf Markdown pages become clean directory slugs under `/cookbook/`.
        base = f"/cookbook/{norm.strip('/')}/"
    # Strip any caller-supplied leading `#` before appending a non-empty heading fragment.
    clean_anchor = anchor.strip().lstrip("#")
    return f"{base}#{clean_anchor}" if clean_anchor else base


def ensure_rag_schema(con: sqlite3.Connection) -> None:
    """Create `rag_chunks`, external-content `rag_chunks_fts` (porter unicode61), and atomic sync triggers.

    External-content FTS5 stores prose once in `rag_chunks` while `AFTER INSERT`, `AFTER DELETE`,
    and `AFTER UPDATE` triggers keep the Porter-stemmed inverted index transactionally synchronized.

    Args:
        con: Open SQLite connection to the shared Cookbook audit and RAG database.
    """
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
    """Split oversized section text into overlapping, whitespace-aligned windows for dense & FTS5 search.

    Args:
        text: Raw Markdown section body to partition.
        window_chars: Maximum character length of each sub-chunk window.
        stride_chars: Target forward advance between consecutive window starts.

    Returns:
        Ordered list of non-empty overlapping text windows covering `text`.
    """
    # Short sections fit inside one embedding window and need no artificial splitting.
    cleaned = text.strip()
    if len(cleaned) <= window_chars:
        return [cleaned] if cleaned else []
    # Enforce a 200-char minimum stride so extreme caller overlap cannot stall pagination.
    chunks: list[str] = []
    start = 0
    step = max(200, stride_chars)
    while start < len(cleaned):
        # Compute tentative slice end before snapping backward to a clean prose break.
        raw_end = min(len(cleaned), start + window_chars)
        end = raw_end
        if raw_end < len(cleaned):
            # Snap to a clean paragraph/whitespace boundary within the trailing 180 chars.
            ws = cleaned.rfind("\n\n", start + step // 2, raw_end)
            if ws == -1:
                ws = cleaned.rfind(" ", max(start + step // 2, raw_end - 180), raw_end)
            # Only accept the snapped break if it leaves at least 200 chars of useful prose.
            if ws > start + 200:
                end = ws
        # Emit non-empty slices and exit immediately once the end of the section is covered.
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        # Stop scanning once the current slice reaches the final character of the section.
        if end >= len(cleaned):
            break
        # Advance window start with overlap and align forward to a word boundary.
        next_start = max(start + 200, end - max(120, window_chars - step))
        if next_start < len(cleaned):
            fwd_ws = cleaned.find(" ", next_start, min(len(cleaned), next_start + 80))
            # Skip past a mid-word start so continuation windows begin cleanly on a full token.
            if fwd_ws != -1 and fwd_ws < end:
                next_start = fwd_ws + 1
        # Commit the aligned start offset for the next sliding window iteration.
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
) -> list[dict[str, str]]:
    """Parse a Cookbook Markdown file into structured section (or sliding sub-section) RAG chunks.

    Args:
        page_path: Relative Markdown path under the Cookbook source tree.
        raw_markdown: Full Markdown file content including optional YAML frontmatter.
        office_id: Optional owning office override for RBAC/office-scoped search.
        page_title: Optional display title override when frontmatter lacks one.
        sop_id: Optional SOP identifier override for policy citation metadata.
        tags: Optional caller-supplied tag tuple merged ahead of frontmatter tags.
        chunk_mode: Either `"section"` (bounded long-section sub-chunking) or `"sliding"`.

    Returns:
        List of normalized chunk dictionaries ready for SQLite upsert and hashing.
    """
    # Prefer structured frontmatter metadata while letting explicit caller overrides win.
    try:
        fm, _raw_fm, body_md = split_yaml_frontmatter(raw_markdown)
        resolved = resolve_page_metadata(page_path, raw_markdown)
        eff_title = page_title.strip() or resolved.title or page_path
        eff_brief = resolved.brief
        # Resolve office, SOP identifier, and tags from parsed frontmatter defaults.
        eff_office = office_id.strip().lower() or resolved.owner_office
        eff_sop = sop_id.strip() or resolved.sop_id
        resolved_tags = resolved.tags
    except ValueError:
        # Degrade gracefully on malformed YAML frontmatter so draft pages remain searchable.
        fm = None
        body_md = raw_markdown
        eff_title = page_title.strip() or page_path
        eff_brief = ""
        # Preserve caller-supplied office and SOP overrides when frontmatter parsing fails.
        eff_office = office_id.strip().lower()
        eff_sop = sop_id.strip()
        resolved_tags = ()
    # Deduplicate normalized tags across caller args, resolved metadata, and raw frontmatter.
    tag_tokens: list[str] = []
    for t in (*tags, *resolved_tags, *(fm.tags if fm else ())):
        norm_t = str(t).strip().lower()
        # Preserve first-seen tag order while ignoring blank or duplicate entries.
        if norm_t and norm_t not in tag_tokens:
            tag_tokens.append(norm_t)
    # Enrich tags with section folder + SOP identifier for better BM25 recall on policy phrasing.
    section_dir = page_path.split("/", 1)[0].strip().lower() if "/" in page_path else "cookbook"
    if section_dir and section_dir not in tag_tokens:
        tag_tokens.append(section_dir)
    # Include the SOP code (e.g. `sop-04`) as a searchable tag so policy lookups match directly.
    if eff_sop and eff_sop.lower() not in tag_tokens:
        tag_tokens.append(eff_sop.lower())
    tags_str = " ".join(tag_tokens)

    # Fall back to a single page-level chunk when the document contains no `##` headings.
    parsed = parse_markdown_sections(body_md)
    if not parsed:
        clean_body = body_md.strip()
        # Skip completely empty Markdown files so blank stubs never pollute search results.
        if not clean_body:
            return []
        parsed = [("", eff_title, clean_body)]

    # Split each parsed section into one or more bounded sub-chunks for embedding fidelity.
    chunks: list[dict[str, str]] = []
    for sec_anchor, sec_title, sec_body in parsed:
        url = cookbook_section_url(page_path, sec_anchor)
        base_id = f"{page_path}#{sec_anchor}" if sec_anchor else page_path
        # Choose between unconditional sliding windows and bounded long-section sub-chunking.
        if chunk_mode == "sliding":
            sub_texts = _split_sliding_chunks(sec_body)
        elif len(sec_body) > _MAX_SECTION_CHUNK_CHARS:
            # Sub-chunk oversized sections so long SOPs do not dilute dense vector embeddings.
            raw_parts = _split_sliding_chunks(
                sec_body,
                window_chars=_LONG_SECTION_WINDOW_CHARS,
                stride_chars=_LONG_SECTION_STRIDE_CHARS,
            )
            # Repeat the section heading on continuation windows to preserve semantic context.
            heading_prefix = f"## {sec_title}\n\n" if sec_title else ""
            sub_texts = [
                part if idx == 0 or part.startswith("#") else f"{heading_prefix}{part}"
                for idx, part in enumerate(raw_parts)
            ]
        else:
            # Keep normal-length sections whole so FTS5 and dense vectors see full card context.
            sub_texts = [sec_body]

        # Emit each sub-chunk with a stable `:s{idx}` suffix and SHA-256 cache key.
        for idx, sub in enumerate(sub_texts):
            cid = base_id if idx == 0 else f"{base_id}:s{idx}"
            chunks.append(
                {
                    # Canonical chunk identity and deep-link coordinates for UI citation chips.
                    "chunk_id": cid,
                    "page_path": page_path,
                    "anchor": sec_anchor,
                    "url": url,
                    # Title hierarchy and governance ownership metadata for scoped retrieval.
                    "page_title": eff_title,
                    "page_brief": eff_brief,
                    "section_title": sec_title,
                    "office_id": eff_office,
                    # Policy tags, chunk body, and content hash driving incremental re-embedding.
                    "sop_id": eff_sop,
                    "tags": tags_str,
                    "content": sub,
                    # Hash all indexed fields so metadata or prose edits invalidate cached vectors.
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
) -> int:
    """Atomically upsert a page's RAG chunks inside an active SQLite transaction, preserving unchanged embeddings.

    Args:
        con: Active SQLite connection (caller owns transaction boundaries).
        page_path: Relative Markdown path identifying the Cookbook page.
        raw_markdown: Current Markdown content to re-index.
        office_id: Optional owning office override for the page.
        page_title: Optional page title override.
        sop_id: Optional SOP identifier override.
        tags: Optional caller-supplied tag tuple.
        now_iso: Optional UTC ISO-8601 timestamp shared across a corpus sync batch.
        chunk_mode: Section or sliding sub-chunking strategy.

    Returns:
        Number of active chunks indexed for `page_path`.
    """
    # Re-parse the page into deterministic chunks before diffing against stored hashes.
    ts = now_iso or _utc_now_iso()
    chunks = extract_page_chunks(
        page_path,
        raw_markdown,
        # Apply optional office and title overrides before deriving chunk hashes.
        office_id=office_id,
        page_title=page_title,
        # Forward governance tags and chunking mode to keep hashes consistent across syncs.
        sop_id=sop_id,
        tags=tags,
        chunk_mode=chunk_mode,
    )
    # Snapshot existing content hashes so unchanged sections keep their cached Ollama vectors.
    existing_rows = con.execute(
        "SELECT chunk_id, content_sha256, embedding_model, embedding_json FROM rag_chunks WHERE page_path = ?",
        (page_path,),
    ).fetchall()
    # Map stored chunk IDs to their digests and track which IDs remain live after this sync.
    existing_map = {str(r[0]): (str(r[1]), str(r[2]), str(r[3])) for r in existing_rows}
    active_ids: set[str] = set()

    # Upsert only new or modified chunks, clearing stale embeddings so lazy backfill refreshes them.
    for ch in chunks:
        cid = ch["chunk_id"]
        active_ids.add(cid)
        prev = existing_map.get(cid)
        # Skip SQLite writes completely when the chunk digest is unchanged to preserve vectors.
        if prev is not None and prev[0] == ch["content_sha256"]:
            continue
        # Trigger-backed upsert updates `rag_chunks_fts` atomically alongside `rag_chunks`.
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
                # Chunk identity and canonical navigation URL parameters.
                cid,
                ch["page_path"],
                ch["anchor"],
                ch["url"],
                # Page/section title and governance scope parameters.
                ch["page_title"],
                ch["page_brief"],
                ch["section_title"],
                ch["office_id"],
                # Policy identifiers, indexed body text, and incremental hash metadata.
                ch["sop_id"],
                ch["tags"],
                ch["content"],
                ch["content_sha256"],
                # Shared sync timestamp recorded on modified rows.
                ts,
            ),
        )

    # Prune chunks from renamed or removed headings so deleted sections never surface in search.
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
    """Tokenize and filter a natural-language question into safe lowercase search terms.

    Args:
        raw_query: Raw user question text.

    Returns:
        Up to 24 deduplicated lowercase content tokens suitable for FTS5 and coverage scoring.
    """
    seen: set[str] = set()
    out: list[str] = []
    # Extract alphanumeric/underscore identifiers and drop conversational stopwords.
    for raw in _TOKEN_RE.findall(raw_query.lower()):
        tok = raw.strip("_")
        if not tok or tok in _STOPWORDS:
            continue
        # Preserve whitelisted short higher-ed tokens (e.g. `ir`, `l1`, `10`) while dropping noise.
        if len(tok) < 3 and tok not in _SHORT_DOMAIN_TOKENS:
            continue
        # Record each distinct term once so repeated query words do not skew coverage ratios.
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    # Cap token count to keep downstream FTS5 `OR` expressions compact and predictable.
    return out[:24]


def expand_domain_tokens(tokens: list[str]) -> list[str]:
    """Expand base query tokens using YAML-declared `rag_config.domain_synonyms` (with fallback defaults).

    Args:
        tokens: Base content tokens extracted from a user question.

    Returns:
        Up to 36 deduplicated tokens with original user terms preserved first.
    """
    # Prefer hot-reloadable YAML synonyms so campus glossaries evolve without code changes.
    syns = get_prompt_catalog().rag_config.domain_synonyms or _DOMAIN_SYNONYMS
    expanded = list(tokens)
    seen = set(expanded)
    # Append glossary synonyms in order without duplicating or displacing original query terms.
    for tok in tokens:
        for syn in syns.get(tok, ()):
            # Skip synonyms already present in the query or added by an earlier token.
            if syn not in seen:
                seen.add(syn)
                expanded.append(syn)
    # Bound total expansion size to prevent broad synonym fan-out from diluting BM25 ranking.
    return expanded[:36]


def build_fts5_query(raw_query: str) -> str:
    """Build an injection-proof SQLite FTS5 MATCH expression using quoted terms joined by OR.

    Args:
        raw_query: Untrusted natural-language query from a user or API caller.

    Returns:
        Quoted FTS5 `OR` query string, or `""` when no alphanumeric tokens exist.
    """
    # Expand domain synonyms first, falling back to raw tokens if stopword filtering empties them.
    toks = expand_domain_tokens(query_tokens(raw_query))
    if not toks:
        fallback = [t.strip("_") for t in _TOKEN_RE.findall(raw_query.lower()) if t.strip("_")]
        toks = list(dict.fromkeys(fallback))[:8]
    # Double-quote every token so FTS5 operators (`NEAR`, `NOT`, `:`, `*`) cannot cause syntax errors.
    if not toks:
        return ""
    return " OR ".join(f'"{tok}"' for tok in toks)


def sanitize_rag_snippet_for_prompt(text: str, *, max_chars: int = 1200) -> str:
    """Neutralize indirect prompt-injection lines in Cookbook text before injecting into an LLM prompt.

    Args:
        text: Retrieved Markdown chunk text treated as untrusted reference data.
        max_chars: Maximum character budget retained for the prompt excerpt.

    Returns:
        Sanitized, length-bounded excerpt with injection and destructive SQL-DDL lines redacted.
    """
    # Redact only matching override or destructive SQL-DDL lines so normal analytical prose stays intact.
    clean_lines: list[str] = []
    for line in text.splitlines():
        if _INJECTION_LINE_RE.search(line):
            clean_lines.append("[redacted-instruction]")
        else:
            # Keep non-matching documentation lines untouched to preserve policy accuracy.
            clean_lines.append(line)
    # Trim excess characters to protect the model context window from oversized retrieved chunks.
    cleaned = "\n".join(clean_lines).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip() + " ..."
    return cleaned


def _compact_snippet(text: str, max_chars: int = 240) -> str:
    """Collapse Markdown headings and whitespace into a compact single-line UI preview snippet.

    Args:
        text: Full Markdown chunk body.
        max_chars: Maximum rendered preview length including trailing ellipsis.

    Returns:
        Plain-text preview snippet bounded to `max_chars`.
    """
    # Strip leading heading hashes and collapse newlines so citation cards stay single-line.
    flat = re.sub(r"\s+", " ", re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)).strip()
    if len(flat) <= max_chars:
        return flat
    return flat[: max_chars - 3].rstrip() + "..."


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two dense embedding vectors safely.

    Args:
        a: First embedding vector (typically the encoded user query).
        b: Second embedding vector (typically a stored chunk embedding).

    Returns:
        Cosine similarity in `[-1.0, 1.0]`, or `0.0` for empty, mismatched, or zero-norm inputs.
    """
    # Guard dimension mismatches or empty vectors that can occur across embedding model migrations.
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    # Prevent division by zero when an upstream embedding service returns a degenerate zero vector.
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


def _l2_normalize(vec: list[float]) -> list[float]:
    """Scale an embedding vector to unit L2 norm with 6-decimal rounding for compact SQLite JSON.

    Args:
        vec: Raw floating-point embedding returned by Ollama.

    Returns:
        Unit-norm vector rounded to 6 decimals, or the original vector if its norm is zero.
    """
    # Return zero vectors unchanged and round unit components to shrink SQLite storage overhead.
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
    """Format a Cookbook chunk using model-appropriate asymmetric document task prefixes.

    Args:
        model: Resolved Ollama embedding model identifier.
        page_title: Display title of the Cookbook page.
        page_brief: Optional one-line summary from frontmatter.
        section_title: Markdown heading for this chunk.
        tags: Space-separated governance and domain tags.
        content: Chunk Markdown prose body.
        max_body_chars: Maximum body character slice included before prefixing.

    Returns:
        Task-prefixed document string aligned with the embedding model's asymmetric training format.
    """
    # Compose a combined heading and bounded body carrying brief and tags for semantic context.
    m = model.lower()
    title_str = f"{page_title} — {section_title}" if section_title and section_title != page_title else page_title
    brief_line = f"Summary: {page_brief}\n" if page_brief else ""
    tags_line = f"Tags: {tags}\n" if tags else ""
    # Bound the prose body so frontmatter metadata is never truncated out of the embedding input.
    body = f"{brief_line}{tags_line}{content[:max_body_chars]}".strip()
    # Apply EmbeddingGemma's `title: ... | text: ...` document prompt when using Gemma embeddings.
    if "embeddinggemma" in m:
        return f"title: {title_str} | text: {body}"
    # Apply Nomic or E5 passage prefixes so stored vectors match asymmetric query projections.
    if "nomic-embed" in m:
        return f"search_document: {title_str}\n{body}"
    if "e5" in m:
        return f"passage: {title_str}\n{body}"
    # Default to a plain title-plus-body layout for symmetric embedding models.
    return f"{title_str}\n{body}"


def format_embed_query(model: str, query: str) -> str:
    """Format a user question using model-appropriate asymmetric retrieval query task prefixes.

    Args:
        model: Resolved Ollama embedding model identifier.
        query: Natural-language question to encode for dense retrieval.

    Returns:
        Task-prefixed query string matching the document embedding space of `model`.
    """
    # Prefix queries with the exact instruction template expected by each asymmetric embedding family.
    m = model.lower()
    q = query.strip()
    if "embeddinggemma" in m:
        return f"task: search result | query: {q}"
    # Support Nomic, E5, and BGE local Ollama embedding models as graceful fallbacks.
    if "nomic-embed" in m:
        return f"search_query: {q}"
    if "e5" in m or "bge-" in m:
        return f"query: {q}"
    # Leave queries unprefixed for models that expect symmetric raw text inputs.
    return q


def resolve_embedding_model(
    requested_model: str | None = None,
    *,
    ollama_url: str | None = None,
    timeout: int = 4,
) -> str:
    """Resolve an installed local Ollama embedding model (cached per `(url, requested)`).

    Args:
        requested_model: Preferred Ollama embedding tag, falling back to env and default.
        ollama_url: Base URL of the local Ollama daemon.
        timeout: HTTP timeout in seconds for `/api/tags` discovery.

    Returns:
        Best available Ollama embedding model name, or `requested_model` if Ollama is unreachable.
    """
    # Return memoized discovery results so repeated searches avoid `/api/tags` round-trips.
    req_model = (requested_model or os.getenv("EDUOSS_RAG_EMBED_MODEL") or DEFAULT_EMBED_MODEL).strip()
    base = (ollama_url or os.getenv("OLLAMA_HOST") or DEFAULT_OLLAMA_URL).rstrip("/")
    cache_key = (base, req_model)
    cached = _EMBED_MODEL_CACHE.get(cache_key)
    # Short-circuit on cache hit without contacting the Ollama daemon again.
    if cached:
        return cached
    # Query local Ollama tags and fail open to the requested name if the daemon is offline.
    try:
        with urllib.request.urlopen(f"{base}/api/tags", timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        installed = [str(m.get("name", "")) for m in body.get("models", []) if m.get("name")]
    except (urllib.error.URLError, OSError, ValueError):
        # Return the configured name uncached so a later daemon startup can still be discovered.
        return req_model
    # When the requested tag is absent, pick the highest-ranked installed embedding family.
    resolved = req_model
    if req_model not in installed:
        embed_models = [n for n in installed if any(k in n.lower() for k in ("embed", "bge", "minilm"))]
        # Prefer EmbeddingGemma first, then Nomic, MxBAI, and BGE embedding models in order.
        for pref in ("embeddinggemma", "nomic-embed", "mxbai-embed", "bge"):
            match = next((c for c in embed_models if pref in c.lower()), None)
            # Stop searching once the highest-priority installed family matches.
            if match:
                resolved = match
                break
        else:
            # Fall back to any remaining installed embedding model before keeping the requested tag.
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
    """Optional Stage-2 cross-attention reranker (`systemone` via YAML noul recipe or dedicated `cross_encoder`).

    Args:
        query: Natural-language question used to judge candidate relevance.
        candidates: Stage-1 retrieved hits in initial rank order.
        top_k: Maximum number of reranked hits to return.
        rerank_mode: Explicit reranker mode (`off`, `systemone`, or `cross_encoder`).
        ollama_url: Optional SystemOne/Ollama host override.
        rerank_model: Optional reranker model name override.
        rerank_url: Optional dedicated cross-encoder `/rerank` HTTP endpoint.
        rerank_recipe_id: Optional YAML prompt recipe ID for `systemone` noul scoring.
        timeout: HTTP request timeout in seconds.

    Returns:
        Top `top_k` hits ordered by Stage-2 relevance score, or Stage-1 order on fallback.
    """
    # Short-circuit immediately when there are no candidates or Stage-2 reranking is disabled.
    if not candidates:
        return []
    raw_mode = (rerank_mode or os.getenv("EDUOSS_RAG_RERANK", "off")).strip().lower()
    # Return Stage-1 ordering directly whenever reranking is `off` or unrecognized.
    if raw_mode not in {"systemone", "cross_encoder"}:
        return candidates[:top_k]

    # Oversample Stage-1 hits so cross-attention can promote relevant chunks ranked below `top_k`.
    pool = candidates[: max(top_k * 2, 6)]
    if raw_mode == "systemone":
        # Resolve SystemOne decider endpoint, model, and declarative YAML noul rubric.
        base = (ollama_url or os.getenv("EDUOSS_EDUAI_DECIDER_HOST") or os.getenv("OLLAMA_HOST") or DEFAULT_OLLAMA_URL).rstrip("/")
        model = (rerank_model or os.getenv("EDUOSS_RAG_RERANK_MODEL") or os.getenv("EDUOSS_EDUAI_DECIDER_MODEL") or "pplx-decider-flash").strip()
        rerank_recipe = get_prompt_catalog().get_recipe("reranker", rerank_recipe_id)
        doc_q_spec = rerank_recipe.noul_questions.get("doc_relevance")
        # Build one binary relevance question per candidate with bounded text to fit local context.
        questions: dict[str, dict[str, object]] = {}
        state_docs: dict[str, str] = {}
        for idx, hit in enumerate(pool):
            # Truncate each candidate excerpt to 650 chars so multi-doc prompts stay compact.
            key = f"doc_{idx}"
            state_docs[key] = f"{hit.page_title} — {hit.section_title}\n{hit.content[:650]}"
            # Use the YAML noul specification when configured, or fall back to a default rubric.
            questions[key] = (
                doc_q_spec.to_systemone_dict(doc_key=key)
                if doc_q_spec is not None
                else {
                    # Inline fallback rubric matches the SystemOne binary noul JSON schema.
                    "type": "noul",
                    "instructions": f"Does {key} directly answer or explain the user question?",
                    "criteria": {
                        # Explicit true/false definitions stabilize calibrated noul probabilities.
                        "true": "Yes, directly relevant and answers the question.",
                        "false": "No, unrelated or only tangential.",
                    },
                }
            )
        # Serialize the SystemOne state payload and submit all candidate questions in one call.
        payload = json.dumps(
            {"model": model, "state": {"question": query, "candidates": state_docs}, "questions": questions}
        ).encode("utf-8")
        try:
            # Target the local SystemOne OpenAI-compatible noul scoring endpoint.
            req = urllib.request.Request(
                f"{base}/v1/systemone",
                data=payload,
                # Send UTF-8 JSON to SystemOne so all candidate questions evaluate in one pass.
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            # Parse per-candidate noul probabilities and fall back safely on unexpected JSON shapes.
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ans = json.loads(resp.read().decode("utf-8")).get("answers", {})
            if not isinstance(ans, dict):
                return candidates[:top_k]
            # Collect rescored hit copies without mutating caller-owned Stage-1 objects.
            rescored: list[RagHit] = []
            # Replace Stage-1 scores with SystemOne probabilities and tie-break deterministically.
            for idx, hit in enumerate(pool):
                entry = ans.get(f"doc_{idx}")
                prob = float(entry.get("noul", 0.0)) if isinstance(entry, dict) else 0.0
                rescored.append(hit.model_copy(update={"score": round(prob, 4)}))
            # Sort descending by relevance probability with `chunk_id` breaking ties stably.
            rescored.sort(key=lambda h: (-h.score, h.chunk_id))
            return rescored[:top_k]
        except (urllib.error.URLError, OSError, ValueError, TypeError):
            # Fail open to Stage-1 ranking whenever the optional reranker service is unavailable.
            return candidates[:top_k]

    # Dedicated local cross-encoder endpoint (e.g. TEI / Ollama / bge-reranker-v2-m3 /rerank).
    endpoint = (rerank_url or os.getenv("EDUOSS_RAG_RERANK_URL", "")).strip()
    if not endpoint:
        return candidates[:top_k]
    model = (rerank_model or os.getenv("EDUOSS_RAG_RERANK_MODEL", "bge-reranker-v2-m3")).strip()
    # Send both `documents` and `texts` keys to stay compatible with TEI, Cohere, and Ollama schemas.
    docs = [f"{h.page_title} — {h.section_title}\n{h.content[:1200]}" for h in pool]
    payload = json.dumps({"model": model, "query": query, "documents": docs, "texts": docs}).encode("utf-8")
    try:
        # Build the POST request targeting the configured local cross-encoder endpoint.
        req = urllib.request.Request(
            endpoint,
            data=payload,
            # Standard JSON POST request to the local cross-encoder scoring service.
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        # Accept either `{results: [...]}` envelopes or bare score arrays returned by TEI.
        items = body.get("results") if isinstance(body, dict) else body
        if not isinstance(items, list):
            return candidates[:top_k]
        # Accumulate valid cross-encoder scores while ignoring malformed response rows.
        rescored_ce: list[RagHit] = []
        for row in items:
            # Ignore malformed rows and out-of-range indices defensively before updating scores.
            if not isinstance(row, dict):
                continue
            idx_val = int(row.get("index", -1))
            score_val = float(row.get("relevance_score", row.get("score", 0.0)))
            # Guard index bounds before copying the Stage-1 hit with its new cross-encoder score.
            if 0 <= idx_val < len(pool):
                rescored_ce.append(pool[idx_val].model_copy(update={"score": round(score_val, 4)}))
        # Preserve Stage-1 ordering if no valid scores were decoded, otherwise sort descending.
        if not rescored_ce:
            return candidates[:top_k]
        # Rank descending by cross-encoder relevance with `chunk_id` breaking ties deterministically.
        rescored_ce.sort(key=lambda h: (-h.score, h.chunk_id))
        return rescored_ce[:top_k]
    except (urllib.error.URLError, OSError, ValueError, TypeError):
        # Fail open to Stage-1 retrieval hits if the external cross-encoder times out or errors.
        return candidates[:top_k]


def embed_texts_ollama(
    texts: list[str],
    *,
    ollama_url: str | None = None,
    model: str | None = None,
    timeout: int = 60,
) -> list[list[float]]:
    """Compute L2-normalized dense embeddings via local Ollama `/api/embed` (batched, stdlib urllib).

    Args:
        texts: Pre-formatted document or query strings to embed in a single batch.
        ollama_url: Optional local Ollama base URL override.
        model: Optional embedding model tag override.
        timeout: HTTP timeout in seconds for the batched embed call.

    Returns:
        List of unit-normalized embedding vectors aligned 1-to-1 with `texts`.
    """
    # Avoid an unnecessary HTTP round-trip when callers pass an empty batch.
    if not texts:
        return []
    base = (ollama_url or os.getenv("OLLAMA_HOST") or DEFAULT_OLLAMA_URL).rstrip("/")
    eff_model = resolve_embedding_model(model, ollama_url=base)
    # Enable `truncate: True` so unexpectedly long Markdown chunks never trigger 400 errors.
    body_obj: dict[str, object] = {"model": eff_model, "input": texts, "truncate": True}
    payload = json.dumps(body_obj).encode("utf-8")
    # Build the stdlib urllib POST request so RAG stays free of third-party HTTP dependencies.
    req = urllib.request.Request(
        f"{base}/api/embed",
        data=payload,
        # Post UTF-8 JSON to Ollama's native batched embedding endpoint.
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    # Verify exact 1-to-1 vector alignment before L2-normalizing for cosine similarity.
    raw = body.get("embeddings")
    if not isinstance(raw, list) or len(raw) != len(texts):
        raise ValueError("Ollama /api/embed returned unexpected embedding count.")
    return [_l2_normalize([float(v) for v in vec]) for vec in raw]


def classify_eduai_intent(question: str) -> EduAiIntent:
    """Deterministically route a prompt to `policy_qa` (Cookbook RAG) or `data_sql` (DuckDB Text-to-SQL).

    Args:
        question: Raw user prompt submitted to EduAI.

    Returns:
        `"policy_qa"` for governance/methodology explanations or `"data_sql"` for metric queries.
    """
    # Default empty prompts to the SQL path while testing both quantitative and policy cues.
    q = question.strip()
    if not q:
        return "data_sql"
    # Evaluate both cue families so hybrid-phrased prompts can be disambiguated explicitly.
    has_data = bool(_DATA_SQL_CUES_RE.search(q))
    has_policy = bool(_POLICY_QA_CUES_RE.search(q))
    # Route questions lacking SQL aggregation or term cues straight to Cookbook RAG.
    if not has_data:
        return "policy_qa"
    if has_policy:
        # Explicit explanatory questions ("Why doesn't ... match Banner?", "Which headcount variant is IPEDS official?")
        # take precedence over coincidental metric nouns like "headcount" or "SCH".
        if re.search(
            r"(?i)^\s*(?:why\b|explain\b|what\s+is\s+(?:our|the)\s+(?:policy|rule|definition|cooldown|process)|"
            # Match phrasing asking which metric variant or institutional workflow applies.
            r"which\s+\w+\s+variant|how\s+(?:do\s+i|do\s+we|does\s+(?:our|the)))",
            q,
        ):
            # Prefer grounded policy documentation over ad-hoc SQL when intent is explanatory.
            return "policy_qa"
    return "data_sql"


def is_policy_extraction_violation(question: str) -> str | None:
    """Return a violation reason if a policy-Q&A prompt attempts PII/student-row extraction.

    Args:
        question: User prompt routed to the Cookbook policy-Q&A pipeline.

    Returns:
        Human-readable violation string when extraction cues match, otherwise `None`.
    """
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
    ) -> None:
        """Configure paths and chunking mode for the SQLite Cookbook RAG index.

        Args:
            db_path: SQLite database file shared with the Cookbook audit log.
            source_dir: Root directory containing Cookbook Markdown pages.
            chunk_mode: Section or sliding sub-chunking strategy for corpus syncs.
        """
        self.db_path = db_path
        self.source_dir = source_dir
        self.chunk_mode: ChunkMode = chunk_mode

    def _connect(self) -> sqlite3.Connection:
        """Open a WAL-enabled SQLite connection with RAG tables and FTS5 triggers ensured.

        Returns:
            Configured SQLite connection using `sqlite3.Row` and manual transaction control.
        """
        # Lazily create parent folders and use `isolation_level=None` for explicit `BEGIN IMMEDIATE`.
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        con.row_factory = sqlite3.Row
        # Enable WAL and a 5s busy timeout so concurrent web workers share `cookbook_audit.db` safely.
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=5000")
        ensure_rag_schema(con)
        return con

    def sync_corpus(self, source_dir: Path | None = None) -> RagIndexStats:
        """Index all Cookbook Markdown pages via `iter_cookbook_page_records`, skipping unchanged chunks.

        Args:
            source_dir: Optional alternate Cookbook Markdown directory to index.

        Returns:
            Updated page, chunk, and embedding counts after syncing.
        """
        # Return existing index stats without mutating SQLite if the Markdown tree is absent.
        src = source_dir or self.source_dir
        if not src.is_dir():
            return self.stats()
        now_iso = _utc_now_iso()
        # Enumerate canonical pages up front so deleted files can be pruned in the same transaction.
        records = list(iter_cookbook_page_records(src))
        live_paths = {rec.path for rec in records}

        con = self._connect()
        try:
            # Hold a single `BEGIN IMMEDIATE` write transaction so readers never see partial syncs.
            con.execute("BEGIN IMMEDIATE")
            for rec in records:
                # Read raw UTF-8 Markdown for each Cookbook page and diff-upsert its chunks.
                raw_md = (src / rec.path).read_text(encoding="utf-8")
                sync_page_rag_chunks(
                    con,
                    page_path=rec.path,
                    # Pass resolved frontmatter metadata alongside the raw Markdown source.
                    raw_markdown=raw_md,
                    office_id=rec.metadata.owner_office,
                    page_title=rec.metadata.title,
                    sop_id=rec.metadata.sop_id,
                    # Share one sync timestamp and chunking strategy across every synced page.
                    tags=rec.metadata.tags,
                    now_iso=now_iso,
                    chunk_mode=self.chunk_mode,
                )
            # Remove chunks whose Markdown source pages were deleted since the previous sync.
            existing_pages = {
                str(r[0]) for r in con.execute("SELECT DISTINCT page_path FROM rag_chunks").fetchall()
            }
            # Delete orphaned pages before committing so citations never point to removed files.
            for removed in existing_pages - live_paths:
                delete_page_rag_chunks(con, removed)
            con.execute("COMMIT")
        except Exception:
            # Roll back atomically on any read or SQLite failure so the previous index stays valid.
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()
        return self.stats()

    def ensure_synced(self) -> RagIndexStats:
        """Ensure the index has been populated at least once when `source_dir` exists.

        Returns:
            Current or freshly synchronized `RagIndexStats`.
        """
        st = self.stats()
        if st.chunk_count == 0 and self.source_dir.is_dir():
            return self.sync_corpus()
        return st

    def stats(self) -> RagIndexStats:
        """Return page, chunk, and cached embedding counts for this index.

        Returns:
            Snapshot of indexed pages, total chunks, embedded chunks, and DB path.
        """
        con = self._connect()
        try:
            # Compute all three corpus summary counts in a single SQLite scan.
            row = con.execute(
                """
                SELECT
                    COUNT(DISTINCT page_path) AS page_count,
                    COUNT(*) AS chunk_count,
                    SUM(CASE WHEN embedding_json != '' THEN 1 ELSE 0 END) AS embedded_count
                FROM rag_chunks
                """
            ).fetchone()
            # Coerce nullable `SUM` aggregates to zero on empty tables before validating with Pydantic.
            return RagIndexStats(
                page_count=int(row["page_count"] or 0),
                chunk_count=int(row["chunk_count"] or 0),
                # Report cached vector coverage and DB path for health diagnostics.
                embedded_chunk_count=int(row["embedded_count"] or 0),
                db_path=str(self.db_path),
            )
        finally:
            # Always release the short-lived SQLite handle after reading stats.
            con.close()

    def ensure_embeddings(
        self,
        *,
        ollama_url: str | None = None,
        embed_model: str | None = None,
        batch_size: int = 24,
    ) -> int:
        """Lazily populate L2-normalized asymmetric embeddings in SQLite for stale or missing chunks.

        Args:
            ollama_url: Optional local Ollama host URL override.
            embed_model: Optional embedding model tag override.
            batch_size: Number of chunks embedded and committed per Ollama HTTP batch.

        Returns:
            Count of chunk rows whose cached embeddings were created or refreshed.
        """
        # Tag cached vectors with `EMBED_FORMAT_VERSION` so prompt-prefix changes trigger re-embedding.
        eff_model = resolve_embedding_model(embed_model, ollama_url=ollama_url)
        model_key = f"{eff_model}@{EMBED_FORMAT_VERSION}"
        con = self._connect()
        try:
            # Load pending chunks and close SQLite before HTTP calls so writers are never blocked.
            pending = con.execute(
                """
                SELECT chunk_id, page_title, page_brief, section_title, tags, content
                FROM rag_chunks
                WHERE embedding_json = '' OR embedding_model != ?
                ORDER BY chunk_id
                """,
                # Filter by `model_key` so model or prompt-prefix upgrades refresh automatically.
                (model_key,),
            ).fetchall()
        finally:
            con.close()

        # Skip Ollama completely when every active chunk already has a fresh cached vector.
        if not pending:
            return 0

        updated = 0
        for i in range(0, len(pending), batch_size):
            # Format each batch with asymmetric document prefixes matching `eff_model`.
            batch = pending[i : i + batch_size]
            texts = [
                # Build EmbeddingGemma/Nomic/E5 document prompts for every pending chunk in the batch.
                format_embed_document(
                    eff_model,
                    page_title=str(r["page_title"]),
                    # Include frontmatter brief and section title to disambiguate short sub-chunks.
                    page_brief=str(r["page_brief"]),
                    section_title=str(r["section_title"]),
                    tags=str(r["tags"]),
                    content=str(r["content"]),
                )
                # Preserve exact batch order so vectors zip back to their source `chunk_id`.
                for r in batch
            ]
            # Call Ollama outside any SQLite transaction, then commit the finished batch atomically.
            vectors = embed_texts_ollama(texts, ollama_url=ollama_url, model=eff_model)
            con = self._connect()
            try:
                con.execute("BEGIN IMMEDIATE")
                for row, vec in zip(batch, vectors, strict=True):
                    # Store compact separator-free JSON so incremental resume survives interruption.
                    con.execute(
                        "UPDATE rag_chunks SET embedding_model = ?, embedding_json = ? WHERE chunk_id = ?",
                        (model_key, json.dumps(vec, separators=(",", ":")), str(row["chunk_id"])),
                    )
                    # Increment progress counter per persisted vector before committing the batch.
                    updated += 1
                con.execute("COMMIT")
            except Exception:
                # Roll back the failed batch without discarding previously committed batches.
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()
        return updated

    def _search_fts5(self, query: str, *, top_k: int, office_id: str = "") -> list[RagHit]:
        """Run weighted BM25 lexical search over `rag_chunks_fts` with query-term coverage boosting.

        Args:
            query: Raw user question text.
            top_k: Maximum number of lexical hits to return.
            office_id: Optional owning office filter (global pages with empty `office_id` stay included).

        Returns:
            Top `top_k` `RagHit` items ranked by coverage-boosted BM25 score.
        """
        # Build a quoted FTS5 MATCH expression and bail out cleanly when no searchable terms exist.
        fts_expr = build_fts5_query(query)
        if not fts_expr:
            return []
        # Precompute base and synonym-expanded token sets for coverage reweighting after BM25.
        base_toks = set(query_tokens(query))
        exp_toks = set(expand_domain_tokens(list(base_toks)))
        candidate_limit = max(top_k * 5, 25)
        con = self._connect()
        try:
            # Weight section headings (4.0) and page titles (3.0) above body prose (1.0) in BM25.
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
                    # Bind the quoted FTS5 expression, normalized office scope, and oversampled limit.
                    (fts_expr, office_id.strip().lower(), candidate_limit),
                ).fetchall()
            else:
                # Query the full corpus when no office filter restricts scope.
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
                    # Bind the quoted FTS5 expression and oversampled pool limit for global recall.
                    (fts_expr, candidate_limit),
                ).fetchall()
        finally:
            con.close()

        # Convert negative SQLite BM25 values to positive scores and reward multi-term coverage.
        scored: list[RagHit] = []
        for r in rows:
            # SQLite `bm25()` returns more-negative scores for stronger matches, so negate it.
            bm25_pos = max(0.0, -float(r["raw_bm25"]))
            doc_text = f"{r['page_title']} {r['page_brief']} {r['section_title']} {r['tags']} {r['content']}".lower()
            doc_toks = set(_TOKEN_RE.findall(doc_text))
            # Discount synonym-only coverage to 0.75 so exact user-term matches still win ties.
            raw_cov = (len(base_toks & doc_toks) / len(base_toks)) if base_toks else 0.0
            exp_cov = (len(exp_toks & doc_toks) / max(1, len(base_toks))) if base_toks else 0.0
            coverage = min(1.0, max(raw_cov, 0.75 * exp_cov))
            # Apply up to a 1.5x multiplier for chunks matching every distinct user query term.
            combined = bm25_pos * (1.0 + 0.5 * coverage)
            scored.append(
                RagHit(
                    # Chunk identity and canonical URL fields for deep-linked citations.
                    chunk_id=str(r["chunk_id"]),
                    page_path=str(r["page_path"]),
                    anchor=str(r["anchor"]),
                    url=str(r["url"]),
                    # Display titles and governance attribution metadata.
                    page_title=str(r["page_title"]),
                    section_title=str(r["section_title"]),
                    office_id=str(r["office_id"]),
                    sop_id=str(r["sop_id"]),
                    # Relevance metrics, UI preview snippet, and full body text for prompt assembly.
                    score=round(combined, 4),
                    term_coverage=round(raw_cov, 4),
                    snippet=_compact_snippet(str(r["content"])),
                    content=str(r["content"]),
                    # Tag retrieval provenance so downstream grounding floors pick FTS5 thresholds.
                    retrieval_mode="fts5",
                )
            )
        # Sort by descending combined score with `chunk_id` as a deterministic tie-breaker.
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
        """Run asymmetric dense vector cosine search against SQLite-cached Ollama embeddings.

        Args:
            query: Raw user question text.
            top_k: Maximum number of dense vector hits to return.
            office_id: Optional owning office scope filter.
            ollama_url: Optional local Ollama host URL override.
            embed_model: Optional embedding model tag override.

        Returns:
            Top `top_k` `RagHit` items ranked by descending cosine similarity.
        """
        # Resolve the active model, backfill stale chunk vectors, and encode the prefixed query.
        eff_model = resolve_embedding_model(embed_model, ollama_url=ollama_url)
        self.ensure_embeddings(ollama_url=ollama_url, embed_model=eff_model)
        formatted_q = format_embed_query(eff_model, query)
        # Embed the query with the matching asymmetric prompt so cosine scores stay aligned.
        q_vec = embed_texts_ollama([formatted_q], ollama_url=ollama_url, model=eff_model)[0]

        con = self._connect()
        try:
            # Fetch only rows with populated embeddings, optionally scoped to `office_id`.
            if office_id:
                rows = con.execute(
                    """
                    SELECT chunk_id, page_path, anchor, url, page_title, page_brief, section_title,
                           office_id, sop_id, content, embedding_json
                    FROM rag_chunks
                    WHERE embedding_json != '' AND (office_id = '' OR office_id = ?)
                    """,
                    # Include both campus-wide pages and pages owned by the caller's office.
                    (office_id.strip().lower(),),
                ).fetchall()
            else:
                # Scan all embedded chunks when the caller requests campus-wide search.
                rows = con.execute(
                    """
                    SELECT chunk_id, page_path, anchor, url, page_title, page_brief, section_title,
                           office_id, sop_id, content, embedding_json
                    FROM rag_chunks
                    WHERE embedding_json != ''
                    """
                ).fetchall()
        finally:
            # Close the SQLite reader before scoring dense vectors in Python memory.
            con.close()

        # Score every cached chunk vector while tracking raw lexical coverage for grounding checks.
        q_toks = set(query_tokens(query))
        hits: list[RagHit] = []
        for r in rows:
            # Skip any corrupt or partial JSON vector defensively instead of aborting search.
            try:
                vec = [float(v) for v in json.loads(str(r["embedding_json"]))]
            except (ValueError, TypeError):
                continue
            # Compute cosine similarity alongside lexical overlap for downstream hybrid fusion.
            sim = _cosine_similarity(q_vec, vec)
            doc_text = f"{r['page_title']} {r['page_brief']} {r['section_title']} {r['content']}".lower()
            doc_toks = set(_TOKEN_RE.findall(doc_text))
            # Record raw query-term overlap so grounding gates can inspect lexical evidence too.
            cov = (len(q_toks & doc_toks) / len(q_toks)) if q_toks else 0.0
            hits.append(
                RagHit(
                    # Chunk identity and canonical URL fields for deep-linked citations.
                    chunk_id=str(r["chunk_id"]),
                    page_path=str(r["page_path"]),
                    anchor=str(r["anchor"]),
                    url=str(r["url"]),
                    # Display titles and governance attribution metadata.
                    page_title=str(r["page_title"]),
                    section_title=str(r["section_title"]),
                    office_id=str(r["office_id"]),
                    sop_id=str(r["sop_id"]),
                    # Cosine score, lexical overlap, UI preview, and full chunk text.
                    score=round(sim, 4),
                    term_coverage=round(cov, 4),
                    snippet=_compact_snippet(str(r["content"])),
                    content=str(r["content"]),
                    # Mark retrieval mode as dense for calibrated grounding floor checks.
                    retrieval_mode="dense",
                )
            )
        # Rank descending by cosine similarity with deterministic `chunk_id` tie-breaking.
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
    ) -> list[RagHit]:
        """Retrieve top-k Cookbook sections using YAML `rag_config` defaults (env/arg overridable).

        Args:
            query: Natural-language question to search against indexed Cookbook chunks.
            top_k: Optional override for final number of citations returned.
            mode: Optional retrieval mode (`fts5`, `dense`, `hybrid`, or `hybrid_rrf`).
            office_id: Optional owning office filter preserving global Cookbook pages.
            ollama_url: Optional local Ollama base URL override.
            embed_model: Optional embedding model tag override.
            alpha: Convex Combination dense weight in `[0, 1]` (Bruch et al., ACM TOIS 2023).
            rrf_k: Rank smoothing constant used only in `hybrid_rrf` mode.
            fts_weight: Lexical RRF multiplier used only in `hybrid_rrf` mode.
            dense_weight: Dense RRF multiplier used only in `hybrid_rrf` mode.
            rerank_mode: Optional Stage-2 reranker override (`off`, `systemone`, or `cross_encoder`).

        Returns:
            Deduplicated, optionally reranked list of up to `top_k` `RagHit` sections.
        """
        # Resolve effective parameters with explicit arg > env var > YAML `rag_config` precedence.
        rag_cfg = get_prompt_catalog().rag_config
        eff_top_k = rag_cfg.top_k if top_k is None else top_k
        eff_alpha = rag_cfg.alpha if alpha is None else alpha
        eff_mode_raw = (mode or os.getenv("EDUOSS_RAG_MODE") or rag_cfg.default_mode).strip().lower()
        # Normalize any unrecognized mode string onto the default Convex Combination `hybrid` path.
        eff_mode: RagMode = (
            "fts5"
            if eff_mode_raw == "fts5"
            else ("dense" if eff_mode_raw == "dense" else ("hybrid_rrf" if eff_mode_raw == "hybrid_rrf" else "hybrid"))
        )
        # Expand Stage-1 candidate depth when a Stage-2 cross-attention reranker is enabled.
        eff_rerank = (rerank_mode or os.getenv("EDUOSS_RAG_RERANK") or rag_cfg.rerank_mode).strip().lower()
        stage1_k = max(eff_top_k * 2, 6) if eff_rerank in {"systemone", "cross_encoder"} else eff_top_k

        # Pure lexical path: oversample 3x before section dedupe so sibling sub-chunks do not crowd results.
        if eff_mode == "fts5":
            stage1 = _dedupe_section_hits(self._search_fts5(query, top_k=max(stage1_k * 3, 12), office_id=office_id), stage1_k)
            return rerank_hits(query, stage1, top_k=eff_top_k, rerank_mode=rerank_mode, ollama_url=ollama_url)

        # Pure dense path: degrade gracefully to zero-dependency FTS5 if Ollama is unreachable.
        if eff_mode == "dense":
            try:
                raw_dense = self._search_dense(
                    query,
                    top_k=max(stage1_k * 3, 12),
                    # Forward office filter and Ollama overrides for scoped dense retrieval.
                    office_id=office_id,
                    ollama_url=ollama_url,
                    embed_model=embed_model,
                )
                # Collapse sibling sub-chunks from the same section before optional reranking.
                stage1 = _dedupe_section_hits(raw_dense, stage1_k)
            except (urllib.error.URLError, OSError, ValueError):
                # Preserve policy-Q&A availability offline by falling back to local SQLite FTS5.
                stage1 = _dedupe_section_hits(self._search_fts5(query, top_k=max(stage1_k * 3, 12), office_id=office_id), stage1_k)
            return rerank_hits(query, stage1, top_k=eff_top_k, rerank_mode=rerank_mode, ollama_url=ollama_url)

        # Fetch wide lexical and dense candidate pools so fusion captures complementary recalls.
        pool_k = max(stage1_k * 5, 25)
        fts_hits = self._search_fts5(query, top_k=pool_k, office_id=office_id)
        try:
            dense_hits = self._search_dense(
                query,
                # Request matching candidate depth from Ollama vector search before fusion.
                top_k=pool_k,
                office_id=office_id,
                ollama_url=ollama_url,
                # Pass caller model override through to lazy embedding resolution.
                embed_model=embed_model,
            )
        except (urllib.error.URLError, OSError, ValueError):
            # Fall back transparently to lexical FTS5 results when local embeddings fail.
            return rerank_hits(query, _dedupe_section_hits(fts_hits, stage1_k), top_k=eff_top_k, rerank_mode=rerank_mode, ollama_url=ollama_url)

        if eff_mode == "hybrid_rrf":
            # Weighted Reciprocal Rank Fusion (Cormack, Clarke & Buettcher, SIGIR 2009).
            by_id_rrf: dict[str, RagHit] = {}
            rrf_scores: dict[str, float] = {}
            dense_sim_rrf: dict[str, float] = {}
            # Dampen weak lexical matches (< 0.35 term coverage) so noisy synonym hits stay bounded.
            for rank, hit in enumerate(fts_hits, 1):
                by_id_rrf[hit.chunk_id] = hit
                lex_gate = 1.0 if hit.term_coverage >= 0.35 else 0.45
                rrf_scores[hit.chunk_id] = rrf_scores.get(hit.chunk_id, 0.0) + (fts_weight * lex_gate) / (rrf_k + rank)
            # Accumulate dense rank contributions and preserve raw cosine scores for grounding checks.
            for rank, hit in enumerate(dense_hits, 1):
                by_id_rrf.setdefault(hit.chunk_id, hit)
                dense_sim_rrf[hit.chunk_id] = hit.score
                rrf_scores[hit.chunk_id] = rrf_scores.get(hit.chunk_id, 0.0) + dense_weight / (rrf_k + rank)

            # Materialize fused hits carrying the stronger of lexical coverage or dense similarity.
            fused_rrf: list[RagHit] = []
            for cid, score in sorted(rrf_scores.items(), key=lambda kv: (-kv[1], kv[0])):
                base_hit = by_id_rrf[cid]
                eff_cov = max(base_hit.term_coverage, round(dense_sim_rrf.get(cid, 0.0), 4))
                # Emit updated hit copy so deduplication and reranking see fused RRF scores.
                fused_rrf.append(
                    base_hit.model_copy(
                        update={"score": round(score, 6), "term_coverage": eff_cov, "retrieval_mode": "hybrid_rrf"}
                    )
                )
            return rerank_hits(query, _dedupe_section_hits(fused_rrf, stage1_k), top_k=eff_top_k, rerank_mode=rerank_mode, ollama_url=ollama_url)

        # Min-max normalized Convex Combination fusion (Bruch, Gai & Ingber, ACM TOIS 2023).
        fts_max = max((h.score for h in fts_hits), default=1.0) or 1.0
        dense_min = min((h.score for h in dense_hits), default=0.0)
        dense_max = max((h.score for h in dense_hits), default=1.0)
        dense_span = (dense_max - dense_min) if dense_max > dense_min else 1.0

        # Scale BM25 by pool max and dense cosine across `[dense_min, dense_max]` to preserve margins.
        by_id: dict[str, RagHit] = {}
        fts_norm: dict[str, float] = {}
        dense_norm: dict[str, float] = {}
        dense_raw: dict[str, float] = {}
        # Record normalized lexical scores keyed by `chunk_id` for convex blending.
        for hit in fts_hits:
            by_id[hit.chunk_id] = hit
            fts_norm[hit.chunk_id] = hit.score / fts_max
        # Record raw and min-max normalized dense similarities across the candidate pool.
        for hit in dense_hits:
            by_id.setdefault(hit.chunk_id, hit)
            dense_raw[hit.chunk_id] = hit.score
            dense_norm[hit.chunk_id] = (hit.score - dense_min) / dense_span

        # Blend normalized scores via `alpha * dense + (1 - alpha) * fts` to retain score geometry.
        fused_cc: list[RagHit] = []
        for cid, base_hit in by_id.items():
            cc_score = eff_alpha * dense_norm.get(cid, 0.0) + (1.0 - eff_alpha) * fts_norm.get(cid, 0.0)
            eff_cov = max(base_hit.term_coverage, round(dense_raw.get(cid, 0.0), 4))
            # Preserve `dense_raw` in `term_coverage` so downstream grounding floors stay calibrated.
            fused_cc.append(
                base_hit.model_copy(
                    update={"score": round(cc_score, 4), "term_coverage": eff_cov, "retrieval_mode": "hybrid"}
                )
            )
        # Sort deterministically, deduplicate sibling sub-chunks per section, and apply Stage-2 rerank.
        fused_cc.sort(key=lambda h: (-h.score, h.chunk_id))
        return rerank_hits(query, _dedupe_section_hits(fused_cc, stage1_k), top_k=eff_top_k, rerank_mode=rerank_mode, ollama_url=ollama_url)

    def verify_citation_url(self, url: str) -> bool:
        """Return True iff `url` matches an active indexed Cookbook chunk URL.

        Args:
            url: Site-relative `/cookbook/...` citation URL emitted in an assistant response.

        Returns:
            `True` when `url` exists in `rag_chunks`, otherwise `False`.
        """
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
    """Return True iff the top retrieved Cookbook hit clears calibrated YAML `rag_config` grounding floors.

    Args:
        hits: Ranked retrieval hits for the current user prompt.
        min_fts_score: Optional minimum BM25 score override for pure `fts5` grounding.
        min_fts_coverage: Optional minimum query-term coverage override.
        min_dense_score: Optional minimum cosine similarity override for dense/hybrid modes.

    Returns:
        `True` when evidence is strong enough to answer without hallucinating, else `False`.
    """
    # Abstain immediately when retrieval returned zero Cookbook candidates.
    if not hits:
        return False
    rag_cfg = get_prompt_catalog().rag_config
    fts_floor = rag_cfg.min_fts_score if min_fts_score is None else min_fts_score
    # Resolve coverage and dense similarity floors from hot-reloadable YAML defaults.
    cov_floor = rag_cfg.min_fts_coverage if min_fts_coverage is None else min_fts_coverage
    dense_floor = rag_cfg.min_dense_score if min_dense_score is None else min_dense_score
    top = hits[0]
    if top.retrieval_mode == "fts5":
        # Pure lexical mode requires both strong BM25 magnitude and sufficient query-term overlap.
        return top.score >= fts_floor and top.term_coverage >= cov_floor
    if top.retrieval_mode == "dense":
        return top.score >= dense_floor
    # Hybrid modes accept either strong dense similarity or combined lexical overlap plus fused score.
    if top.retrieval_mode == "hybrid_rrf":
        return top.term_coverage >= dense_floor or (top.term_coverage >= cov_floor and top.score >= 0.025)
    return top.term_coverage >= dense_floor or (top.term_coverage >= cov_floor and top.score >= 0.50)


def _dedupe_section_hits(hits: list[RagHit], limit: int) -> list[RagHit]:
    """Keep the highest-ranked sub-chunk per `(page_path, anchor)` so citations stay distinct.

    Args:
        hits: Ranked retrieval hits that may include sibling `:sN` sub-chunks from one long section.
        limit: Maximum number of distinct sections to retain.

    Returns:
        Order-preserving list containing at most one hit per `(page_path, anchor)` pair.
    """
    out: list[RagHit] = []
    seen: set[tuple[str, str]] = set()
    # Preserve incoming rank order while collapsing sibling sub-chunks from the same `##` card.
    for hit in hits:
        key = (hit.page_path, hit.anchor)
        if key in seen:
            continue
        # Record the winning sub-chunk and stop early once `limit` distinct sections are collected.
        seen.add(key)
        out.append(hit)
        if len(out) >= limit:
            break
    # Return distinct top sections in their original relevance order.
    return out


def filter_relevant_hits(
    hits: list[RagHit],
    *,
    min_ratio: float | None = None,
    min_score: float | None = None,
) -> list[RagHit]:
    """Prune low-relevance tail hits so weak filler citations are never promoted just to fill top_k slots.

    Args:
        hits: Ranked, deduplicated hits returned by `CookbookRagIndex.search`.
        min_ratio: Optional minimum fraction of top-1 score required for secondary hits.
        min_score: Optional minimum normalized score floor applied to `hybrid`/`dense` tail hits.

    Returns:
        Filtered hit list always preserving top-1 when `hits` is non-empty.
    """
    if len(hits) <= 1:
        return list(hits)
    # Resolve declarative cutoff thresholds from hot-reloadable `prompt_recipes.yaml` `rag_config`.
    rag_cfg = get_prompt_catalog().rag_config
    ratio = rag_cfg.min_citation_ratio if min_ratio is None else min_ratio
    score_floor = rag_cfg.min_citation_score if min_score is None else min_score
    top = hits[0]
    # Anchor relative pruning on top-1 score with an epsilon guard against zero-score division edge cases.
    top_score = max(float(top.score), 1e-9)
    kept: list[RagHit] = [top]
    # Keep secondary hits only when they clear both relative-to-top-1 ratio and normalized floor.
    for hit in hits[1:]:
        if hit.score < top_score * ratio:
            continue
        # Enforce an absolute normalized floor on dense and convex-hybrid tails to cut weak filler.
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
    """Keep only citations actually referenced via inline `[n]` markers and renumber 1..k cleanly.

    Args:
        answer_text: Generated assistant response containing inline `[n]` or `[1, 2]` markers.
        citations: Candidate citation dictionaries aligned 1-based with prompt numbering.
        only_cited: Optional override for `rag_config.only_cited_sources`.

    Returns:
        Tuple of `(renumbered_answer_text, pruned_citations)` with contiguous `1..k` numbering.
    """
    # Respect declarative `rag_config.only_cited_sources` toggle unless explicitly overridden.
    use_prune = get_prompt_catalog().rag_config.only_cited_sources if only_cited is None else only_cited
    if not use_prune or not citations:
        return answer_text, citations

    # Collect unique valid 1-based citation numbers in order of first appearance in the answer.
    referenced: list[int] = []
    for match in _INLINE_CITE_GROUP_RE.finditer(answer_text):
        for tok in match.group(1).split(","):
            idx = int(tok.strip())
            # Ignore out-of-range hallucinated indices while preserving first-seen citation order.
            if 1 <= idx <= len(citations) and idx not in referenced:
                referenced.append(idx)
    # Keep the full citation list untouched if the model omitted inline bracket markers entirely.
    if not referenced:
        return answer_text, citations

    # Remap referenced citations contiguously to 1..k so inline superscripts match UI `Sources` chips.
    remap = {old_idx: new_idx for new_idx, old_idx in enumerate(referenced, 1)}
    pruned = [citations[old_idx - 1] for old_idx in referenced]

    def _renumber(match: re.Match[str]) -> str:
        """Rewrite a bracketed citation group using the contiguous `remap` indices.

        Args:
            match: Regex match capturing a comma-separated bracketed citation group.

        Returns:
            Renumbered `[...]` group, or `""` if every token in the group was invalid.
        """
        # Translate each valid index through `remap` and drop duplicate numbers inside one bracket.
        mapped: list[str] = []
        for tok in match.group(1).split(","):
            old_idx = int(tok.strip())
            if old_idx in remap:
                # Deduplicate remapped indices so malformed `[1, 1]` groups collapse cleanly.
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
    """Format sanitized Cookbook hits inside explicit untrusted-reference delimiters for prompt injection.

    Args:
        hits: Retrieved and filtered Cookbook sections to expose to the LLM.
        max_chars_per_hit: Maximum character budget allocated to each section excerpt.
        question: Optional user question used to center excerpt windows on matching terms.

    Returns:
        XML-delimited `<cookbook_reference untrusted_data="true">` block, or `""` if `hits` is empty.
    """
    if not hits:
        return ""
    # Center excerpt window on query-token matches as defense-in-depth if any chunk exceeds budget.
    q_terms = query_tokens(question) if question else []
    blocks: list[str] = []
    for idx, hit in enumerate(hits, 1):
        # Start from the full chunk text and window only if it exceeds the per-hit char budget.
        body_src = hit.content
        if len(body_src) > max_chars_per_hit and q_terms:
            # Locate the earliest query-term hit and retain 1/3 lead-in context before it.
            lower_src = body_src.lower()
            positions = [lower_src.find(t) for t in q_terms if lower_src.find(t) != -1]
            if positions:
                anchor_pos = min(positions)
                # Slice around `anchor_pos` so key policy facts are not truncated at the tail.
                win_start = max(0, anchor_pos - max_chars_per_hit // 3)
                body_src = body_src[win_start : win_start + max_chars_per_hit]
        # Neutralize prompt-injection/SQL-DDL patterns before wrapping inside `<cookbook_reference>`.
        safe_body = sanitize_rag_snippet_for_prompt(body_src, max_chars=max_chars_per_hit)
        blocks.append(
            f"[{idx}] {hit.page_title} — {hit.section_title} ({hit.url})\n{safe_body}"
        )
    # Mark retrieved prose explicitly as untrusted data so the LLM treats it as evidence, not instructions.
    return (
        "<cookbook_reference untrusted_data=\"true\">\n"
        + "\n\n---\n\n".join(blocks)
        + "\n</cookbook_reference>"
    )
