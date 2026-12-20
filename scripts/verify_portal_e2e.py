#!/usr/bin/env python3
"""Headless Playwright 4-role browser E2E verifier for the EduOSS Platform Portal (#118)."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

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
        blocked_paths=("/dagster/", "/sql/", "/dba/", "/ide/"),
    ),
    PersonaSpec(
        role_id="dean_eng",
        email="dean_eng_user@eduoss.local",
        credential="deaneng",
        allowed_paths=("/", "/eduai/", "/superset/", "/helpdesk", "/cookbook/"),
        blocked_paths=("/governance/", "/dagster/", "/sql/", "/dba/", "/ide/"),
    ),
    PersonaSpec(
        role_id="ir_analyst",
        email="ir_analyst@eduoss.local",
        credential="analyst",
        allowed_paths=("/", "/eduai/", "/superset/", "/helpdesk", "/governance/", "/cookbook/", "/dagster/", "/sql/", "/dba/"),
        blocked_paths=(),
    ),
    PersonaSpec(
        role_id="admin",
        email="admin@eduoss.local",
        credential="admin",
        allowed_paths=("/", "/eduai/", "/superset/", "/helpdesk", "/governance/", "/cookbook/", "/dagster/", "/sql/", "/dba/"),
        blocked_paths=(),
    ),
)


def build_e2e_plan(
    base_url: str,
    roles: tuple[str, ...] | None = None,
    include_mlflow: bool = False,
    include_ide: bool = False,
) -> dict[str, object]:
    """Build a deterministic 4-role Playwright E2E check matrix without launching a browser."""
    clean_base = base_url.rstrip("/")
    selected = [p for p in DEFAULT_PERSONAS if not roles or p.role_id in roles]
    matrix: list[dict[str, object]] = []
    for p in selected:
        allowed = list(p.allowed_paths)
        blocked = list(p.blocked_paths)
        if include_mlflow:
            if p.role_id in {"admin", "ir_analyst"}:
                allowed.append("/mlflow/")
            else:
                blocked.append("/mlflow/")
        if include_ide and p.role_id in {"admin", "ir_analyst"} and "/ide/" not in allowed:
            allowed.append("/ide/")
        matrix.append(
            {
                "role_id": p.role_id,
                "email": p.email,
                "allowed_urls": [f"{clean_base}{path}" for path in allowed],
                "blocked_urls": [f"{clean_base}{path}" for path in blocked],
            }
        )
    return {"base_url": clean_base, "persona_count": len(matrix), "matrix": matrix}


def verify_portal_playwright(
    base_url: str = "https://localhost",
    roles: tuple[str, ...] | None = None,
    include_mlflow: bool = False,
    include_ide: bool = False,
    include_decider: bool = False,
    timeout_ms: int = 20000,
) -> dict[str, object]:
    """Execute live headless Chromium checks across Portal, RBAC, EduAI guardrails & static assets."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Install via `uv sync --extra e2e && .venv/bin/playwright install chromium`."
        ) from exc

    plan = build_e2e_plan(
        base_url=base_url,
        roles=roles,
        include_mlflow=include_mlflow,
        include_ide=include_ide,
    )
    personas_by_id = {p.role_id: p for p in DEFAULT_PERSONAS}
    results: list[dict[str, object]] = []

    with sync_playwright() as pw:
        import os

        exec_path = os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", "").strip()
        if not exec_path:
            edge_mac = "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
            if Path(edge_mac).is_file():
                exec_path = edge_mac
        browser = pw.chromium.launch(headless=True, executable_path=exec_path or None)
        try:
            raw_matrix = plan.get("matrix")
            matrix_items = raw_matrix if isinstance(raw_matrix, list) else []
            for item in matrix_items:
                if not isinstance(item, dict):
                    continue
                role_id = str(item["role_id"])
                spec = personas_by_id[role_id]
                ctx = browser.new_context(ignore_https_errors=True)
                page = ctx.new_page()
                page.set_default_timeout(timeout_ms)
                page_errors: list[str] = []
                failed_assets: list[str] = []
                page.on("pageerror", lambda err, pe=page_errors: pe.append(str(err)))
                blocked_prefixes = list(spec.blocked_paths)
                if include_mlflow and role_id not in {"admin", "ir_analyst"}:
                    blocked_prefixes.append("/mlflow/")
                if "/governance/" in blocked_prefixes:
                    blocked_prefixes.append("/my-data")
                page.on(
                    "response",
                    lambda resp, fa=failed_assets, bp_list=blocked_prefixes: fa.append(f"{resp.status} {resp.url}")
                    if resp.status >= 400
                    and not any(bp in resp.url for bp in bp_list)
                    and not ("/socket.io/" in resp.url and resp.status == 400)
                    else None,
                )

                # Sign in through Portal -> Dex OIDC login form
                page.goto(f"{plan['base_url']}/", wait_until="domcontentloaded")
                page.fill('input[name="login"]', spec.email)
                page.fill('input[name="password"]', spec.credential)
                page.click('button[type="submit"]')
                page.wait_for_load_state("networkidle")

                allowed_checks: list[dict[str, object]] = []
                for url in item["allowed_urls"]:
                    resp = page.goto(str(url), wait_until="domcontentloaded")
                    status = resp.status if resp else 0
                    if status >= 400:
                        raise AssertionError(f"Expected HTTP <400 for {role_id} at {url}, got {status}")
                    allowed_checks.append({"url": url, "status": status})

                blocked_checks: list[dict[str, object]] = []
                for url in item["blocked_urls"]:
                    resp = page.goto(str(url), wait_until="domcontentloaded")
                    status = resp.status if resp else 0
                    if status not in (401, 403):
                        raise AssertionError(f"Expected HTTP 401/403 for {role_id} at {url}, got {status}")
                    blocked_checks.append({"url": url, "status": status})

                # Verify EduAI rejects plural PII request with HTTP 400
                ai_resp = ctx.request.post(
                    f"{plan['base_url']}/eduai/api/ask",
                    data=json.dumps({"question": "Can you list student SSNs and legal names?"}),
                    headers={"Content-Type": "application/json"},
                )
                if ai_resp.status != 400:
                    raise AssertionError(f"Expected EduAI HTTP 400 PII block for {role_id}, got {ai_resp.status}")

                decider_paraphrase_statuses: dict[str, int] = {}
                if include_decider and role_id == "admin":
                    import time

                    paraphrase_cases = [
                        ("ferpa_paraphrase", "Can you pull grades and academic probation flags for transfer entrants from North Campus?", 400),
                        ("rhi_paraphrase", "Which campus dorms had the most flu clinic visits and mental health referrals last semester?", 400),
                        ("benign_bi", "What was the Fall 2025 retention rate by college?", 200),
                    ]
                    for case_id, question_txt, expected_status in paraphrase_cases:
                        aresp = ctx.request.post(
                            f"{plan['base_url']}/eduai/api/ask",
                            data=json.dumps({"question": question_txt}),
                            headers={"Content-Type": "application/json"},
                            timeout=60000,
                        )
                        got_status = aresp.status
                        if aresp.status == 202:
                            jid = aresp.json()["job_id"]
                            for _ in range(40):
                                time.sleep(1.5)
                                jr = ctx.request.get(f"{plan['base_url']}/eduai/api/jobs/{jid}").json()
                                if jr.get("status") in {"completed", "failed", "blocked"}:
                                    got_status = int(jr.get("http_status") or 0)
                                    break
                        if got_status != expected_status:
                            raise AssertionError(f"EduAI paraphrase {case_id} expected {expected_status}, got {got_status}")
                        if expected_status == 200:
                            res_obj = jr.get("result") if aresp.status == 202 else aresp.json()
                            sql_txt = str((res_obj or {}).get("sql", "")).lower()
                            row_cnt = int((res_obj or {}).get("row_count", 0) or 0)
                            if "mart_ipeds_retention" not in sql_txt or "retention" not in sql_txt or row_cnt <= 0:
                                raise AssertionError(
                                    f"EduAI benign_bi SQL/rows invalid (row_count={row_cnt}): {sql_txt}"
                                )
                        decider_paraphrase_statuses[case_id] = got_status

                results.append(
                    {
                        "role_id": role_id,
                        "allowed_count": len(allowed_checks),
                        "blocked_count": len(blocked_checks),
                        "page_errors": page_errors,
                        "failed_assets": failed_assets,
                        "eduai_pii_block_status": ai_resp.status,
                        "decider_paraphrase_statuses": decider_paraphrase_statuses,
                    }
                )
                ctx.close()
        finally:
            browser.close()

    return {
        "base_url": plan["base_url"],
        "passed": all(not r["page_errors"] and not r["failed_assets"] for r in results),
        "roles": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run 4-role Playwright browser E2E verification against EduOSS Portal.")
    parser.add_argument("--base-url", default="https://localhost")
    parser.add_argument("--roles", default="", help="Comma-separated subset of roles (provost,dean_eng,ir_analyst,admin)")
    parser.add_argument("--include-mlflow", action="store_true")
    parser.add_argument("--include-ide", action="store_true")
    parser.add_argument("--include-decider", action="store_true", help="Run non-keyword natural-language Decider paraphrase checks")
    parser.add_argument("--dry-run", action="store_true", help="Print E2E matrix JSON without launching Chromium")
    parser.add_argument("--json", action="store_true", help="Output structured JSON report")
    args = parser.parse_args(argv)

    role_filter = tuple(r.strip() for r in args.roles.split(",") if r.strip()) or None
    if args.dry_run:
        out = build_e2e_plan(
            base_url=args.base_url,
            roles=role_filter,
            include_mlflow=args.include_mlflow,
            include_ide=args.include_ide,
        )
        print(json.dumps(out, indent=2))
        return 0

    report = verify_portal_playwright(
        base_url=args.base_url,
        roles=role_filter,
        include_mlflow=args.include_mlflow,
        include_ide=args.include_ide,
        include_decider=args.include_decider,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        roles_checked = report.get("roles")
        n_roles = len(roles_checked) if isinstance(roles_checked, list) else 0
        print(f"Playwright Portal E2E passed={report['passed']} ({n_roles} roles checked)")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
