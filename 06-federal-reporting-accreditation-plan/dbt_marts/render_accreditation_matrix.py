"""Evidence-as-Code generator rendering dbt manifest/run_results into Accreditation Evidence."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "manifest.json"
RUN_RESULTS_PATH = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "run_results.json"
OUT_PATH = REPO_ROOT / "06-federal-reporting-accreditation-plan" / "Accreditation-Evidence-Matrix.md"


def build_evidence_table(
    manifest_path: Path = MANIFEST_PATH,
    run_results_path: Path = RUN_RESULTS_PATH,
) -> list[dict[str, str]]:
    """Extract accreditation_standards metadata and test status from dbt artifacts."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    run_results = json.loads(run_results_path.read_text(encoding="utf-8"))
    status_by_uid = {r["unique_id"]: r["status"] for r in run_results.get("results", [])}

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
                "domain_owner": str(meta.get("domain_owner", "IR_Director")),
                "ferpa_tier": str(meta.get("ferpa_tier", "T2_Deidentified_Suppressed")),
                "build_status": str(status_by_uid.get(uid, "unknown")),
            }
        )
    return rows


def render_markdown(rows: list[dict[str, str]]) -> str:
    r"""Render live Evidence-as-Code table with git SHA provenance."""
    sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT, text=True).strip()
    lines = [
        "<!-- EVIDENCE_AS_CODE_START -->",
        "## Live Evidence-as-Code Provenance (`dbt` `manifest.json` + `run_results.json`)",
        "",
        f"> Auto-generated | Git Commit: `{sha}`",
        "",
        "| Gold Model | Accreditation / Statutory Standards | Domain Owner | FERPA Tier | Last Build Status |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in rows:
        lines.append(
            f"| `{r['model']}` | {r['standards']} | {r['domain_owner']} | {r['ferpa_tier']} | `{r['build_status']}` |"
        )
    lines.append("<!-- EVIDENCE_AS_CODE_END -->")
    return "\n".join(lines)


def main() -> None:
    rows = build_evidence_table()
    block = render_markdown(rows)
    existing = OUT_PATH.read_text(encoding="utf-8") if OUT_PATH.exists() else ""
    start_tag = "<!-- EVIDENCE_AS_CODE_START -->"
    end_tag = "<!-- EVIDENCE_AS_CODE_END -->"
    if start_tag in existing and end_tag in existing:
        before = existing.split(start_tag)[0]
        after = existing.split(end_tag, maxsplit=1)[1]
        OUT_PATH.write_text(f"{before}{block}{after}", encoding="utf-8")
    else:
        OUT_PATH.write_text(f"{existing.rstrip()}\n\n{block}\n", encoding="utf-8")
    print(f"Rendered {len(rows)} accredited Gold models -> {OUT_PATH}")


if __name__ == "__main__":
    main()
