#!/usr/bin/env python3
"""Quarterly FERPA, pg_roles/pgaudit, Superset Sandbox, and EduAI audit report (Issue #21)."""

from __future__ import annotations

import argparse
import json
import os
import runpy
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import psycopg2
import requests
from dotenv import load_dotenv

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = REPO_ROOT / "data" / "exports"
BI_DUCKDB_PATH = REPO_ROOT / "data" / "bi" / "university_lakehouse_bi.duckdb"
AUDIT_PATH = REPO_ROOT / "data" / "audit" / "ai_query_audit.jsonl"
EDUAI_WEB_PATH = REPO_ROOT / "04-bi-and-analytics" / "ai_assistant" / "web_app.py"
EDUAI_ENGINE_PATH = REPO_ROOT / "04-bi-and-analytics" / "ai_assistant" / "eduai_engine.py"


def inspect_postgres_roles_and_pgaudit() -> dict[str, object]:
    """Inspect ``pg_roles`` privilege posture and ``pgaudit`` extension availability.

    Returns:
        Dictionary with ``status``, ``role_count``, ``privileged_roles``, and
        ``pgaudit_installed`` flags.
    """
    # Import secret helper lazily so offline unit checks can import this module cleanly.
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    from runtime_secrets import get_pg_connect_kwargs

    # Open short-lived Postgres connection using file-backed or env credentials.
    try:
        conn = psycopg2.connect(**get_pg_connect_kwargs(), connect_timeout=4)
    except psycopg2.Error as exc:
        # Return unavailable status instead of crashing when DB is stopped.
        return {"status": "unavailable", "error": str(exc), "privileged_roles": [], "pgaudit_installed": False}

    try:
        # Query non-system PostgreSQL roles for dangerous privilege attributes.
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT rolname, rolsuper, rolcreaterole, rolbypassrls
                FROM pg_roles
                WHERE rolname NOT LIKE 'pg_%'
                ORDER BY rolname;
                """
            )
            # Materialize role privilege flags into JSON-serializable dictionaries.
            roles = [
                {"role": r[0], "superuser": bool(r[1]), "createrole": bool(r[2]), "bypassrls": bool(r[3])}
                for r in cur.fetchall()
            ]
            # Check whether `pgaudit` extension is installed in the target database.
            cur.execute("SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'pgaudit');")
            pgaudit_row = cur.fetchone()
            pgaudit_installed = bool(pgaudit_row[0]) if pgaudit_row is not None else False
        # Report count of roles holding superuser or RLS-bypass privileges.
        return {
            "status": "ok",
            "role_count": len(roles),
            # Filter out standard roles so only superuser or BYPASSRLS accounts surface.
            "privileged_roles": [r for r in roles if r["superuser"] or r["bypassrls"]],
            "pgaudit_installed": pgaudit_installed,
        }
    finally:
        conn.close()


def inspect_bi_perimeter(bi_duckdb_path: Path = BI_DUCKDB_PATH) -> dict[str, object]:
    """Confirm the BI DuckDB snapshot contains zero L3_Confidential or L4_Restricted tables.

    Args:
        bi_duckdb_path: Filesystem path to the L1/L2 BI DuckDB snapshot.

    Returns:
        Dictionary containing ``status``, ``table_count``, and ``violations``.
    """
    # Load canonical table sensitivity classification catalog from EduAI engine.
    eng_mod = runpy.run_path(str(EDUAI_ENGINE_PATH))
    allowed_map, restricted = eng_mod["load_sensitivity_catalog"]()
    if not bi_duckdb_path.exists():
        return {"status": "missing_bi_db", "table_count": 0, "violations": []}

    # Inspect all exported Gold and Semantic tables inside the read-only BI snapshot.
    con = duckdb.connect(str(bi_duckdb_path), read_only=True)
    try:
        # Enumerate schema-qualified lowercase table names for allowlist matching.
        tables = [
            f"{r[0]}.{r[1]}".lower()
            for r in con.execute(
                # Query DuckDB information_schema strictly for Gold and Semantic schemas.
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('main_gold', 'main_semantic') ORDER BY 1, 2;"
            ).fetchall()
        ]
    finally:
        con.close()

    # Flag any exported table outside L1/L2 allowlist or present in restricted set.
    violations = [t for t in tables if t not in allowed_map or t.split(".")[-1] in restricted]
    return {"status": "ok" if not violations else "violation", "table_count": len(tables), "violations": violations}


def inspect_stale_superset_sandboxes(stale_days: int = 90) -> dict[str, object]:
    """Identify Superset SQL Lab ``[Sandbox]`` queries untouched for more than ``stale_days``.

    Args:
        stale_days: Maximum inactivity window in days before flagging a sandbox query.

    Returns:
        Dictionary containing ``status``, ``sandbox_count``, and ``stale_sandboxes``.
    """
    # Authenticate with Superset REST API to list saved SQL Lab queries.
    superset_url = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
    try:
        sess = requests.Session()
        # Request short-lived JWT access token via Superset DB auth provider.
        login = sess.post(
            f"{superset_url}/api/v1/security/login",
            json={
                # Read Superset admin credentials from environment variables.
                "username": os.getenv("SUPERSET_USER", "admin"),
                "password": os.getenv("SUPERSET_PASSWORD", "admin"),
                # Authenticate against local Superset DB user store with token refresh enabled.
                "provider": "db",
                "refresh": True,
            },
            timeout=5,
        )
        # Fetch up to 200 saved queries using the authenticated Bearer token.
        login.raise_for_status()
        token = login.json()["access_token"]
        res = sess.get(
            f"{superset_url}/api/v1/saved_query/?q=(page_size:200)",
            # Attach Bearer JWT header for Superset API authorization.
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        # Parse saved query list from Superset API response payload.
        res.raise_for_status()
        items = res.json().get("result", [])
    except (requests.RequestException, KeyError, ValueError) as exc:
        # Degrade gracefully when Superset is not running during offline checks.
        return {"status": "unavailable", "error": str(exc), "sandbox_count": 0, "stale_sandboxes": []}

    # Filter saved queries tagged `[Sandbox]` and flag those older than `stale_days`.
    cutoff = datetime.now(UTC) - timedelta(days=stale_days)
    sandboxes = [q for q in items if "[sandbox]" in str(q.get("label", "")).lower()]
    stale: list[dict[str, object]] = []
    for q in sandboxes:
        # Parse ISO modification timestamp and normalize naive values to UTC.
        raw_ts = str(q.get("changed_on_utc") or q.get("changed_on") or "")
        try:
            dt = datetime.fromisoformat(raw_ts)
            # Attach UTC tzinfo when Superset returns a naive ISO timestamp.
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            # Record query metadata when last modification precedes cutoff timestamp.
            if dt < cutoff:
                stale.append({"id": q.get("id"), "label": q.get("label"), "changed_on": raw_ts})
        except ValueError:
            continue
    # Return total sandbox query count alongside expired sandbox entries.
    return {"status": "ok", "sandbox_count": len(sandboxes), "stale_sandboxes": stale}


def inspect_eduai_audit(audit_path: Path = AUDIT_PATH) -> dict[str, object]:
    """Verify hash-chain integrity and tally blocked PII/RBAC prompts across EduAI audit logs.

    Args:
        audit_path: Path to the active EduAI JSONL audit ledger file.

    Returns:
        Dictionary reporting chain validity, total entries, and blocked counts by role.
    """
    # Validate cryptographic SHA-256/SHA3-256 hash chain across active + rotated logs.
    web_mod = runpy.run_path(str(EDUAI_WEB_PATH))
    chain_valid, total_entries = web_mod["verify_audit_chain"](audit_path)

    # Collect rotated archive JSONL shards in chronological order before active ledger.
    files = sorted(audit_path.parent.glob(f"{audit_path.stem}.*{audit_path.suffix}"))
    if audit_path.exists():
        files.append(audit_path)

    # Tally blocked prompt attempts grouped by requesting persona role.
    blocked_by_role: dict[str, int] = {}
    recent_blocked: list[dict[str, object]] = []
    for fpath in files:
        # Stream lines in each audit file and ignore malformed JSON records.
        for ln in fpath.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            # Decode individual JSONL audit line safely without aborting on partial writes.
            try:
                rec = dict(json.loads(ln))
            except json.JSONDecodeError:
                continue
            # Count every prompt blocked by PII, RBAC, or sqlglot guardrails.
            status = str(rec.get("status", ""))
            if status.startswith("blocked"):
                role = str(rec.get("role", "unknown"))
                blocked_by_role[role] = blocked_by_role.get(role, 0) + 1
                # Retain recent blocked event summary for CISO audit summary table.
                recent_blocked.append(
                    {"timestamp_utc": rec.get("timestamp_utc"), "role": role, "reason": status}
                )
    # Return audit integrity status and last 10 blocked prompt records.
    return {
        "status": "ok" if chain_valid else "tampered",
        "chain_valid": chain_valid,
        # Include total verified records and total blocked event count.
        "total_entries": total_entries,
        "blocked_total": sum(blocked_by_role.values()),
        "blocked_by_role": blocked_by_role,
        "recent_blocked": recent_blocked[-10:],
    }


def generate_compliance_report(
    out_dir: Path = DEFAULT_OUT_DIR,
    audit_path: Path = AUDIT_PATH,
    bi_duckdb_path: Path = BI_DUCKDB_PATH,
    stale_days: int = 90,
) -> tuple[Path, Path, dict[str, object]]:
    r"""Build and write quarterly FERPA, pgaudit, Sandbox, and EduAI compliance artifacts.

    Args:
        out_dir: Output directory for timestamped JSON and Markdown audit files.
        audit_path: Path to EduAI JSONL audit ledger.
        bi_duckdb_path: Path to L1/L2 BI DuckDB snapshot.
        stale_days: Inactivity threshold in days for Superset ``[Sandbox]`` queries.

    Returns:
        Tuple of ``(json_path, md_path, report_dict)``.
    """
    # Collect live posture across Postgres, BI DuckDB, Superset, and EduAI audit logs.
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report = {
        "generated_at_utc": stamp,
        "charter_reference": "03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md",
        # Probe PostgreSQL roles/pgaudit and BI L1/L2 sensitivity perimeter.
        "postgres_roles_and_pgaudit": inspect_postgres_roles_and_pgaudit(),
        "bi_sensitivity_perimeter": inspect_bi_perimeter(bi_duckdb_path=bi_duckdb_path),
        # Probe stale Superset sandbox queries and EduAI cryptographic audit chain.
        "superset_stale_sandboxes": inspect_stale_superset_sandboxes(stale_days=stale_days),
        "eduai_audit_summary": inspect_eduai_audit(audit_path=audit_path),
    }

    # Write machine-readable JSON audit payload alongside Markdown executive summary.
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"compliance_audit_{stamp}.json"
    md_path = out_dir / f"compliance_audit_{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    # Format summary matrix rows from each control domain dictionary.
    pg = report["postgres_roles_and_pgaudit"]
    bi = report["bi_sensitivity_perimeter"]
    # Extract Superset sandbox and EduAI audit summary sub-dictionaries.
    sb = report["superset_stale_sandboxes"]
    ai = report["eduai_audit_summary"]
    # Build Markdown executive summary table and blocked-query breakdown.
    md_lines = [
        f"# Quarterly FERPA & Security Compliance Audit ({stamp})",
        "",
        # Identify executive recipients per Data Governance Charter.
        "Prepared for **CISO_Security**, **IR_Director**, and **General Counsel** per the Data Governance Charter.",
        "",
        # Render Markdown summary table header and separator.
        "## Summary Matrix",
        "",
        # Define column headers and left-aligned markdown separator row.
        "| Control Domain | Status | Key Metric |",
        "| :--- | :--- | :--- |",
        # Populate Postgres and BI perimeter rows.
        f"| PostgreSQL `pg_roles` & `pgaudit` | `{pg['status']}` | Privileged/BYPASSRLS roles: `{len(pg['privileged_roles'])}` · `pgaudit`: `{pg['pgaudit_installed']}` |",
        f"| BI DuckDB `L1`/`L2` Perimeter | `{bi['status']}` | Exported tables: `{bi['table_count']}` · Violations: `{len(bi['violations'])}` |",
        # Populate Superset sandbox and EduAI audit chain rows.
        f"| Superset 90-Day Stale Sandboxes | `{sb['status']}` | Total `[Sandbox]`: `{sb['sandbox_count']}` · Stale (> {stale_days}d): `{len(sb['stale_sandboxes'])}` |",
        f"| EduAI Audit Chain & PII Blocks | `{ai['status']}` | Chain valid: `{ai['chain_valid']}` · Total: `{ai['total_entries']}` · Blocked: `{ai['blocked_total']}` |",
        "",
        # Append JSON breakdown of blocked EduAI requests by role.
        "## Blocked EduAI Sensitivity / RBAC Breakdown",
        "",
        # Embed indented JSON breakdown and persist Markdown report to disk.
        f"```json\n{json.dumps(ai['blocked_by_role'], indent=2)}\n```",
        "",
    ]
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return json_path, md_path, report


def main() -> int:
    """CLI entry point for generating quarterly FERPA and security compliance reports.

    Returns:
        Exit status code ``0``.
    """
    # Parse output directory and stale-sandbox day threshold CLI flags.
    parser = argparse.ArgumentParser(description="Generate quarterly FERPA, pgaudit, and Sandbox compliance audit.")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Output directory for JSON/MD audit artifacts")
    parser.add_argument("--stale-days", type=int, default=90, help="Age threshold in days for stale Superset Sandboxes")
    parser.add_argument("--local", action="store_true", help="Force local host execution without delegating into Compose network")
    args = parser.parse_args()

    # Generate JSON + Markdown compliance artifacts and print JSON report to stdout.
    if not args.local and not Path("/.dockerenv").exists():
        sys.path.insert(0, str(REPO_ROOT))
        from scripts.runtime_env import detect_active_compose_project, run_in_app_network

        proj = detect_active_compose_project()
        if proj:
            in_net = run_in_app_network(
                proj,
                ["python", "scripts/compliance_audit_report.py", "--stale-days", str(args.stale_days)],
                timeout=60,
            )
            if in_net.stdout:
                print(in_net.stdout, end="")
            if in_net.stderr:
                print(in_net.stderr, file=sys.stderr, end="")
            return in_net.returncode

    json_path, md_path, report = generate_compliance_report(
        out_dir=Path(args.out_dir),
        # Forward integer stale-day threshold from parsed CLI arguments.
        stale_days=args.stale_days,
    )
    print(f"Generated compliance audit: {md_path} & {json_path}")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
