r"""Incremental `.build_hash` computation and Zensical site staging."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

BUILD_HASH_FILENAME = ".build_hash"


def compute_cookbook_build_hash(
    cookbook_source_dir: Path,
    repo_root: Path,
    urls: Mapping[str, str],
) -> str:
    r"""Hash all Cookbook inputs (Markdown/manifests, dbt/glossary specs, generator code, and public URLs).

    Args:
        cookbook_source_dir: Git-tracked editable Markdown and manifest root.
        repo_root: Repository root containing governance/dbt/brand source specs.
        urls: Mapping of public console URLs embedded into generated pages.

    Returns:
        Hexadecimal SHA-256 digest covering all Cookbook inputs.
    """
    # Seed SHA-256 digest with sorted public console URLs so endpoint changes bust cache.
    hasher = hashlib.sha256()
    for key in sorted(urls):
        hasher.update(f"url:{key}={urls[key]}\n".encode())

    # Hash every editable Markdown and JSON manifest file under `docs/cookbook/`.
    if cookbook_source_dir.is_dir():
        for fp in sorted(p for p in cookbook_source_dir.rglob("*") if p.is_file()):
            # Feed POSIX-relative path and raw file bytes to make digest OS-independent.
            rel = fp.relative_to(cookbook_source_dir).as_posix()
            hasher.update(f"src:{rel}\n".encode())
            hasher.update(fp.read_bytes())

    # Collect upstream governance docs, ADRs, brand tokens, and generator scripts.
    extra_inputs = [
        repo_root / "03-data-governance" / "glossary" / "higher_ed_business_glossary.yaml",
        repo_root / "04-bi-and-analytics" / "Campus-Data-Literacy-Guide.md",
        repo_root / "03-data-governance" / "Data-Governance-Charter-and-FERPA-Policy.md",
        # RACI, modernization memo, TCO model, and HECVAT 4 RFP rubric docs.
        repo_root / "07-executive-strategy-and-tco" / "Org-Chart-and-Central-IT-RACI.md",
        repo_root / "07-executive-strategy-and-tco" / "3-Year-Modernization-Memo.md",
        repo_root / "07-executive-strategy-and-tco" / "5-Year-TCO-Model.md",
        repo_root / "07-executive-strategy-and-tco" / "HECVAT-4-RFP-Rubric.md",
        # Master calendar, dual-server ADR, UI tokens, and main Cookbook generator script.
        repo_root / "06-federal-reporting-accreditation-plan" / "Master-Reporting-Calendar.md",
        repo_root / "01-oltp-olap-and-dba" / "ADR-001-Dual-Server-Lakehouse.md",
        repo_root / "eduoss" / "core" / "brand_tokens.py",
        repo_root / "05-service-delivery-and-pm" / "ticketing" / "build_cookbook.py",
    ]
    # Also include all KB SOP Markdown docs, dbt `schema.yml` contracts, and builder modules.
    kb_sops = repo_root / "05-service-delivery-and-pm" / "kb-sops"
    if kb_sops.is_dir():
        extra_inputs.extend(sorted(kb_sops.glob("*.md")))
        # Also hash YAML SOP and frontmatter registries so metadata changes invalidate `.build_hash`.
        extra_inputs.extend(sorted(kb_sops.glob("*.yaml")))
    # Discover every dbt Medallion `schema.yml` feeding the Medallion Data Catalog.
    models_root = repo_root / "02-elt-and-orchestration" / "university_analytics" / "models"
    if models_root.is_dir():
        extra_inputs.extend(sorted(models_root.rglob("schema.yml")))
    # Hash modular `cookbook_builder/*.py` sources so CSS/JS/TOML changes trigger rebuilds.
    builder_dir = repo_root / "05-service-delivery-and-pm" / "ticketing" / "cookbook_builder"
    if builder_dir.is_dir():
        extra_inputs.extend(sorted(builder_dir.glob("*.py")))
        # Include static CSS/JS/TOML template files beneath `cookbook_builder/templates/`.
        tmpl_dir = builder_dir / "templates"
        if tmpl_dir.is_dir():
            extra_inputs.extend(sorted(p for p in tmpl_dir.rglob("*") if p.is_file()))

    # Stream each existing dependency file's repo-relative path and raw bytes into SHA-256.
    for fp in extra_inputs:
        if fp.is_file():
            try:
                rel = fp.relative_to(repo_root).as_posix()
            # Fall back to filename if a test passes a temp directory outside `repo_root`.
            except ValueError:
                rel = fp.name
            # Hash path prefix + bytes so renames or content edits both invalidate cache.
            hasher.update(f"dep:{rel}\n".encode())
            hasher.update(fp.read_bytes())

    return hasher.hexdigest()


def build_cookbook_site(
    *,
    write_pages_fn: Callable[[], int],
    cookbook_dir: Path,
    site_dir: Path,
    cookbook_source_dir: Path,
    repo_root: Path,
    urls: Mapping[str, str],
    force: bool = False,
) -> bool:
    """Build Zensical Cookbook static site into ``site_dir`` with ``.build_hash`` caching.

    Computes a SHA-256 digest over all Cookbook source Markdown files, custom
    tab/page manifests, dbt ``schema.yml`` files, glossary YAML, and generator
    scripts. Skips ``zensical build`` when ``site_dir/index.html`` and
    ``site_dir/.build_hash`` already match unless ``force=True``.

    Args:
        write_pages_fn: Callable hydrating ``docs/``, CSS/JS, and ``zensical.toml``.
        cookbook_dir: Working directory where ``zensical build`` runs.
        site_dir: Nginx-served static HTML output directory.
        cookbook_source_dir: Git-tracked editable Markdown directory.
        repo_root: Repository root containing dbt/glossary/brand sources.
        urls: Mapping of public console URLs embedded into generated pages.
        force: Bypass ``.build_hash`` cache and always rebuild.

    Returns:
        ``True`` if ``zensical build`` ran, or ``False`` if skipped on cache hit.
    """
    # Compute input digest and return early if built site + `.build_hash` already match.
    expected_hash = compute_cookbook_build_hash(cookbook_source_dir, repo_root, urls)
    stamp_path = site_dir / BUILD_HASH_FILENAME
    if (
        # Skip `zensical build` only when not forced and `.build_hash` matches `expected_hash`.
        not force
        and (site_dir / "index.html").is_file()
        and stamp_path.is_file()
        # Compare persisted SHA-256 digest against freshly computed input hash.
        and stamp_path.read_text(encoding="utf-8").strip() == expected_hash
    ):
        print(f"EduOSS Cookbook up-to-date ({expected_hash[:12]}); skipping zensical build.")
        return False

    # Hydrate staged Markdown, CSS/JS, and `zensical.toml`, then locate `zensical` CLI.
    count = write_pages_fn()
    exe_name = "zensical.exe" if os.name == "nt" else "zensical"
    zensical_bin = Path(sys.executable).with_name(exe_name)
    # Fall back to PATH lookup if `zensical` lives outside the active Python `bin/` dir.
    if not zensical_bin.exists():
        zensical_bin = Path(shutil.which("zensical") or exe_name)
    # Build into a temporary `site_stage` dir first so live Nginx readers in `site_dir`
    # never see half-written assets while zensical compiles.
    stage_dir = cookbook_dir / "site_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    # Invoke `zensical build` and assert `site_stage/index.html` was generated.
    subprocess.run([str(zensical_bin), "build"], cwd=cookbook_dir, check=True)
    if not (stage_dir / "index.html").is_file():
        raise RuntimeError(f"Cookbook build succeeded without producing {stage_dir / 'index.html'}")
    # Post-process generated HTML once at build time to brand TOC labels and prevent
    # Zensical's core tab observer from binding to tabs we promote into `.edu-rcard` cards.
    for html_file in stage_dir.rglob("*.html"):
        raw_html = html_file.read_text(encoding="utf-8")
        updated = raw_html
        # Replace hardcoded "On this page" TOC title statically so it never flashes pre-JS.
        if "On this page" in updated:
            updated = updated.replace('aria-label="On this page"', 'aria-label="Topics"').replace(
                '<span class="md-nav__icon md-icon"></span>\n      On this page',
                '<span class="md-nav__icon md-icon"></span>\n      Topics',
            )
        # Rename `tabbed-set`/`data-tabs` so `cookbook-editor.js` owns card conversion cleanly.
        if 'class="tabbed-set' in updated:
            updated = updated.replace('class="tabbed-set', 'class="edu-tabbed-set').replace(' data-tabs="', ' data-edu-tabs="')
        if updated != raw_html:
            html_file.write_text(updated, encoding="utf-8")
    # Ensure target parent exists before staging the atomic swap into `site_dir`.
    site_dir.parent.mkdir(parents=True, exist_ok=True)
    # Atomic swap via sibling backup so a copy/move failure never leaves nginx without a live site.
    # Note: site_dir may itself be a Docker volume mount point, so swap contents safely if rename fails.
    backup_dir = site_dir.with_name(f".{site_dir.name}.prev")
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    if site_dir.exists():
        # Try fast atomic directory rename; fall back to in-place swap for Docker mount points.
        try:
            os.replace(site_dir, backup_dir)
            os.replace(stage_dir, site_dir)
        except OSError:
            # Restore original site directory if the first `os.replace` succeeded before the second failed.
            if not site_dir.exists() and backup_dir.exists():
                os.replace(backup_dir, site_dir)
            # Recreate empty sibling backup directory for in-place mount-point swap.
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            backup_dir.mkdir(parents=True, exist_ok=True)
            # Replace contents in-place rather than `shutil.rmtree(site_dir)` so Docker
            # named-volume mount points (`cookbook_site`) stay mounted cleanly.
            for child in list(site_dir.iterdir()):
                dst_b = backup_dir / child.name
                shutil.move(str(child), str(dst_b))
            # Copy staged build into `site_dir`, restoring `backup_dir` if copying fails.
            try:
                # Copy newly compiled static HTML/CSS/JS tree from `site_stage` into `site_dir`.
                for item in stage_dir.iterdir():
                    dst = site_dir / item.name
                    # Preserve nested directory trees (`cookbook/`, `assets/`) vs top-level files.
                    if item.is_dir():
                        shutil.copytree(item, dst)
                    else:
                        shutil.copy2(item, dst)
            except Exception:
                # Clear partial contents and move the sibling backup back into `site_dir`.
                for child in list(site_dir.iterdir()):
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                # Restore every backed-up entry before re-raising the copy error.
                for b_item in backup_dir.iterdir():
                    shutil.move(str(b_item), str(site_dir / b_item.name))
                raise
    else:
        # Move freshly staged Cookbook build directly into empty `site_dir` (with copy fallback).
        try:
            os.replace(stage_dir, site_dir)
        except OSError:
            # Ensure destination volume directory exists before copying static files.
            site_dir.mkdir(parents=True, exist_ok=True)
            for item in stage_dir.iterdir():
                dst = site_dir / item.name
                # Copy nested subdirectories (`cookbook/`, `assets/`) or individual files.
                if item.is_dir():
                    shutil.copytree(item, dst)
                else:
                    shutil.copy2(item, dst)
    # Remove sibling backup and temporary stage directory once `site_dir` is live.
    shutil.rmtree(backup_dir, ignore_errors=True)
    # Clean temporary stage folder and record final `.build_hash` stamp.
    shutil.rmtree(stage_dir, ignore_errors=True)
    # Recompute after _write_pages() in case missing editable defaults were hydrated to disk.
    final_hash = compute_cookbook_build_hash(cookbook_source_dir, repo_root, urls)
    stamp_path.write_text(final_hash + "\n", encoding="utf-8")
    print(f"Built Zensical Data Cookbook ({count} pages) -> {site_dir}")
    return True
