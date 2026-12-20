#!/usr/bin/env python3
"""Cross-platform HTML-to-PDF renderer & Chromium/Edge browser discovery."""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def find_chromium_executable(explicit: str | None = None) -> Path | None:
    """Locate Edge, Chrome, or Chromium across macOS, Linux, and Windows."""
    candidates: list[Path] = []
    for raw in (explicit, os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), os.getenv("EDGE_BIN")):
        if raw and raw.strip():
            candidates.append(Path(raw.strip()))

    for name in (
        "msedge",
        "microsoft-edge",
        "microsoft-edge-stable",
        "google-chrome",
        "chromium",
        "chromium-browser",
    ):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    system = platform.system()
    if system == "Darwin":
        candidates.extend(
            [
                Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            ]
        )
    elif system == "Windows":
        for env_key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            base = os.getenv(env_key, "").strip()
            if not base:
                continue
            root = Path(base)
            candidates.extend(
                [
                    root / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                    root / "Google" / "Chrome" / "Application" / "chrome.exe",
                    root / "Chromium" / "Application" / "chrome.exe",
                ]
            )
    else:
        candidates.extend(
            [
                Path("/usr/bin/microsoft-edge"),
                Path("/usr/bin/google-chrome"),
                Path("/usr/bin/chromium"),
                Path("/usr/bin/chromium-browser"),
            ]
        )

    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def render_html_to_pdf(
    html_path: Path,
    pdf_path: Path,
    *,
    executable: str | None = None,
) -> Path:
    """Render an HTML file to PDF via headless Edge/Chrome or Playwright Chromium."""
    src = html_path.resolve()
    dst = pdf_path.resolve()
    if not src.is_file():
        raise FileNotFoundError(f"HTML source not found: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)

    browser_bin = find_chromium_executable(executable)
    if browser_bin is not None:
        subprocess.run(
            [
                str(browser_bin),
                "--headless",
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--print-to-pdf={dst}",
                src.as_uri(),
            ],
            check=True,
        )
        return dst

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "No Edge/Chrome/Chromium binary found on PATH and Playwright is not installed. "
            "Install Microsoft Edge / Chrome or run `uv sync --extra e2e && playwright install chromium`."
        ) from exc

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(src.as_uri(), wait_until="networkidle")
            page.pdf(path=str(dst), print_background=True, prefer_css_page_size=True)
        finally:
            browser.close()
    return dst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render edu-oss Playbook HTML to PDF across macOS/Linux/Windows.")
    parser.add_argument(
        "--input",
        type=Path,
        default=REPO_ROOT / "docs" / "edu-oss-playbook.html",
        help="Input HTML path",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "edu-oss-playbook.pdf",
        help="Output PDF path",
    )
    parser.add_argument("--browser", default=None, help="Explicit Edge/Chrome/Chromium binary path")
    args = parser.parse_args(argv)
    out = render_html_to_pdf(args.input, args.output, executable=args.browser)
    print(f"Rendered PDF -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
