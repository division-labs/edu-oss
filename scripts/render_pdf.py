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
    """Locate Edge, Chrome, or Chromium across macOS, Linux, and Windows.

    Args:
        explicit: Optional explicit browser executable path override.

    Returns:
        First existing executable ``Path``, or ``None`` if no system browser is found.
    """
    # Prioritize explicit CLI/env overrides before probing PATH and OS install directories.
    candidates: list[Path] = []
    for raw in (explicit, os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"), os.getenv("EDGE_BIN")):
        if raw and raw.strip():
            candidates.append(Path(raw.strip()))

    # Probe standard Chromium-family binary names on `PATH`.
    for name in (
        "msedge",
        # Linux/macOS Edge and Google Chrome binary names on `PATH`.
        "microsoft-edge",
        "microsoft-edge-stable",
        # Standard Google Chrome and open-source Chromium CLI names.
        "google-chrome",
        "chromium",
        "chromium-browser",
    ):
        # Resolve executable on `PATH` and append when discovered.
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    # Append OS-specific default application bundle / Program Files install locations.
    system = platform.system()
    if system == "Darwin":
        # Probe standard macOS `.app` bundle binary paths for Edge, Chrome, and Chromium.
        candidates.extend(
            [
                Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
                # macOS Google Chrome and open-source Chromium app bundle binaries.
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            ]
        )
    elif system == "Windows":
        # Inspect standard 32/64-bit Program Files and LocalAppData install roots.
        for env_key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            base = os.getenv(env_key, "").strip()
            # Skip unset Windows environment roots cleanly.
            if not base:
                continue
            root = Path(base)
            # Check Edge, Chrome, and Chromium executables under each Windows base root.
            candidates.extend(
                [
                    root / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                    root / "Google" / "Chrome" / "Application" / "chrome.exe",
                    root / "Chromium" / "Application" / "chrome.exe",
                ]
            )
    else:
        # Check common Linux `/usr/bin/*` locations when `PATH` is minimal.
        candidates.extend(
            [
                Path("/usr/bin/microsoft-edge"),
                # Standard Linux distro package paths for Chrome and Chromium.
                Path("/usr/bin/google-chrome"),
                Path("/usr/bin/chromium"),
                Path("/usr/bin/chromium-browser"),
            ]
        )

    # Return the first candidate path that resolves to an actual file.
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
    """Render an HTML file to PDF via headless Edge/Chrome or Playwright Chromium.

    Args:
        html_path: Source HTML file path.
        pdf_path: Destination PDF file path.
        executable: Optional explicit Chromium/Edge binary override.

    Returns:
        Resolved output PDF ``Path``.

    Raises:
        FileNotFoundError: If ``html_path`` does not exist.
        RuntimeError: If neither a system browser nor Playwright Chromium is available.
    """
    # Resolve source/output paths, verify HTML input exists, and create parent dir.
    src = html_path.resolve()
    dst = pdf_path.resolve()
    if not src.is_file():
        raise FileNotFoundError(f"HTML source not found: {src}")
    # Ensure parent output directory exists before spawning headless browser.
    dst.parent.mkdir(parents=True, exist_ok=True)

    # Prefer fast system Edge/Chrome `--print-to-pdf` when available.
    browser_bin = find_chromium_executable(executable)
    if browser_bin is not None:
        # Execute headless browser CLI to print HTML URI straight to `dst`.
        subprocess.run(
            [
                str(browser_bin),
                "--headless",
                # Disable GPU & browser print headers/footers to honor CSS `@page` rules.
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--print-to-pdf={dst}",
                src.as_uri(),
            ],
            # Abort with CalledProcessError if headless print fails.
            check=True,
        )
        return dst

    # Fall back to Playwright Chromium when no OS browser executable is installed.
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        # Surface actionable install guidance when both system browser and Playwright are absent.
        raise RuntimeError(
            "No Edge/Chrome/Chromium binary found on PATH and Playwright is not installed. "
            "Install Microsoft Edge / Chrome or run `uv sync --extra e2e && playwright install chromium`."
        ) from exc

    # Render via Playwright preserving CSS `@page` margins and background graphics.
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            # Wait for network/fonts to settle before exporting CSS-sized PDF.
            page = browser.new_page()
            page.goto(src.as_uri(), wait_until="networkidle")
            # Export PDF honoring CSS `@page` size and background colors.
            page.pdf(path=str(dst), print_background=True, prefer_css_page_size=True)
        # Close headless browser even if PDF rendering raises an error.
        finally:
            browser.close()
    return dst


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and render the Playbook HTML into a print-ready PDF.

    Args:
        argv: Optional CLI argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code ``0``.
    """
    # Configure `--input`, `--output`, and optional `--browser` CLI flags.
    parser = argparse.ArgumentParser(description="Render edu-oss Playbook HTML to PDF across macOS/Linux/Windows.")
    parser.add_argument(
        "--input",
        # Default source is the unified EduOSS architectural playbook HTML.
        type=Path,
        default=REPO_ROOT / "docs" / "edu-oss-playbook.html",
        help="Input HTML path",
    )
    # Default output PDF sits at repository root (`edu-oss-playbook.pdf`).
    parser.add_argument(
        "--output",
        type=Path,
        # Default output target sits at repo root (`edu-oss-playbook.pdf`).
        default=REPO_ROOT / "edu-oss-playbook.pdf",
        help="Output PDF path",
    )
    # Accept optional explicit browser binary override and render PDF.
    parser.add_argument("--browser", default=None, help="Explicit Edge/Chrome/Chromium binary path")
    args = parser.parse_args(argv)
    # Invoke renderer and report generated PDF path.
    out = render_html_to_pdf(args.input, args.output, executable=args.browser)
    print(f"Rendered PDF -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
