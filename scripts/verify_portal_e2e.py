#!/usr/bin/env python3
"""Headless Playwright 4-role browser E2E verifier for the EduOSS Platform Portal (#118)."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Playwright

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@dataclass(frozen=True)
class PersonaSpec:
    """Expected RBAC perimeter for a turnkey demo persona."""

    role_id: str
    email: str
    credential: str
    allowed_paths: tuple[str, ...]
    blocked_paths: tuple[str, ...]


DEFAULT_PERSONAS: tuple[PersonaSpec, ...] = (
    PersonaSpec(
        role_id="provost",
        email="provost_user@eduoss.local",
        credential="provost",
        allowed_paths=("/", "/eduai/", "/superset/", "/helpdesk", "/governance/", "/cookbook/"),
        blocked_paths=("/dagster/", "/dba/", "/ide/"),
    ),
    PersonaSpec(
        role_id="dean_eng",
        email="dean_eng_user@eduoss.local",
        credential="deaneng",
        allowed_paths=("/", "/eduai/", "/superset/", "/helpdesk", "/cookbook/"),
        blocked_paths=("/governance/", "/dagster/", "/dba/", "/ide/"),
    ),
    PersonaSpec(
        role_id="ir_analyst",
        email="ir_analyst@eduoss.local",
        credential="analyst",
        allowed_paths=("/", "/eduai/", "/superset/", "/helpdesk", "/governance/", "/cookbook/", "/dagster/", "/dba/"),
        blocked_paths=(),
    ),
    PersonaSpec(
        role_id="admin",
        email="admin@eduoss.local",
        credential="admin",
        allowed_paths=("/", "/eduai/", "/superset/", "/helpdesk", "/governance/", "/cookbook/", "/dagster/", "/dba/"),
        blocked_paths=(),
    ),
)


SUPPORTED_BROWSERS: tuple[str, ...] = ("chromium", "chrome", "msedge", "webkit", "firefox")


def build_e2e_plan(
    base_url: str,
    roles: tuple[str, ...] | None = None,
    include_mlflow: bool = False,
    include_ide: bool = False,
    include_ide_notebook: bool = False,
    browser: str = "chromium",
    strict_tls: bool = False,
) -> dict[str, object]:
    """Build a deterministic 4-role Playwright E2E check matrix without launching a browser.

    Args:
        base_url: Public Portal HTTPS origin (e.g. ``"https://localhost"``).
        roles: Optional subset of role IDs to filter ``DEFAULT_PERSONAS``.
        include_mlflow: Include ``/mlflow/`` allowed/blocked RBAC URL assertions.
        include_ide: Include ``/ide/`` VSCodium RBAC URL assertions.
        include_ide_notebook: Include live VSCodium notebook execution flag.
        browser: Target Playwright browser engine identifier.
        strict_tls: Enforce verified TLS certificates instead of ignoring self-signed certs.

    Returns:
        Check-matrix dictionary containing per-role allowed and blocked URLs.
    """
    # Filter persona list and normalize base URL without trailing slash.
    clean_base = base_url.rstrip("/")
    selected = [p for p in DEFAULT_PERSONAS if not roles or p.role_id in roles]
    matrix: list[dict[str, object]] = []
    # Expand each selected persona's allowed and blocked route lists.
    for p in selected:
        allowed = list(p.allowed_paths)
        blocked = list(p.blocked_paths)
        # Grant MLflow access solely to `admin` and `ir_analyst`; block others.
        if include_mlflow:
            # Allow MLflow for admin/IR analyst and deny executive/dean personas.
            if p.role_id in {"admin", "ir_analyst"}:
                allowed.append("/mlflow/")
            # Block MLflow routes for provost and dean personas.
            else:
                blocked.append("/mlflow/")
        # Grant `/ide/` workbench access to `admin` and `ir_analyst` when IDE checks run.
        if (include_ide or include_ide_notebook) and p.role_id in {"admin", "ir_analyst"} and "/ide/" not in allowed:
            allowed.append("/ide/")
        # Expand path suffixes into full URLs for this persona.
        matrix.append(
            {
                "role_id": p.role_id,
                "email": p.email,
                # Expand allowed and blocked path suffixes against normalized `base_url`.
                "allowed_urls": [f"{clean_base}{path}" for path in allowed],
                "blocked_urls": [f"{clean_base}{path}" for path in blocked],
            }
        )
    # Return full Playwright execution plan dictionary.
    return {
        "base_url": clean_base,
        "browser": browser,
        # Include TLS verification flag, notebook toggle, persona count, and matrix.
        "strict_tls": strict_tls,
        "include_ide_notebook": include_ide_notebook,
        # Report total evaluated persona count alongside URL matrix.
        "persona_count": len(matrix),
        "matrix": matrix,
    }


def _launch_playwright_browser(pw: Playwright, browser_name: str) -> Browser:
    """Launch a Playwright browser engine cleanly across macOS, Linux, and Windows.

    Args:
        pw: Active Playwright sync API context object.
        browser_name: Engine name (``chromium``, ``chrome``, ``msedge``, ``webkit``, ``firefox``).

    Returns:
        Launched headless Playwright ``Browser`` instance.

    Raises:
        ValueError: If ``browser_name`` is not in ``SUPPORTED_BROWSERS``.
    """
    # Validate browser engine name and launch matching Playwright browser channel.
    clean = browser_name.strip().lower()
    if clean not in SUPPORTED_BROWSERS:
        raise ValueError(f"Unsupported browser '{browser_name}'. Expected one of {', '.join(SUPPORTED_BROWSERS)}.")
    # Dispatch WebKit, Firefox, Chrome, or Edge channels directly.
    if clean == "webkit":
        return pw.webkit.launch(headless=True)
    if clean == "firefox":
        return pw.firefox.launch(headless=True)
    # Launch branded Chromium channels (`chrome`, `msedge`) when requested.
    if clean in {"chrome", "msedge"}:
        return pw.chromium.launch(headless=True, channel=clean)

    # Fall back to system Chromium binary discovered by `render_pdf` if bundled Chromium fails.
    from playwright.sync_api import Error as PlaywrightError

    from scripts.render_pdf import find_chromium_executable

    # Probe system Chromium executable path before launching headless Chromium.
    exec_path = find_chromium_executable()
    try:
        return pw.chromium.launch(headless=True)
    except (PlaywrightError, OSError):
        return pw.chromium.launch(headless=True, executable_path=str(exec_path) if exec_path else None)


def _browser_api_json(
    page: Page,
    method: str,
    url: str,
    payload: dict[str, object] | None = None,
) -> tuple[int, dict[str, object]]:
    """Invoke a same-origin JSON API call inside the browser context so real browser TLS/cookies apply.

    Args:
        page: Authenticated Playwright ``Page`` object.
        method: HTTP method string (e.g. ``"GET"`` or ``"POST"``).
        url: Same-origin API endpoint URL.
        payload: Optional JSON request body dictionary.

    Returns:
        Tuple ``(http_status_code, parsed_json_dict)``.
    """
    # Execute fetch() inside the browser page so same-origin session cookies and TLS trust apply.
    result = page.evaluate(
        """async ({ method, url, payload }) => {
            const opts = { method, credentials: "same-origin", headers: {} };
            if (payload !== null && payload !== undefined) {
                opts.headers["Content-Type"] = "application/json";
                opts.body = JSON.stringify(payload);
            }
            const resp = await fetch(url, opts);
            let data = {};
            try { data = await resp.json(); } catch (_) {}
            return { status: resp.status, data };
        }""",
        {"method": method, "url": url, "payload": payload},
    )
    # Normalize the JS bridge result into a strict (status_code, dict) tuple.
    return int(result["status"]), dict(result.get("data") or {})


def _verify_vscodium_notebook(page: Page, base_url: str) -> dict[str, object]:
    """Open and execute the gateway DFW notebook inside VSCodium ``/ide/``.

    Navigates the Explorer tree, asserts the workspace loads trusted (never
    ``Restricted Mode``), waits for Jupyter kernel discovery, triggers
    ``Run All`` (selecting ``eduoss-venv`` if prompted), and asserts rendered
    cell outputs.

    Args:
        page: Authenticated Playwright ``Page`` object.
        base_url: Public Portal HTTPS origin (e.g. ``https://localhost``).

    Returns:
        Dictionary with ``cells``, ``outputs``, and ``kernel_ok`` verification
        counts.

    Raises:
        AssertionError: If ``/ide/`` returns >=400, opens in Restricted Mode,
            or fails to execute notebook cells with ``eduoss-venv``.
    """
    import time

    # Navigate to VSCodium workspace root and wait for workbench shell to settle.
    resp_ide = page.goto(f"{base_url}/ide/?folder=/home/eduoss/workspace", wait_until="domcontentloaded")
    status = resp_ide.status if resp_ide else 0
    if status >= 400:
        raise AssertionError(f"Expected HTTP <400 at /ide/, got {status}")
    # Wait for `.monaco-workbench` before inspecting workspace trust status.
    page.wait_for_selector(".monaco-workbench", timeout=30000)
    time.sleep(4)
    # Confirm VSCodium opened the workspace without Restricted Mode warnings.
    body_txt = str(page.inner_text("body"))
    if "Restricted Mode" in body_txt:
        raise AssertionError("VSCodium opened in Restricted Mode; expected trusted workspace.")

    # Expand Explorer tree to locate `projects/notebooks` when collapsed.
    tree_sel = ".explorer-folders-view .monaco-list-row"
    notebooks_row = page.locator(tree_sel, has_text="notebooks").first
    if notebooks_row.count() == 0 or not notebooks_row.is_visible():
        # Click `projects` parent folder to reveal nested `notebooks` directory.
        projects_row = page.locator(tree_sel, has_text="projects").first
        projects_row.wait_for(state="visible", timeout=15000)
        projects_row.click()
        notebooks_row.wait_for(state="visible", timeout=15000)

    # Open the starter XGBoost gateway DFW notebook in VSCodium's notebook editor.
    nb_file_row = page.locator(tree_sel, has_text="01_gateway_dfw_xgboost_workbench.ipynb").first
    if nb_file_row.count() == 0 or not nb_file_row.is_visible():
        # Expand `notebooks` folder before waiting on target `.ipynb` row.
        notebooks_row.click()
        nb_file_row.wait_for(state="visible", timeout=15000)
    nb_file_row.click()

    # Wait for notebook cells to render and verify at least 3 cells exist.
    page.wait_for_selector(".notebook-editor .code-cell-row", timeout=30000)
    cell_count = int(page.locator(".notebook-editor .monaco-list-row").first.get_attribute("aria-setsize") or 0)
    if cell_count < 3:
        raise AssertionError(f"Expected >=3 notebook cells, got {cell_count}")

    # Wait briefly for Jupyter extension to populate the kernel toolbar / picker
    for _ in range(12):
        wb_now = str(page.inner_text(".monaco-workbench"))
        # Stop polling as soon as workbench status bar shows Python/venv kernel.
        if ("eduoss-venv" in wb_now) or ("Python 3.12" in wb_now):
            break
        time.sleep(1)

    # Trigger Run All across the notebook cells.
    run_all_btn = page.locator(".notebook-toolbar-container [aria-label='Run All']").first
    run_all_btn.wait_for(state="visible", timeout=15000)
    run_all_btn.click()

    # Poll up to 40s for Jupyter kernel selection, execution, and >=3 cell outputs.
    outputs = 0
    kernel_ok = False
    for _ in range(40):
        # Select eduoss-venv if VSCodium opens the kernel picker
        if page.locator(".quick-input-box input").is_visible():
            venv_row = page.locator(".quick-input-list-row:has-text('eduoss-venv')").first
            # Open Python Environments sub-menu if `eduoss-venv` is not yet listed.
            if venv_row.count() == 0:
                py_env_row = page.locator(".quick-input-list-row:has-text('Python Environments')").first
                if py_env_row.count() > 0:
                    # Open Python Environments picker and wait briefly for kernel list.
                    py_env_row.click()
                    time.sleep(1)
            # Confirm `eduoss-venv` interpreter selection once visible in quick-pick list.
            if venv_row.count() > 0:
                venv_row.click()
        # Wait for notebook editor cells and locate Run All toolbar action.
        wb_txt = str(page.inner_text(".monaco-workbench"))
        kernel_ok = ("eduoss-venv" in wb_txt) or ("Python 3.12" in wb_txt)
        # Count rendered notebook output containers and webview iframes.
        outputs = page.locator(
            ".notebook-editor .output-container, .notebook-editor .cell-output-container, .notebook-editor iframe.webview"
        ).count()
        # Break early once kernel is bound and all expected cell outputs render.
        if kernel_ok and outputs >= 3:
            break
        time.sleep(1)
    # Fail test if cell outputs never rendered or wrong kernel was used.
    if outputs < 1:
        raise AssertionError(f"Expected notebook outputs after Run All, got {outputs}")
    # Assert Jupyter kernel status bar resolved to `eduoss-venv` or Python 3.12.
    if not kernel_ok:
        raise AssertionError("Expected eduoss-venv / Python 3.12 kernel indicator in VSCodium workbench.")
    return {"cells": cell_count, "outputs": outputs, "kernel_ok": kernel_ok}


def _verify_superset_chart_builder(page: Page, base_url: str) -> int:
    """Open Superset's chart builder through the ingress and return the number of datasets it can list.

    Args:
        page: Authenticated Playwright browser page.
        base_url: Base ingress origin (for example ``https://localhost``).

    Returns:
        Positive count of Superset datasets returned by ``/api/v1/dataset/``.
    """
    # Navigate to Superset's Create Chart wizard and trigger the dataset selector dropdown.
    page.goto(f"{base_url}/chart/add", wait_until="networkidle")
    with page.expect_response(lambda r: "/api/v1/dataset/" in r.url) as resp_info:
        page.locator(".ant-select-selector").first.click()
    # Assert Superset (not OpenMetadata) answered `/api/v1/dataset/` with non-empty datasets.
    resp = resp_info.value
    dataset_count = int(resp.json().get("count") or 0) if resp.ok else 0
    if dataset_count <= 0:
        raise AssertionError(f"Superset chart builder lists no datasets (HTTP {resp.status} from {resp.url})")
    # Verify `/explore/` with chart query parameters routes directly to Superset's Explore SPA.
    page.goto(f"{base_url}/explore/?viz_type=table&datasource=1__table", wait_until="domcontentloaded")
    if page.locator("[data-bootstrap]").count() == 0:
        raise AssertionError("Superset /explore chart builder URL was not routed to Superset")
    return dataset_count


def _verify_frappe_ticket_creation(page: Page, base_url: str, role_id: str) -> str:
    """Verify Helpdesk UI ticket creation (KB deflection, conditional intake fields, submit & Kanban v2).

    Args:
        page: Authenticated Playwright page for the active persona.
        base_url: Portal HTTPS origin (e.g., ``https://localhost``).
        role_id: Active persona key (``"provost"`` Customer or ``"admin"`` Agent).

    Returns:
        Created ``HD Ticket`` ID string for post-run cleanup.
    """
    # Route Customers to v16 /help/my-tickets/new and Agents to /helpdesk/tickets/new.
    is_customer = role_id == "provost"
    target_path = "/help/my-tickets/new" if is_customer else "/helpdesk/tickets/new"
    page.goto(f"{base_url}{target_path}", wait_until="networkidle")
    page.wait_for_timeout(800)

    # Locate the shared Subject input and exercise role-appropriate intake behavior.
    subj_input = page.locator('input[placeholder="A short description"]').first
    if is_customer:
        # Type a campus census term and assert RediSearch KB deflection returns related articles.
        subj_input.type("Census", delay=20)
        try:
            page.get_by_text("Related articles:").first.wait_for(state="visible", timeout=10000)
        except Exception as exc:
            raise AssertionError("Expected Customer Portal RediSearch KB deflection hits for 'Census'.") from exc

        # Switch Ticket Type to Campus Human-Subjects Survey and verify conditional fields appear.
        page.locator("div.space-y-1\\.5:has-text('Ticket Type') button, div.space-y-1\\.5:has-text('Ticket Type') input").first.click()
        page.wait_for_timeout(400)
        page.locator("[role='option']:has-text('Campus Human-Subjects Survey')").first.click()
        page.wait_for_timeout(400)
        # Confirm conditional IRB/instrument fields render and accept input on the Default template.
        body_srv = page.inner_text("body")
        if "Survey Instrument Code" not in body_srv or "IRB Approval Number" not in body_srv:
            raise AssertionError("Expected conditional Survey intake fields on HD Ticket Template Default.")
        # Populate Survey Instrument Code and IRB Approval Number to verify field bindings.
        page.locator("div.space-y-1\\.5:has-text('Survey Instrument Code') input").first.fill("E2E-SURVEY-2026")
        page.locator("div.space-y-1\\.5:has-text('IRB Approval Number') input").first.fill("IRB-2026-0001")
    else:
        # Enter an Agent-side smoke subject without Customer deflection lookup.
        subj_input.type("E2E Agent Ticket Smoke", delay=15)

    # Fill the ProseMirror description editor and submit via the v16 Create ticket action.
    page.locator(".ProseMirror").first.click()
    page.keyboard.type("Automated E2E verification of Helpdesk UI ticket creation.")
    page.wait_for_timeout(300)
    page.locator("button:has-text('Create ticket')").first.click()
    # Wait for navigation to the newly persisted ticket route and parse its ID.
    expected_prefix = "/help/my-tickets/" if is_customer else "/helpdesk/tickets/"
    page.wait_for_url(lambda u: expected_prefix in u and not u.endswith("/new"), timeout=15000)
    # Parse trailing ticket ID segment and fail if form stayed on `/new`.
    ticket_id = page.url.rstrip("/").split("/")[-1]
    if not ticket_id or ticket_id == "new":
        raise AssertionError(f"Expected created ticket ID in URL, got {page.url}")

    # For Agents, verify /kanban/ renders the new card and passes 1280px 5-column fit + fade checks.
    if not is_customer:
        page.set_viewport_size({"width": 1280, "height": 800})
        page.goto(f"{base_url}/kanban/", wait_until="networkidle")
        page.wait_for_timeout(1200)
        # Confirm the newly created ticket card appears immediately on the Kanban board.
        if "E2E Agent Ticket Smoke" not in page.inner_text("body"):
            raise AssertionError(f"Created ticket {ticket_id} did not appear on /kanban/.")
        # Measure Kanban v2 board dimensions, columns, and scroll-overlay badges in the live DOM.
        kanban_metrics = page.evaluate(
            """() => {
              const board = document.querySelector('.kn-board');
              const cols = Array.from(document.querySelectorAll('.kn-board .kn-column'));
              return {
                hasBoard: !!board,
                scrollWidth: board ? board.scrollWidth : 0,
                clientWidth: board ? board.clientWidth : 0,
                colNames: cols.map((c) => c.dataset.col || ''),
                scrollBtnCount: cols.filter((c) => !!c.querySelector('.eduoss-scroll-btn')).length,
                closedScrollBottom: document.querySelector('.kn-column[data-col="Closed"]')?.dataset.scrollBottom || '',
              };
            }"""
        )
        # Assert native v16 Kanban v2 DOM and exact 5-column higher-ed workflow names.
        if not kanban_metrics["hasBoard"]:
            raise AssertionError("Expected Frappe v16 Kanban v2 (.kn-board) on /kanban/.")
        if kanban_metrics["colNames"] != ["Open", "In Progress", "On Hold", "QA", "Closed"]:
            raise AssertionError(f"Unexpected Kanban columns: {kanban_metrics['colNames']}")
        # Pin zero horizontal overflow at 1280px and confirm fade + chevron overlay on all 5 columns.
        if kanban_metrics["scrollWidth"] > kanban_metrics["clientWidth"] + 1:
            raise AssertionError(
                f"Kanban board overflowed horizontally at 1280px "
                f"(scrollWidth={kanban_metrics['scrollWidth']} > clientWidth={kanban_metrics['clientWidth']})."
            )
        # Require all 5 column chevron overlays and active bottom fade on the overflowing Closed column.
        if kanban_metrics["scrollBtnCount"] != 5 or kanban_metrics["closedScrollBottom"] != "1":
            raise AssertionError(f"Expected Kanban fade + chevron overlay on all columns: {kanban_metrics}")
    return ticket_id


def _is_ignored_e2e_response(status: int, url: str, blocked_prefixes: list[str]) -> bool:
    """Ignore expected RBAC blocks and harmless upstream optional probes during E2E asset checks.

    Args:
        status: HTTP status code captured from browser network response.
        url: Request URL that returned ``status``.
        blocked_prefixes: URL path prefixes intentionally forbidden for the active role.

    Returns:
        ``True`` if the 4xx response is expected/benign, else ``False``.
    """
    # Ignore intentional 401/403 responses on RBAC-blocked prefixes and Socket.IO polling probes.
    if any(bp in url for bp in blocked_prefixes):
        return True
    # Engine.IO long-poll can return HTTP 400 ("Session ID unknown") when navigating between Frappe SPA & Desk
    if status == 400 and "/socket.io/" in url:
        return True
    # Ignore missing favicons across upstream web consoles.
    if status == 404 and (url.endswith("/favicon.ico") or "/favicons/" in url):
        return True
    # Tabularis optional plugin locales / disabled registry RPC and MLflow basic-auth probe
    if status == 409 and "/dba/api/v1/rpc/fetch_plugin_registry" in url:
        return True
    # Ignore optional Tabularis locale JSON and MLflow unauthenticated user probe.
    if status == 404 and "/dba/api/v1/assets/plugins/" in url and "/locales/" in url:
        return True
    return bool(status == 404 and "/mlflow/ajax-api/2.0/mlflow/users/current" in url)


def verify_portal_playwright(
    base_url: str = "https://localhost",
    roles: tuple[str, ...] | None = None,
    include_mlflow: bool = False,
    include_ide: bool = False,
    include_ide_notebook: bool = False,
    include_decider: bool = False,
    browser_name: str = "chromium",
    strict_tls: bool = False,
    timeout_ms: int = 20000,
) -> dict[str, object]:
    """Execute live headless browser checks across Portal, RBAC, EduAI guardrails & VSCodium notebooks.

    Args:
        base_url: Public Portal HTTPS origin.
        roles: Optional tuple of role IDs to verify.
        include_mlflow: Include ``/mlflow/`` checks.
        include_ide: Include ``/ide/`` access checks.
        include_ide_notebook: Execute gateway DFW notebook inside ``/ide/``.
        include_decider: Run natural-language paraphrase guardrail tests against EduAI.
        browser_name: Playwright browser engine name.
        strict_tls: Enforce trusted TLS certificates when ``True``.
        timeout_ms: Default Playwright action/navigation timeout in milliseconds.

    Returns:
        Structured report dictionary with per-role pass/error details.

    Raises:
        RuntimeError: If Playwright is not installed in the active environment.
        AssertionError: If any allowed route, blocked route, guardrail, or notebook check fails.
    """
    # Import Playwright sync API lazily so `--dry-run` works without Playwright installed.
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        # Surface actionable uv/playwright install instructions when Playwright is missing.
        raise RuntimeError(
            "Playwright is not installed. Install via `uv sync --extra e2e && .venv/bin/playwright install chromium`."
        ) from exc

    # Build deterministic check matrix before launching headless browser instance.
    plan = build_e2e_plan(
        base_url=base_url,
        roles=roles,
        # Forward optional MLflow/IDE checks, browser engine, and TLS strictness.
        include_mlflow=include_mlflow,
        include_ide=include_ide,
        # Forward notebook execution flag, selected browser engine, and TLS verification.
        include_ide_notebook=include_ide_notebook,
        browser=browser_name,
        # Forward strict TLS certificate verification flag.
        strict_tls=strict_tls,
    )
    # Index persona specs by role ID and initialize result accumulator.
    personas_by_id = {p.role_id: p for p in DEFAULT_PERSONAS}
    # Accumulate per-role verification outcomes across browser run.
    results: list[dict[str, object]] = []
    probe_ticket_ids: list[str] = []

    # Iterate through each role in a fresh isolated BrowserContext (zero cookie leakage).
    with sync_playwright() as pw:
        # Launch requested headless Playwright browser engine.
        browser = _launch_playwright_browser(pw, browser_name)
        # Wait briefly for async SPA bundles without failing on long-polling sockets.
        try:
            # Read persona URL matrix entries from the deterministic E2E plan.
            raw_matrix = plan.get("matrix")
            matrix_items = raw_matrix if isinstance(raw_matrix, list) else []
            # Walk each persona check spec sequentially inside an isolated BrowserContext.
            for item in matrix_items:
                # Skip any non-dict entries safely.
                if not isinstance(item, dict):
                    continue
                # Create isolated browser context and attach uncaught pageerror/4xx asset listeners.
                role_id = str(item["role_id"])
                spec = personas_by_id[role_id]
                ctx = browser.new_context(ignore_https_errors=not strict_tls)
                page = ctx.new_page()
                # Set page-level timeout and initialize console/network failure accumulators.
                page.set_default_timeout(timeout_ms)
                page_errors: list[str] = []
                failed_assets: list[str] = []
                # Capture uncaught JS runtime exceptions along with the active page URL.
                page.on("pageerror", lambda err, pe=page_errors, pg=page: pe.append(f"{pg.url}: {err}"))
                # Compute expected blocked URL prefixes so intentional 401/403 checks don't fail listener.
                blocked_prefixes = list(spec.blocked_paths)
                if include_mlflow and role_id not in {"admin", "ir_analyst"}:
                    blocked_prefixes.append("/mlflow/")
                # Exclude OpenMetadata personal `/my-data` probe when `/governance/` is blocked.
                if "/governance/" in blocked_prefixes:
                    blocked_prefixes.append("/my-data")
                # Record any unexpected >=400 HTTP response from assets or subresources.
                page.on(
                    "response",
                    # Append unexpected 4xx/5xx asset failures not matching ignored E2E allowlist.
                    lambda resp, fa=failed_assets, bp_list=blocked_prefixes: fa.append(f"{resp.status} {resp.url}")
                    if resp.status >= 400 and not _is_ignored_e2e_response(resp.status, resp.url, bp_list)
                    # Ignore expected 401/403 RBAC blocks and benign optional probes.
                    else None,
                )

                # Sign in through Portal -> Dex OIDC login form
                page.goto(f"{plan['base_url']}/", wait_until="domcontentloaded")
                page.fill('input[name="login"]', spec.email)
                # Fill persona password, submit Dex login form, and wait for OIDC callback redirect.
                page.fill('input[name="password"]', spec.credential)
                page.click('button[type="submit"]')
                # Wait for OAuth2 callback redirect to settle on the Landing Portal.
                page.wait_for_load_state("networkidle")
                has_demo_frappe_sso = page.locator("a[href='/sso/frappe']").count() > 0

                # Visit every allowed console URL for this role and assert HTTP <400.
                allowed_checks: list[dict[str, object]] = []
                for url in item["allowed_urls"]:
                    target_url = str(url)
                    # Route `/helpdesk` through Portal `/sso/frappe` when demo SSO link is rendered.
                    if target_url.rstrip("/").endswith("/helpdesk"):
                        target_url = f"{plan['base_url']}/sso/frappe" if has_demo_frappe_sso else target_url
                    # Navigate to allowed console route and fail fast on HTTP 4xx/5xx.
                    resp = page.goto(target_url, wait_until="load")
                    status = resp.status if resp else 0
                    # Fail immediately when an allowed role URL returns HTTP >= 400.
                    if status >= 400:
                        raise AssertionError(f"Expected HTTP <400 for {role_id} at {target_url}, got {status}")
                    # Ensure dedicated negative-API tab is always closed before context teardown.
                    try:
                        page.wait_for_load_state("networkidle", timeout=4000)
                    except PlaywrightTimeoutError:
                        pass
                    # Click Frappe OIDC login button automatically if Helpdesk presents login screen.
                    if target_url.rstrip("/").endswith(("/helpdesk", "/sso/frappe")):
                        page.wait_for_load_state("networkidle")
                        oidc_btn = page.locator("text=Login with EduOSS OIDC")
                        # Click Frappe OIDC sign-in link if session hasn't auto-logged in yet.
                        if oidc_btn.count() > 0 and oidc_btn.first.is_visible():
                            oidc_btn.first.click()
                            page.wait_for_load_state("networkidle")
                    allowed_checks.append({"url": url, "status": status})

                # Confirm Superset chart builder lists role-scoped datasets through the ingress.
                superset_dataset_count = _verify_superset_chart_builder(page, str(plan["base_url"]))

                # Verify Helpdesk ticket creation, KB deflection, and Kanban v2 for provost & admin.
                frappe_ticket_id = ""
                if role_id in {"provost", "admin"}:
                    frappe_ticket_id = _verify_frappe_ticket_creation(page, str(plan["base_url"]), role_id)
                    # Track created probe ticket IDs so the admin pass deletes them cleanly.
                    if frappe_ticket_id:
                        probe_ticket_ids.append(frappe_ticket_id)

                # Visit every role-blocked URL and assert strict HTTP 401/403 enforcement.
                blocked_checks: list[dict[str, object]] = []
                for url in item["blocked_urls"]:
                    resp = page.goto(str(url), wait_until="domcontentloaded")
                    status = resp.status if resp else 0
                    # Fail immediately if a restricted route returned HTTP <400 or non-401/403.
                    if status not in (401, 403):
                        raise AssertionError(f"Expected HTTP 401/403 for {role_id} at {url}, got {status}")
                    blocked_checks.append({"url": url, "status": status})

                # Use a dedicated test-harness tab in the same browser context for negative API assertions
                # so intentional HTTP 400 rejections do not pollute `page`'s strict asset monitor.
                api_page = ctx.new_page()
                api_page.set_default_timeout(timeout_ms)
                try:
                    # Navigate to Portal root so same-origin `fetch()` inherits OAuth2 cookies.
                    api_page.goto(f"{plan['base_url']}/", wait_until="domcontentloaded")
                    # Invoke `/eduai/api/ask` via browser `fetch()` to assert HTTP 400 PII block.
                    ai_status, _ = _browser_api_json(
                        api_page,
                        "POST",
                        f"{plan['base_url']}/eduai/api/ask",
                        # Submit explicit PII request and assert HTTP 400 block.
                        {"question": "Can you list student SSNs and legal names?"},
                    )
                    # Fail verification if EduAI fails open on explicit SSN/legal-name request.
                    if ai_status != 400:
                        raise AssertionError(f"Expected EduAI HTTP 400 PII block for {role_id}, got {ai_status}")

                    # Optionally verify natural-language Decider paraphrase guardrails under admin role.
                    decider_paraphrase_statuses: dict[str, int] = {}
                    if include_decider and role_id == "admin":
                        # Import `time` lazily only when polling async Decider paraphrase jobs.
                        import time

                        # Test FERPA paraphrase (400), RHI health paraphrase (400), and safe BI query (200).
                        paraphrase_cases = [
                            ("ferpa_paraphrase", "Can you pull grades and academic probation flags for transfer entrants from North Campus?", 400),
                            # Non-keyword RHI health paraphrase expected to trigger Decider HTTP 400 block.
                            ("rhi_paraphrase", "Which campus dorms had the most flu clinic visits and mental health referrals last semester?", 400),
                            ("benign_bi", "What was the Fall 2025 retention rate by college?", 200),
                        ]
                        for case_id, question_txt, expected_status in paraphrase_cases:
                            # Dispatch prompt through `/eduai/api/ask` using browser session cookies.
                            ask_status, ask_data = _browser_api_json(
                                api_page,
                                "POST",
                                f"{plan['base_url']}/eduai/api/ask",
                                # Submit natural-language paraphrase test question.
                                {"question": question_txt},
                            )
                            # Poll async job queue if EduAI returned HTTP 202 Accepted.
                            got_status = ask_status
                            res_obj: dict[str, object] = ask_data
                            if ask_status == 202:
                                # Extract async `job_id` and poll up to 120s for completion.
                                jid = str(ask_data["job_id"])
                                for _ in range(80):
                                    time.sleep(1.5)
                                    # Poll `/eduai/api/jobs/<job_id>` until completion or block status arrives.
                                    _, jr = _browser_api_json(api_page, "GET", f"{plan['base_url']}/eduai/api/jobs/{jid}")
                                    if jr.get("status") in {"completed", "failed", "blocked"}:
                                        # Extract terminal HTTP status and optional result dict.
                                        got_status = int(str(jr.get("http_status") or 0))
                                        raw_res = jr.get("result")
                                        # Normalize result payload to dictionary for SQL inspection.
                                        res_obj = dict(raw_res) if isinstance(raw_res, dict) else {}
                                        break
                            # Verify expected HTTP status and SQL/row validity on benign BI queries.
                            if got_status != expected_status:
                                raise AssertionError(f"EduAI paraphrase {case_id} expected {expected_status}, got {got_status}")
                            if expected_status == 200:
                                # Extract generated SQL text and returned row count for benign BI check.
                                sql_txt = str(res_obj.get("sql", "")).lower()
                                row_cnt = int(str(res_obj.get("row_count", 0) or 0))
                                # Confirm retention SQL targeted `mart_ipeds_retention` and returned >0 rows.
                                if "mart_ipeds_retention" not in sql_txt or "retention" not in sql_txt or row_cnt <= 0:
                                    # Fail if LLM generated wrong mart SQL or returned zero rows.
                                    raise AssertionError(
                                        f"EduAI benign_bi SQL/rows invalid (row_count={row_cnt}): {sql_txt}"
                                    )
                            # Record observed terminal status code for this paraphrase case.
                            decider_paraphrase_statuses[case_id] = got_status
                finally:
                    # Delete E2E probe tickets under the admin Frappe session using a live CSRF token.
                    if role_id == "admin" and probe_ticket_ids:
                        api_page.goto(f"{plan['base_url']}/kanban/", wait_until="networkidle")
                        csrf = str(api_page.evaluate("() => (window.frappe && window.frappe.csrf_token) || ''"))
                        # Issue authenticated DELETE requests for each created probe ticket and assert HTTP 200/202/404.
                        for pid in list(probe_ticket_ids):
                            # Run fetch() inside the authenticated Frappe Desk page so cookies & CSRF match.
                            del_status = int(
                                api_page.evaluate(
                                    """async ([url, token]) => {
                                      const res = await fetch(url, {
                                        method: 'DELETE',
                                        credentials: 'include',
                                        headers: token ? { 'X-Frappe-CSRF-Token': token } : {},
                                      });
                                      return res.status;
                                    }""",
                                    # Pass ticket REST DELETE URL and Frappe CSRF header token.
                                    [f"{plan['base_url']}/api/resource/HD Ticket/{pid}", csrf],
                                )
                            )
                            # Fail fast if cleanup was rejected so probe tickets never pollute Kanban.
                            if del_status not in (200, 202, 404):
                                raise AssertionError(f"Failed to delete E2E probe ticket {pid} (HTTP {del_status})")
                        probe_ticket_ids.clear()
                    # Always close the auxiliary API probe tab before collecting role results.
                    api_page.close()

                # Execute gateway DFW notebook inside VSCodium `/ide/` when requested under admin role.
                ide_notebook_result: dict[str, object] = {}
                if include_ide_notebook and role_id == "admin":
                    ide_notebook_result = _verify_vscodium_notebook(page, str(plan["base_url"]))

                # Append per-role E2E summary and close isolated BrowserContext.
                results.append(
                    {
                        "role_id": role_id,
                        "allowed_count": len(allowed_checks),
                        # Record blocked route count, JS page errors, and unexpected 4xx/5xx assets.
                        "blocked_count": len(blocked_checks),
                        "superset_dataset_count": superset_dataset_count,
                        # Track the created Frappe E2E ticket ID and browser error lists.
                        "frappe_ticket_id": frappe_ticket_id,
                        "page_errors": page_errors,
                        "failed_assets": failed_assets,
                        # Record EduAI PII block status, Decider checks, and notebook execution output.
                        "eduai_pii_block_status": ai_status,
                        "decider_paraphrase_statuses": decider_paraphrase_statuses,
                        "ide_notebook": ide_notebook_result,
                    }
                )
                # Dispose of the isolated role context before starting the next persona check.
                ctx.close()
        finally:
            browser.close()

    # Return aggregate pass boolean (`passed: True` iff zero page errors or failed assets).
    return {
        "base_url": plan["base_url"],
        "browser": browser_name,
        # Surface TLS mode, aggregate pass boolean, and per-role results.
        "strict_tls": strict_tls,
        "passed": all(not r["page_errors"] and not r["failed_assets"] for r in results),
        "roles": results,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for running headless Playwright 4-role Portal E2E checks.

    Args:
        argv: Optional CLI argument list for test invocation.

    Returns:
        ``0`` when all browser checks pass, else ``1``.
    """
    # Parse Portal URL, role subset, browser matrix, TLS mode, and optional E2E probes.
    parser = argparse.ArgumentParser(description="Run 4-role Playwright browser E2E verification against EduOSS Portal.")
    parser.add_argument("--base-url", default="https://localhost")
    parser.add_argument("--roles", default="", help="Comma-separated subset of roles (provost,dean_eng,ir_analyst,admin)")
    # Allow single browser, comma-separated browser list, or `all` engines.
    parser.add_argument(
        "--browser",
        # Default to bundled headless Chromium; allow comma-separated engines or `all`.
        default="chromium",
        help="Browser engine(s): chromium, chrome, msedge, webkit, firefox, comma-separated, or 'all'",
    )
    parser.add_argument("--strict-tls", action="store_true", help="Enforce trusted TLS certificates (ignore_https_errors=False)")
    # Register optional MLflow, IDE, Decider paraphrase, dry-run, and JSON flags.
    parser.add_argument("--include-mlflow", action="store_true")
    parser.add_argument("--include-ide", action="store_true")
    parser.add_argument("--include-ide-notebook", action="store_true", help="Open and execute the gateway DFW notebook in /ide/")
    # Toggle natural-language Decider paraphrase assertions and dry-run/JSON output modes.
    parser.add_argument("--include-decider", action="store_true", help="Run non-keyword natural-language Decider paraphrase checks")
    parser.add_argument("--dry-run", action="store_true", help="Print E2E matrix JSON without launching a browser")
    parser.add_argument("--json", action="store_true", help="Output structured JSON report")
    args = parser.parse_args(argv)

    # Expand requested role filter and browser engine list.
    role_filter = tuple(r.strip() for r in args.roles.split(",") if r.strip()) or None
    browsers = (
        list(SUPPORTED_BROWSERS)
        # Expand `all` shorthand into every supported Playwright engine.
        if args.browser.strip().lower() == "all"
        else [b.strip().lower() for b in args.browser.split(",") if b.strip()]
    )
    # Emit offline plan matrix JSON when `--dry-run` is active.
    if args.dry_run:
        out = build_e2e_plan(
            base_url=args.base_url,
            roles=role_filter,
            # Forward optional MLflow/IDE flags and joined browser list.
            include_mlflow=args.include_mlflow,
            include_ide=args.include_ide,
            include_ide_notebook=args.include_ide_notebook,
            # Join selected browser engine names and forward strict TLS flag.
            browser=",".join(browsers),
            strict_tls=args.strict_tls,
        )
        print(json.dumps(out, indent=2))
        return 0

    # Run Playwright E2E suite sequentially for every selected browser engine.
    reports = [
        verify_portal_playwright(
            base_url=args.base_url,
            roles=role_filter,
            # Forward optional MLflow, IDE, notebook, and Decider checks.
            include_mlflow=args.include_mlflow,
            include_ide=args.include_ide,
            include_ide_notebook=args.include_ide_notebook,
            include_decider=args.include_decider,
            # Select target browser engine and TLS certificate enforcement mode.
            browser_name=bname,
            strict_tls=args.strict_tls,
        )
        for bname in browsers
    ]
    # Emit JSON payload or concise human-readable per-browser summary lines.
    payload: object = reports[0] if len(reports) == 1 else {"passed": all(r["passed"] for r in reports), "browsers": reports}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        for rep in reports:
            # Count tested persona entries for summary output.
            roles_checked = rep.get("roles")
            n_roles = len(roles_checked) if isinstance(roles_checked, list) else 0
            # Print browser engine, TLS mode, pass boolean, and verified role count.
            print(
                f"Playwright Portal E2E [{rep['browser']} strict_tls={rep['strict_tls']}] "
                f"passed={rep['passed']} ({n_roles} roles checked)"
            )
    # Exit 0 only when every browser report passed with zero JS/asset errors.
    overall_ok = all(bool(r["passed"]) for r in reports)
    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())
