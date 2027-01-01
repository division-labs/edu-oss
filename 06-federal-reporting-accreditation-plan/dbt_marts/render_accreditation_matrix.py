"""Evidence-as-Code generator rendering dbt manifest/run_results into Accreditation Evidence."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "manifest.json"
RUN_RESULTS_PATH = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "run_results.json"
OUT_PATH = REPO_ROOT / "06-federal-reporting-accreditation-plan" / "Accreditation-Evidence-Matrix.md"


def build_evidence_table(
    manifest_path: Path = MANIFEST_PATH,
    run_results_path: Path = RUN_RESULTS_PATH,
) -> tuple[list[dict[str, str]], dict[str, str]]:
    r"""Extract accreditation_standards metadata and test status from dbt artifacts."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    run_results = json.loads(run_results_path.read_text(encoding="utf-8"))
    meta_info = run_results.get("metadata", {})
    provenance = {
        "invocation_id": str(meta_info.get("invocation_id", "unknown")),
        "generated_at": str(meta_info.get("generated_at", "unknown")),
    }
    status_by_uid = {r["unique_id"]: r["status"] for r in run_results.get("results", [])}

    from eduoss.contracts.governance import load_classification_taxonomy

    tax = load_classification_taxonomy(repo_root=REPO_ROOT)
    default_owner = "admin"
    default_ferpa = tax.tag_for_level("privacy", 2)

    rows: list[dict[str, str]] = []
    for uid, node in sorted(manifest.get("nodes", {}).items()):
        if not uid.startswith("model.university_analytics."):
            continue
        meta = node.get("meta", {})
        standards = meta.get("accreditation_standards", [])
        if not standards:
            continue
        rows.append(
            {
                "model": str(node["name"]),
                "standards": ", ".join(str(s) for s in standards),
                "domain_owner": str(meta.get("domain_owner", default_owner)),
                "ferpa_tier": str(meta.get("ferpa_tier", default_ferpa)),
                "build_status": str(status_by_uid.get(uid, "unknown")),
            }
        )
    return rows, provenance


def _escape_md_cell(val: object) -> str:
    r"""Escape Markdown pipe delimiters, newlines, and raw HTML angle brackets inside table cells."""
    s = str(val or "").replace("\r", " ").replace("\n", " ")
    return s.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def render_markdown(rows: list[dict[str, str]], provenance: dict[str, str]) -> str:
    r"""Render live Evidence-as-Code table with dbt invocation & git SHA provenance."""
    try:
        sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT, text=True).strip()
    except (FileNotFoundError, subprocess.CalledProcessError, OSError):
        sha = (os.getenv("EDUOSS_GIT_SHA") or os.getenv("EDUOSS_IMAGE_TAG") or "container").strip() or "container"
    lines = [
        "<!-- EVIDENCE_AS_CODE_START -->",
        "## Live Evidence-as-Code Provenance (`dbt` `manifest.json` + `run_results.json`)",
        "",
        f"> Auto-generated | Git Commit: `{sha}` | dbt Invocation: `{provenance['invocation_id']}` | Built: `{provenance['generated_at']}`",
        "",
        "| Gold Model | Accreditation / Statutory Standards | Domain Owner | FERPA Tier | Last Build Status |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in rows:
        lines.append(
            f"| `{_escape_md_cell(r['model'])}` | {_escape_md_cell(r['standards'])} | "
            f"{_escape_md_cell(r['domain_owner'])} | {_escape_md_cell(r['ferpa_tier'])} | `{_escape_md_cell(r['build_status'])}` |"
        )
    lines.append("<!-- EVIDENCE_AS_CODE_END -->")
    return "\n".join(lines)


def main(
    out_path: Path = OUT_PATH,
    *,
    manifest_path: Path | None = None,
    run_results_path: Path | None = None,
    fallback_export_dir: Path | None = None,
) -> Path:
    rows, provenance = build_evidence_table(
        manifest_path=manifest_path if manifest_path is not None else MANIFEST_PATH,
        run_results_path=run_results_path if run_results_path is not None else RUN_RESULTS_PATH,
    )
    if os.getenv("EVIDENCE_STRICT", "false").lower() == "true":
        bad = [r["model"] for r in rows if r["build_status"] != "success"]
        if bad:
            raise RuntimeError(f"Non-passing accreditation models in run_results.json: {bad}")
    block = render_markdown(rows, provenance)
    existing = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
    start_tag = "<!-- EVIDENCE_AS_CODE_START -->"
    end_tag = "<!-- EVIDENCE_AS_CODE_END -->"
    if start_tag in existing and end_tag in existing:
        before = existing.split(start_tag)[0]
        after = existing.split(end_tag, maxsplit=1)[1]
        rendered = f"{before}{block}{after}"
    else:
        rendered = f"{existing.rstrip()}\n\n{block}\n" if existing.strip() else f"{block}\n"

    target = out_path
    try:
        target.write_text(rendered, encoding="utf-8")
    except OSError:
        export_dir = fallback_export_dir if fallback_export_dir is not None else (REPO_ROOT / "data" / "exports")
        export_dir.mkdir(parents=True, exist_ok=True)
        target = export_dir / out_path.name
        target.write_text(rendered, encoding="utf-8")
    print(f"Rendered {len(rows)} accredited Gold models -> {target}")
    return target


if __name__ == "__main__":
    main()
