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
    r"""Hash all Cookbook inputs (Markdown/manifests, dbt/glossary specs, generator code, and public URLs)."""
    hasher = hashlib.sha256()
    for key in sorted(urls):
        hasher.update(f"url:{key}={urls[key]}\n".encode())

    if cookbook_source_dir.is_dir():
        for fp in sorted(p for p in cookbook_source_dir.rglob("*") if p.is_file()):
            rel = fp.relative_to(cookbook_source_dir).as_posix()
            hasher.update(f"src:{rel}\n".encode())
            hasher.update(fp.read_bytes())

    extra_inputs = [
        repo_root / "03-data-governance" / "glossary" / "higher_ed_business_glossary.yaml",
        repo_root / "04-bi-and-analytics" / "Campus-Data-Literacy-Guide.md",
        repo_root / "03-data-governance" / "Data-Governance-Charter-and-FERPA-Policy.md",
        repo_root / "07-executive-strategy-and-tco" / "Org-Chart-and-Central-IT-RACI.md",
        repo_root / "07-executive-strategy-and-tco" / "3-Year-Modernization-Memo.md",
        repo_root / "07-executive-strategy-and-tco" / "5-Year-TCO-Model.md",
        repo_root / "07-executive-strategy-and-tco" / "HECVAT-4-RFP-Rubric.md",
        repo_root / "06-federal-reporting-accreditation-plan" / "Master-Reporting-Calendar.md",
        repo_root / "01-oltp-olap-and-dba" / "ADR-001-Dual-Server-Lakehouse.md",
        repo_root / "eduoss" / "core" / "brand_tokens.py",
        repo_root / "05-service-delivery-and-pm" / "ticketing" / "build_cookbook.py",
    ]
    kb_sops = repo_root / "05-service-delivery-and-pm" / "kb-sops"
    if kb_sops.is_dir():
        extra_inputs.extend(sorted(kb_sops.glob("*.md")))
        extra_inputs.extend(sorted(kb_sops.glob("*.yaml")))
    models_root = repo_root / "02-elt-and-orchestration" / "university_analytics" / "models"
    if models_root.is_dir():
        extra_inputs.extend(sorted(models_root.rglob("schema.yml")))
    builder_dir = repo_root / "05-service-delivery-and-pm" / "ticketing" / "cookbook_builder"
    if builder_dir.is_dir():
        extra_inputs.extend(sorted(builder_dir.glob("*.py")))
        tmpl_dir = builder_dir / "templates"
        if tmpl_dir.is_dir():
            extra_inputs.extend(sorted(p for p in tmpl_dir.rglob("*") if p.is_file()))

    for fp in extra_inputs:
        if fp.is_file():
            try:
                rel = fp.relative_to(repo_root).as_posix()
            except ValueError:
                rel = fp.name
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
    r"""Build Zensical Cookbook site into `site_dir` unless `.build_hash` matches unchanged inputs.

    Returns True if a build was executed, or False if skipped due to a valid `.build_hash` cache hit.
    """
    expected_hash = compute_cookbook_build_hash(cookbook_source_dir, repo_root, urls)
    stamp_path = site_dir / BUILD_HASH_FILENAME
    if (
        not force
        and (site_dir / "index.html").is_file()
        and stamp_path.is_file()
        and stamp_path.read_text(encoding="utf-8").strip() == expected_hash
    ):
        print(f"EduOSS Cookbook up-to-date ({expected_hash[:12]}); skipping zensical build.")
        return False

    count = write_pages_fn()
    exe_name = "zensical.exe" if os.name == "nt" else "zensical"
    zensical_bin = Path(sys.executable).with_name(exe_name)
    if not zensical_bin.exists():
        zensical_bin = Path(shutil.which("zensical") or exe_name)
    stage_dir = cookbook_dir / "site_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    subprocess.run([str(zensical_bin), "build"], cwd=cookbook_dir, check=True)
    if not (stage_dir / "index.html").is_file():
        raise RuntimeError(f"Cookbook build succeeded without producing {stage_dir / 'index.html'}")
    for html_file in stage_dir.rglob("*.html"):
        raw_html = html_file.read_text(encoding="utf-8")
        updated = raw_html
        if "On this page" in updated:
            updated = updated.replace('aria-label="On this page"', 'aria-label="Topics"').replace(
                '<span class="md-nav__icon md-icon"></span>\n      On this page',
                '<span class="md-nav__icon md-icon"></span>\n      Topics',
            )
        if 'class="tabbed-set' in updated:
            updated = updated.replace('class="tabbed-set', 'class="edu-tabbed-set').replace(' data-tabs="', ' data-edu-tabs="')
        if updated != raw_html:
            html_file.write_text(updated, encoding="utf-8")
    site_dir.parent.mkdir(parents=True, exist_ok=True)
    # Atomic swap via sibling backup so a copy/move failure never leaves nginx without a live site.
    # Note: site_dir may itself be a Docker volume mount point, so swap contents safely if rename fails.
    backup_dir = site_dir.with_name(f".{site_dir.name}.prev")
    if backup_dir.exists():
        shutil.rmtree(backup_dir)
    if site_dir.exists():
        try:
            os.replace(site_dir, backup_dir)
            os.replace(stage_dir, site_dir)
        except OSError:
            if not site_dir.exists() and backup_dir.exists():
                os.replace(backup_dir, site_dir)
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            backup_dir.mkdir(parents=True, exist_ok=True)
            for child in list(site_dir.iterdir()):
                dst_b = backup_dir / child.name
                shutil.move(str(child), str(dst_b))
            try:
                for item in stage_dir.iterdir():
                    dst = site_dir / item.name
                    if item.is_dir():
                        shutil.copytree(item, dst)
                    else:
                        shutil.copy2(item, dst)
            except Exception:
                for child in list(site_dir.iterdir()):
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                for b_item in backup_dir.iterdir():
                    shutil.move(str(b_item), str(site_dir / b_item.name))
                raise
    else:
        try:
            os.replace(stage_dir, site_dir)
        except OSError:
            site_dir.mkdir(parents=True, exist_ok=True)
            for item in stage_dir.iterdir():
                dst = site_dir / item.name
                if item.is_dir():
                    shutil.copytree(item, dst)
                else:
                    shutil.copy2(item, dst)
    shutil.rmtree(backup_dir, ignore_errors=True)
    shutil.rmtree(stage_dir, ignore_errors=True)
    final_hash = compute_cookbook_build_hash(cookbook_source_dir, repo_root, urls)
    stamp_path.write_text(final_hash + "\n", encoding="utf-8")
    print(f"Built Zensical Data Cookbook ({count} pages) -> {site_dir}")
    return True
