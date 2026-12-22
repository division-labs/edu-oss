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
        repo_root / "scripts" / "brand_tokens.py",
        repo_root / "05-service-delivery-and-pm" / "ticketing" / "build_cookbook.py",
    ]
    kb_sops = repo_root / "05-service-delivery-and-pm" / "kb-sops"
    if kb_sops.is_dir():
        extra_inputs.extend(sorted(kb_sops.glob("*.md")))
    models_root = repo_root / "02-elt-and-orchestration" / "university_analytics" / "models"
    if models_root.is_dir():
        extra_inputs.extend(sorted(models_root.rglob("schema.yml")))
    builder_dir = repo_root / "05-service-delivery-and-pm" / "ticketing" / "cookbook_builder"
    if builder_dir.is_dir():
        extra_inputs.extend(sorted(builder_dir.glob("*.py")))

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
    # Build into a temporary `site_stage` dir first so live Nginx readers in `site_dir`
    # never see half-written assets while zensical compiles.
    stage_dir = cookbook_dir / "site_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    subprocess.run([str(zensical_bin), "build"], cwd=cookbook_dir, check=True)
    site_dir.mkdir(parents=True, exist_ok=True)
    # Replace contents in-place rather than `shutil.rmtree(site_dir)` so Docker
    # named-volume mount points (`cookbook_site`) stay mounted cleanly.
    for child in list(site_dir.iterdir()):
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    for item in stage_dir.iterdir():
        dst = site_dir / item.name
        if item.is_dir():
            shutil.copytree(item, dst)
        else:
            shutil.copy2(item, dst)
    shutil.rmtree(stage_dir, ignore_errors=True)
    # Recompute after _write_pages() in case missing editable defaults were hydrated to disk.
    final_hash = compute_cookbook_build_hash(cookbook_source_dir, repo_root, urls)
    stamp_path.write_text(final_hash + "\n", encoding="utf-8")
    print(f"Built Zensical Data Cookbook ({count} pages) -> {site_dir}")
    return True
