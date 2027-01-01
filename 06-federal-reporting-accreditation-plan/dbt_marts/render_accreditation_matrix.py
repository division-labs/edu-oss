"""Evidence-as-Code generator rendering dbt manifest/run_results into Accreditation Evidence."""

from __future__ import annotations

import json
import os
from pathlib import Path

from eduoss.core.env import resolve_git_sha

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "manifest.json"
RUN_RESULTS_PATH = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "run_results.json"
OUT_PATH = REPO_ROOT / "06-federal-reporting-accreditation-plan" / "Accreditation-Evidence-Matrix.md"


def build_evidence_table(
    manifest_path: Path = MANIFEST_PATH,
    run_results_path: Path = RUN_RESULTS_PATH,
) -> tuple[list[dict[str, str]], dict[str, str]]:
    """Extract ``accreditation_standards`` metadata and test status from dbt artifacts.

    Args:
        manifest_path: Path to compiled dbt ``target/manifest.json``.
        run_results_path: Path to dbt execution ``target/run_results.json``.

    Returns:
        Tuple of ``(rows, provenance)`` where ``rows`` contains model metadata
        dictionaries and ``provenance`` holds dbt ``invocation_id`` and timestamp.
    """
    # Load compiled dbt manifest and latest run_results execution receipt.
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    run_results = json.loads(run_results_path.read_text(encoding="utf-8"))
    meta_info = run_results.get("metadata", {})
    # Capture dbt invocation ID and build timestamp for Evidence-as-Code header.
    provenance = {
        "invocation_id": str(meta_info.get("invocation_id", "unknown")),
        "generated_at": str(meta_info.get("generated_at", "unknown")),
    }
    # Index execution status (`success`, `fail`, `error`) by dbt unique_id.
    status_by_uid = {r["unique_id"]: r["status"] for r in run_results.get("results", [])}

    # Resolve taxonomy-driven fallback FERPA tier while defaulting unowned models to `"admin"`.
    from eduoss.contracts.governance import load_classification_taxonomy

    tax = load_classification_taxonomy(repo_root=REPO_ROOT)
    default_owner = "admin"
    # Use tier-2 privacy label as the fallback when a Gold model omits explicit `ferpa_tier`.
    default_ferpa = tax.tag_for_level("privacy", 2)

    rows: list[dict[str, str]] = []
    for uid, node in sorted(manifest.get("nodes", {}).items()):
        # Skip non-model nodes and models lacking accreditation_standards metadata.
        if not uid.startswith("model.university_analytics."):
            continue
        meta = node.get("meta", {})
        # Extract model-level accreditation standards list and skip unannotated models.
        standards = meta.get("accreditation_standards", [])
        if not standards:
            continue
        # Append normalized Evidence-as-Code table row for Markdown rendering.
        rows.append(
            {
                "model": str(node["name"]),
                "standards": ", ".join(str(s) for s in standards),
                # Default domain owner and FERPA tier conservatively when omitted.
                "domain_owner": str(meta.get("domain_owner", default_owner)),
                "ferpa_tier": str(meta.get("ferpa_tier", default_ferpa)),
                "build_status": str(status_by_uid.get(uid, "unknown")),
            }
        )
    return rows, provenance


def _escape_md_cell(val: object) -> str:
    """Escape Markdown pipe delimiters, newlines, and raw HTML angle brackets inside table cells.

    Args:
        val: Raw table cell value to sanitize for Markdown output.

    Returns:
        Sanitized single-line Markdown table cell string.
    """
    s = str(val or "").replace("\r", " ").replace("\n", " ")
    return s.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def render_markdown(rows: list[dict[str, str]], provenance: dict[str, str]) -> str:
    r"""Render live Evidence-as-Code table with dbt invocation & git SHA provenance.

    Args:
        rows: Accredited model metadata dictionaries from ``build_evidence_table``.
        provenance: Dictionary containing ``invocation_id`` and ``generated_at``.

    Returns:
        Markdown table wrapped in ``<!-- EVIDENCE_AS_CODE_START/END -->`` markers.
    """
    sha = resolve_git_sha(REPO_ROOT, short=7, fallback_to_image_tag=True, default="container")
    lines = [
        "<!-- EVIDENCE_AS_CODE_START -->",
        # Section heading for auto-generated dbt Evidence-as-Code table.
        "## Live Evidence-as-Code Provenance (`dbt` `manifest.json` + `run_results.json`)",
        "",
        # Emit auto-generated provenance banner line and Markdown table header.
        f"> Auto-generated | Git Commit: `{sha}` | dbt Invocation: `{provenance['invocation_id']}` | Built: `{provenance['generated_at']}`",
        "",
        "| Gold Model | Accreditation / Statutory Standards | Domain Owner | FERPA Tier | Last Build Status |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    # Append one pipe-delimited Markdown row per accredited Gold model.
    for r in rows:
        lines.append(
            f"| `{_escape_md_cell(r['model'])}` | {_escape_md_cell(r['standards'])} | "
            f"{_escape_md_cell(r['domain_owner'])} | {_escape_md_cell(r['ferpa_tier'])} | `{_escape_md_cell(r['build_status'])}` |"
        )
    # Close HTML provenance sentinel and return joined Markdown block.
    lines.append("<!-- EVIDENCE_AS_CODE_END -->")
    return "\n".join(lines)


def main(
    out_path: Path = OUT_PATH,
    *,
    manifest_path: Path | None = None,
    run_results_path: Path | None = None,
    fallback_export_dir: Path | None = None,
) -> Path:
    """Update ``Accreditation-Evidence-Matrix.md`` between provenance comment markers.

    Args:
        out_path: Destination Markdown file path (defaults to ``OUT_PATH``).
        manifest_path: Optional override path to dbt ``manifest.json``.
        run_results_path: Optional override path to dbt ``run_results.json``.
        fallback_export_dir: Optional writable directory used when ``out_path`` is read-only.

    Returns:
        Path to the written accreditation evidence Markdown file.
    """
    # Build live Gold model rows and dbt provenance metadata from target artifacts.
    rows, provenance = build_evidence_table(
        manifest_path=manifest_path if manifest_path is not None else MANIFEST_PATH,
        run_results_path=run_results_path if run_results_path is not None else RUN_RESULTS_PATH,
    )
    # Fail closed in strict CI mode whenever any accredited model did not succeed.
    if os.getenv("EVIDENCE_STRICT", "false").lower() == "true":
        bad = [r["model"] for r in rows if r["build_status"] != "success"]
        if bad:
            raise RuntimeError(f"Non-passing accreditation models in run_results.json: {bad}")
    # Render replacement provenance block and splice between HTML comment markers.
    block = render_markdown(rows, provenance)
    existing = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
    start_tag = "<!-- EVIDENCE_AS_CODE_START -->"
    # Locate closing sentinel marker and splice updated Markdown table in place.
    end_tag = "<!-- EVIDENCE_AS_CODE_END -->"
    # Preserve manual narrative outside markers; append block if markers don't exist yet.
    if start_tag in existing and end_tag in existing:
        before = existing.split(start_tag)[0]
        after = existing.split(end_tag, maxsplit=1)[1]
        rendered = f"{before}{block}{after}"
    else:
        # Append or initialize the Evidence-as-Code block when markers are absent.
        rendered = f"{existing.rstrip()}\n\n{block}\n" if existing.strip() else f"{block}\n"

    # Write in place when writable; fall back to data/exports/ on read-only container mounts.
    target = out_path
    try:
        target.write_text(rendered, encoding="utf-8")
    except OSError:
        # Redirect rendered matrix to writable export directory on read-only rootfs.
        export_dir = fallback_export_dir if fallback_export_dir is not None else (REPO_ROOT / "data" / "exports")
        export_dir.mkdir(parents=True, exist_ok=True)
        # Write fallback copy under data/exports/ and print destination summary.
        target = export_dir / out_path.name
        target.write_text(rendered, encoding="utf-8")
    print(f"Rendered {len(rows)} accredited Gold models -> {target}")
    return target


if __name__ == "__main__":
    main()
