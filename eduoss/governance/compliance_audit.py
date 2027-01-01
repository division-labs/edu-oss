#!/usr/bin/env python3
"""Quarterly FERPA, pg_roles/pgaudit, Superset Sandbox, and EduAI audit report."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from eduoss.core.clients import connect_duckdb, create_http_session
from eduoss.core.env import load_python_module
from eduoss.core.urls import resolve_internal_service_url

_psycopg2: Any = None
try:
    _psycopg2 = importlib.import_module("psycopg2")
except ImportError:
    _psycopg2 = None
psycopg2 = _psycopg2

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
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
    from eduoss.core.secrets import get_pg_connect_kwargs

    if psycopg2 is None:
        return {"status": "unavailable", "error": "psycopg2 not installed", "privileged_roles": [], "pgaudit_installed": False}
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
    # Load canonical table sensitivity classification catalog from GovernanceManifest.
    from eduoss.contracts.governance import BI_SCHEMAS, load_classification_taxonomy, load_governance_manifest

    gov = load_governance_manifest(repo_root=REPO_ROOT)
    allowed_sens = load_classification_taxonomy(repo_root=REPO_ROOT).bi_allowed_sensitivity_tags()
    # Partition BI-schema tables into allowed L1/L2 views vs. restricted L3/L4 models.
    allowed_map, restricted = gov.get_ai_sensitivity_catalog(
        allowed_schemas=BI_SCHEMAS,
        allowed_sensitivities=allowed_sens,
    )
    # Report missing snapshot cleanly before attempting to open DuckDB.
    if not bi_duckdb_path.exists():
        return {"status": "missing_bi_db", "table_count": 0, "violations": []}

    # Inspect all exported Gold and Semantic tables inside the read-only BI snapshot.
    con = connect_duckdb(bi_duckdb_path, read_only=True)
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
    """Identify Superset SQL Lab [Sandbox] queries untouched for more than ``stale_days``.

    Args:
        stale_days: Age threshold in days after which an unverified sandbox query is
            flagged as stale for steward cleanup.

    Returns:
        Dictionary containing status, total sandbox count, and stale sandbox summaries.
    """
    # Import secret loader and Superset auth helper lazily to keep CLI startup fast.
    from eduoss.core.secrets import get_secret
    from eduoss.core.clients import login_superset

    # Resolve target Superset base URL and authenticate with admin credentials.
    superset_url = resolve_internal_service_url("superset")
    try:
        sess = create_http_session()
        # Acquire Bearer JWT using shared Superset REST login helper.
        token = login_superset(
            superset_url,
            os.getenv("SUPERSET_USER", "admin"),
            get_secret("SUPERSET_PASSWORD", "admin"),
            # Reuse the HTTP session and enforce a tight timeout for audit probes.
            session=sess,
            timeout=5,
            raise_for_status=True,
        )
        # Fetch up to 200 saved queries using the authenticated Bearer token.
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
    web_mod = load_python_module("_eduoss_eduai_web", EDUAI_WEB_PATH)
    chain_valid, total_entries = web_mod.verify_audit_chain(audit_path)
    retention_mode = str(web_mod.resolve_prompt_retention_mode())
    retention_days = int(os.getenv("EDUOSS_AUDIT_RETENTION_DAYS", "365"))

    # Collect rotated archive JSONL shards in chronological order before active ledger.
    files = sorted(audit_path.parent.glob(f"{audit_path.stem}.*{audit_path.suffix}"))
    if audit_path.exists():
        files.append(audit_path)

    # Tally blocked prompt attempts grouped by requesting persona role.
    blocked_by_role: dict[str, int] = {}
    recent_blocked: list[dict[str, object]] = []
    redacted_entries = 0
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
            # Tally redacted/hash-only entries alongside prompts blocked by PII/RBAC guardrails.
            if rec.get("prompt_redacted") is True or "question" not in rec:
                redacted_entries += 1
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
        # Include total verified records, redacted count, and active retention policy.
        "total_entries": total_entries,
        "redacted_entries": redacted_entries,
        "prompt_retention_mode": retention_mode,
        "audit_retention_days": retention_days,
        # Report aggregate blocked query counts, per-role breakdown, and 10 most recent blocks.
        "blocked_total": sum(blocked_by_role.values()),
        "blocked_by_role": blocked_by_role,
        "recent_blocked": recent_blocked[-10:],
    }


def generate_compliance_report(
    out_dir: Path = DEFAULT_OUT_DIR,
    audit_path: Path = AUDIT_PATH,
    bi_duckdb_path: Path = BI_DUCKDB_PATH,
    stale_days: int = 90,
    verification_ledger_path: Path | None = None,
) -> tuple[Path, Path, dict[str, object]]:
    r"""Build and write quarterly FERPA, pgaudit, Sandbox, EduAI, and Standards Verification artifacts.

    Args:
        out_dir: Destination directory for timestamped JSON and Markdown audit reports.
        audit_path: Path to the hash-chained EduAI query audit JSONL ledger.
        bi_duckdb_path: Path to the BI DuckDB snapshot inspected for L1/L2 perimeter compliance.
        stale_days: Age threshold in days for flagging unarchived Superset sandbox charts.
        verification_ledger_path: Optional override path for the standards verification ledger.

    Returns:
        Tuple ``(json_path, md_path, report)`` containing written report paths and structured data.
    """
    # Ensure repository root is importable before loading the verification ledger helper.
    from eduoss.governance.retention import summarize_retention_audit_status
    from eduoss.verify.ledger import DEFAULT_VERIFICATION_LEDGER, summarize_verification_ledger

    # Resolve verification ledger location and UTC timestamp for paired output filenames.
    v_ledger = verification_ledger_path or DEFAULT_VERIFICATION_LEDGER
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    # Collect live control-domain evidence across Postgres, BI DuckDB, Superset, EduAI, and standards.
    report = {
        "generated_at_utc": stamp,
        "charter_reference": "03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md",
        "postgres_roles_and_pgaudit": inspect_postgres_roles_and_pgaudit(),
        # Inspect BI DuckDB sensitivity perimeter and stale sandbox retention.
        "bi_sensitivity_perimeter": inspect_bi_perimeter(bi_duckdb_path=bi_duckdb_path),
        "superset_stale_sandboxes": inspect_stale_superset_sandboxes(stale_days=stale_days),
        # Include EduAI audit chain, standards ledger, and statutory retention/disposition status.
        "eduai_audit_summary": inspect_eduai_audit(audit_path=audit_path),
        "standards_verification_ledger": summarize_verification_ledger(v_ledger),
        "retention_and_disposition": summarize_retention_audit_status(),
    }

    # Persist machine-readable JSON audit report before rendering the Markdown executive summary.
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"compliance_audit_{stamp}.json"
    md_path = out_dir / f"compliance_audit_{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    # Bind per-domain summary sections for concise table interpolation below.
    pg = report["postgres_roles_and_pgaudit"]
    bi = report["bi_sensitivity_perimeter"]
    sb = report["superset_stale_sandboxes"]
    # Bind EduAI audit chain, standards ledger, and retention summary blocks.
    ai = report["eduai_audit_summary"]
    vl = report["standards_verification_ledger"]
    rd = report["retention_and_disposition"]
    # Build Markdown executive summary lines for compliance leadership.
    md_lines = [
        f"# Quarterly FERPA & Security Compliance Audit ({stamp})",
        "",
        # Identify charter governance audience for quarterly compliance sign-off.
        "Prepared for **CISO_Security**, **IR_Director**, and **General Counsel** per the Data Governance Charter.",
        "",
        # Render control-domain summary table header.
        "## Summary Matrix",
        "",
        "| Control Domain | Status | Key Metric |",
        "| :--- | :--- | :--- |",
        # Render per-domain compliance metrics for Postgres, BI DuckDB, Superset, EduAI, and ledger.
        f"| PostgreSQL `pg_roles` & `pgaudit` | `{pg['status']}` | Privileged/BYPASSRLS roles: `{len(pg['privileged_roles'])}` · `pgaudit`: `{pg['pgaudit_installed']}` |",
        f"| BI DuckDB `L1`/`L2` Perimeter | `{bi['status']}` | Exported tables: `{bi['table_count']}` · Violations: `{len(bi['violations'])}` |",
        f"| Superset 90-Day Stale Sandboxes | `{sb['status']}` | Total `[Sandbox]`: `{sb['sandbox_count']}` · Stale (> {stale_days}d): `{len(sb['stale_sandboxes'])}` |",
        # Render EduAI audit chain (with prompt retention posture) and standards verification ledger rows.
        f"| EduAI Audit Chain & PII Blocks | `{ai['status']}` | Chain valid: `{ai['chain_valid']}` · Total: `{ai['total_entries']}` · Blocked: `{ai['blocked_total']}` · Retention: `{ai['prompt_retention_mode']}` ({ai['audit_retention_days']}d) |",
        f"| Standards Verification Ledger | `{vl['status']}` | Chain valid: `{vl['chain_valid']}` · Tracked: `{vl['standards_tracked']}` · `{vl['counts_by_status']}` |",
        f"| Statutory Retention & Disposition | `{rd['status']}` | Verified: `{rd['policy_verified_as_of']}` · Mode: `{rd['disposition_mode']}` · Active holds: `{rd['active_legal_holds']}` (overdue review: `{rd['overdue_hold_reviews']}`) · Cold SQL tickets: `{rd['archived_sql_tickets']}` · Cert chain valid: `{rd['certificate_chain_valid']}` (`{rd['certificate_count']}`) |",
        "",
        # Append per-role blocked EduAI query breakdown as formatted JSON.
        "## Blocked EduAI Sensitivity / RBAC Breakdown",
        "",
        f"```json\n{json.dumps(ai['blocked_by_role'], indent=2)}\n```",
        "",
    ]
    # Write Markdown report to disk and return both artifact paths plus structured payload.
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return json_path, md_path, report


def build_cryptographic_bom(env_map: dict[str, str] | None = None) -> dict[str, Any]:
    """Build a Post-Quantum Cryptography (PQC) Cryptographic Bill of Materials (CBOM).

    Args:
        env_map: Optional environment mapping overriding ``os.environ`` when resolving
            ``EDUOSS_CRYPTO_PROFILE``.

    Returns:
        Structured CBOM dictionary documenting TLS, database auth, backup cipher, OIDC JWS,
        and audit hash-chain algorithms.
    """
    # Ensure repository root is on sys.path before loading the shared crypto policy resolver.
    from eduoss.core.crypto import resolve_crypto_policy

    # Resolve effective cryptographic profile (defaulting to classical_modern).
    src = env_map if env_map is not None else dict(os.environ)
    profile = (src.get("EDUOSS_CRYPTO_PROFILE") or "classical_modern").strip().lower() or "classical_modern"
    pol = resolve_crypto_policy(profile)
    # Assemble layer-by-layer CBOM aligned with NIST SP 800-52, FIPS 203/204, and CNSA 2.0.
    return {
        "crypto_profile": pol.profile,
        "standards_alignment": ["NIST SP 800-52 Rev 2", "NIST FIPS 203 (ML-KEM)", "NIST FIPS 204 (ML-DSA)", "NSA CNSA 2.0"],
        # Document TLS ingress protocol floor, curves, and hybrid ML-KEM readiness.
        "tls_ingress": {
            "min_protocol": pol.min_tls_protocol,
            "key_exchange_curves": list(pol.tls_curves),
            "pqc_hybrid_ready": "X25519MLKEM768" in pol.tls_curves,
        },
        # Document PostgreSQL/PgBouncer SCRAM authentication and internal TLS overlay.
        "database_auth": {
            "postgres_pgbouncer": "SCRAM-SHA-256",
            "internal_tls_overlay": "deploy/docker-compose.internal-tls.yml",
        },
        # Document active backup encryption backend and WORM object-lock posture.
        "backup_encryption": {
            "active_backend": pol.backup_cipher_backend,
            "supported_backends": ["gpg", "age", "kms"],
            "object_lock_worm": "MinIO Object Lock / S3 Compliance Mode",
        },
        # Document OIDC token signing algorithms and tamper-evident audit hash chains.
        "oidc_jws_algorithms": list(pol.oidc_jws_algs),
        "audit_hash_chain": {
            "algorithm": pol.audit_hash_algorithm,
            "ledgers": ["data/audit/ai_query_audit.jsonl", "data/audit/verification_ledger.jsonl"],
        },
    }


def generate_access_review_report(
    out_dir: Path = DEFAULT_OUT_DIR,
    *,
    env_map: dict[str, str] | None = None,
    pg_inspector: Callable[[], dict[str, object]] | None = None,
    glossary_path: Path | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """Generate quarterly access recertification diff of IdP groups, Domain Owners, and pg_roles.

    Args:
        out_dir: Directory where JSON and Markdown access review artifacts are written.
        env_map: Optional environment mapping overriding ``os.environ``.
        pg_inspector: Optional callable returning live PostgreSQL role posture metadata.
        glossary_path: Optional override path for the business glossary YAML file.

    Returns:
        Tuple of ``(json_path, markdown_path, report_payload)``.
    """
    # Load unified governance manifest lazily to inspect governed Domain Owners.
    from eduoss.contracts.governance import load_governance_manifest

    # Resolve environment overrides and collect unique glossary domain stewards.
    src = env_map if env_map is not None else dict(os.environ)
    gov = load_governance_manifest(repo_root=REPO_ROOT, glossary_path=glossary_path, prefer_manifest=False)
    domain_owners = sorted({t.domain_owner.strip() for t in gov.glossary_terms if t.domain_owner})

    # Seed default Dex/campus OIDC role-to-group mappings before applying env overrides.
    default_idp_map: dict[str, list[str]] = {
        "admin": ["eduoss-admin"],
        "provost": ["eduoss-provost"],
        # Map analyst and college-scoped dean personas to their baseline IdP groups.
        "ir_analyst": ["eduoss-ir-analyst"],
        "dean_eng": ["eduoss-dean-eng"],
    }
    # Merge campus-supplied OIDC_ROLE_MAPPING_JSON overrides when valid JSON is present.
    raw_map = (src.get("OIDC_ROLE_MAPPING_JSON") or "").strip()
    if raw_map:
        try:
            parsed = json.loads(raw_map)
            # Normalize each role key and strip empty group names from the override map.
            if isinstance(parsed, dict):
                for rk, grps in parsed.items():
                    if isinstance(grps, list):
                        # Filter blank group entries so empty strings cannot mask unmapped roles.
                        default_idp_map[str(rk).strip().lower()] = [str(g).strip() for g in grps if str(g).strip()]
        except json.JSONDecodeError:
            # Ignore malformed override JSON and fall back to baseline role mappings.
            pass

    # Query PostgreSQL role privileges and flag non-admin SUPERUSER/BYPASSRLS drift.
    pg_info: dict[str, Any] = pg_inspector() if pg_inspector is not None else inspect_postgres_roles_and_pgaudit()

    raw_priv = pg_info.get("privileged_roles")
    priv_roles: list[Any] = raw_priv if isinstance(raw_priv, list) else []
    # Exclude expected DBA accounts (`sis_admin`, `postgres`) from privilege-drift alerts.
    non_admin_priv = [
        r for r in priv_roles
        if isinstance(r, dict) and str(r.get("role", "")) not in {"sis_admin", "postgres"}
    ]
    # Flag any canonical EduOSS role left with an empty IdP group mapping.
    unmapped_roles = [rk for rk, grps in default_idp_map.items() if not grps]

    # Assemble structured access recertification payload with overall attention status.
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, object] = {
        "generated_at_utc": stamp,
        "idp_role_mapping": default_idp_map,
        # Attach canonical glossary owners, live Postgres role posture, and drift findings.
        "openmetadata_domain_owners": domain_owners,
        "postgres_roles_and_pgaudit": pg_info,
        # Summarize privilege drift and unmapped IdP role findings for reviewer triage.
        "findings": {
            "non_admin_privileged_pg_roles": non_admin_priv,
            "unmapped_idp_roles": unmapped_roles,
            "status": "ok" if (not non_admin_priv and not unmapped_roles) else "attention",
        },
    }

    # Write JSON access review artifact before rendering the reviewer-facing Markdown report.
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"access_review_{stamp}.json"
    md_path = out_dir / f"access_review_{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    # Build Markdown recertification tables comparing IdP mappings, domain owners, and pg_roles.
    md_lines = [
        f"# Quarterly Access Recertification Report ({stamp})",
        "",
        # Explain recertification scope linking IdP groups, OpenMetadata owners, and pg_roles.
        "Compares institutional OIDC IdP group mappings, OpenMetadata canonical Domain Owner teams, and PostgreSQL `pg_roles` privilege posture.",
        "",
        # Render OIDC role-to-group mapping table.
        "## OIDC IdP Role Group Mappings",
        "",
        "| EduOSS Role | Mapped IdP Groups |",
        "| :--- | :--- |",
        # List each role alongside its backtick-formatted IdP group names.
        *[f"| `{rk}` | {', '.join(f'`{g}`' for g in grps) or '_unmapped_'} |" for rk, grps in sorted(default_idp_map.items())],
        "",
        "## OpenMetadata Canonical Domain Owners",
        "",
        # List canonical OpenMetadata domain owners and PostgreSQL privilege drift metrics.
        *[f"- `{owner}`" for owner in domain_owners],
        "",
        "## PostgreSQL Privilege & Drift Findings",
        "",
        # Summarize Postgres probe status, unexpected privileged roles, and unmapped IdP roles.
        f"- PostgreSQL probe status: `{pg_info.get('status')}` (`pgaudit`: `{pg_info.get('pgaudit_installed')}`)",
        f"- Non-admin `SUPERUSER` / `BYPASSRLS` roles detected: `{len(non_admin_priv)}`",
        f"- Unmapped IdP roles: `{len(unmapped_roles)}`",
        "",
    ]
    # Persist Markdown access review report and return paths + structured payload.
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return json_path, md_path, report


def generate_it_signoff_packet(
    out_dir: Path = DEFAULT_OUT_DIR,
    *,
    audit_path: Path = AUDIT_PATH,
    bi_duckdb_path: Path = BI_DUCKDB_PATH,
    verification_ledger_path: Path | None = None,
    env_map: dict[str, str] | None = None,
    pg_inspector: Callable[[], dict[str, object]] | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """Generate Central IT & CISO Sign-Off Bundle (HECVAT 4.1.6, NIST 800-53/190/AI RMF, CIS, VPAT, FERPA, GLBA & PQC CBOM).

    Args:
        out_dir: Destination directory for timestamped JSON and Markdown sign-off packets.
        audit_path: Path to the hash-chained EduAI query audit JSONL ledger.
        bi_duckdb_path: Path to the BI DuckDB snapshot inspected for L1/L2 perimeter compliance.
        verification_ledger_path: Optional override path for the standards verification ledger.
        env_map: Optional environment mapping overriding ``os.environ`` for CBOM generation.
        pg_inspector: Optional callback replacing live PostgreSQL ``pg_roles`` inspection in tests.

    Returns:
        Tuple ``(json_path, md_path, packet)`` with written packet paths and structured evidence.
    """
    # Ensure repository root is importable before loading hardening and verification helpers.
    from eduoss.ops.hardening import audit_compose_hardening
    from eduoss.verify.ledger import DEFAULT_VERIFICATION_LEDGER, summarize_verification_ledger

    # Resolve environment inputs, ledger location, and UTC report timestamp.
    src = env_map if env_map is not None else dict(os.environ)
    v_ledger = verification_ledger_path or DEFAULT_VERIFICATION_LEDGER
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    # Gather live Postgres, BI DuckDB, EduAI audit, and verification ledger evidence.
    pg_info: dict[str, Any] = pg_inspector() if pg_inspector is not None else inspect_postgres_roles_and_pgaudit()
    bi_info: dict[str, Any] = inspect_bi_perimeter(bi_duckdb_path=bi_duckdb_path)
    ai_info: dict[str, Any] = inspect_eduai_audit(audit_path=audit_path)
    # Summarize verification ledger, container hardening violations, and cryptographic BOM.
    vl_info: dict[str, Any] = summarize_verification_ledger(v_ledger)
    hardening_issues = audit_compose_hardening(REPO_ROOT)
    cbom = build_cryptographic_bom(src)

    # Map major higher-ed and federal compliance frameworks to concrete repository proof artifacts.
    crosswalk = [
        {
            # Operational and appliance RBAC / observability controls under HECVAT OPEM.
            "framework": "HECVAT 4.1.6 (OPEM-01..10)",
            "scope": "On-prem/virtual appliance RBAC, zero vendor remote access, health/metrics",
            "proof": "deploy/docker-compose.prod.yml, eduoss/ops/doctor.py, /metrics",
        },
        {
            # Local-only AI governance, kill-switch, and ML fairness controls.
            "framework": "HECVAT 4.1.6 (AIQU/AIGN/AIPL/AISC/AIML/AILM & DPAI) + NIST AI RMF 1.0",
            "scope": "100% local Ollama inference, zero egress, metadata-only prompts, kill switch, TreeSHAP Pell fairness",
            "proof": "04-bi-and-analytics/ai_assistant/eduai_engine.py, web_app.py (EDUOSS_EDUAI_ENABLED), ml/gateway_dfw_xgboost.py",
        },
        {
            # Authentication, secret management, and WORM backup controls under NIST SP 800-53.
            "framework": "HECVAT 4.1.6 (AAAI/DATA) + NIST SP 800-53 Rev 5",
            "scope": "OIDC SSO, MFA enforcement, Redis revocation, _FILE/Vault/KMS secrets, encrypted WORM backups & restore drill",
            "proof": "deploy/Caddyfile, eduoss/ops/validate_env.py, eduoss/core/secrets.py, eduoss/ops/backup_rollback.py, deploy/restore_drill.sh",
        },
        {
            # Container, host CIS, Kubernetes PSS-Restricted, and supply-chain scanning controls.
            "framework": "HECVAT 4.1.6 (APPL/VULN) + NIST SP 800-190 + CIS Docker/Linux",
            "scope": "read_only rootfs, cap_drop: ALL, internal: true data network, Ansible CIS, PSS-Restricted Helm, Trivy/CodeQL",
            "proof": "eduoss/ops/hardening.py, deploy/iac/ansible-cis/, deploy/helm/eduoss/, .github/workflows/dbt_ci.yml",
        },
        {
            # Accessibility and colorblind-safe visualization compliance under VPAT / WCAG 2.1 AA.
            "framework": "HECVAT 4.1.6 (ITAC-01..18) + VPAT 2.5Rev / WCAG 2.1 AA",
            "scope": "Okabe-Ito colorblind-safe charts, direct data labels, accessible WCAG summary tables",
            "proof": "04-bi-and-analytics/superset/superset_config.py, bootstrap_superset.py, Campus-Data-Literacy-Guide.md",
        },
        {
            # Higher-ed student privacy and financial safeguards under FERPA and GLBA.
            "framework": "FERPA (34 CFR Part 99) & GLBA Safeguards Rule (16 CFR Part 314)",
            "scope": "Independent Sensitivity (L1-L4) and FERPA (T1-T4) tags, PostgreSQL NOBYPASSRLS, n < 10 suppression, hash-chained audit ledgers",
            "proof": "03-data-governance/Data-Governance-Charter-and-FERPA-Policy.md, 01-oltp-olap-and-dba/sql/rls_policies.sql, audit_ledger.py",
        },
    ]

    # Assemble structured sign-off packet combining local-AI proof, crosswalk, CBOM, and live probes.
    packet: dict[str, object] = {
        "generated_at_utc": stamp,
        "local_ai_proof_callout": (
            # Summarize architectural proof that EduAI runs strictly on-prem without student row egress.
            "Every EduAI model runs 100% locally on the campus host via Ollama on an internal: true Docker network "
            "(zero outbound internet egress) using metadata-only schema/glossary prompts for certified aggregate tables — "
            "never individual-level student records or raw query rows."
        ),
        # Attach compliance crosswalk table and PQC cryptographic bill of materials.
        "framework_crosswalk": crosswalk,
        "cryptographic_bom": cbom,
        # Embed live runtime verification snapshots across hardening, Postgres, BI, EduAI, and ledger.
        "live_controls": {
            "container_hardening_violations": len(hardening_issues),
            "postgres_roles_and_pgaudit": pg_info,
            "bi_sensitivity_perimeter": bi_info,
            # Include EduAI audit chain summary and standards verification ledger metrics.
            "eduai_audit_summary": ai_info,
            "standards_verification_ledger": vl_info,
        },
        "certification_ledger_reference": "docs/CERTIFIED-PLATFORMS.md",
    }

    # Write machine-readable JSON sign-off bundle before generating the Markdown packet.
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"it_signoff_packet_{stamp}.json"
    md_path = out_dir / f"it_signoff_packet_{stamp}.md"
    json_path.write_text(json.dumps(packet, indent=2) + "\n", encoding="utf-8")

    # Build Central IT & CISO Markdown sign-off evidence packet across 4 structured sections.
    md_lines = [
        f"# Central IT & CISO Sign-Off Evidence Packet ({stamp})",
        "",
        # Highlight local-AI zero-egress proof callout for InfoSec reviewers.
        "> **One-Line Local-AI Proof for Campus InfoSec (HECVAT 4.1.6 `AI` & `DPAI`):** "
        f"{packet['local_ai_proof_callout']} "
        "(Proof: `deploy/docker-compose.prod.yml` `eduoss_data_internal: internal: true`, `04-bi-and-analytics/ai_assistant/eduai_engine.py`, `EDUOSS_EDUAI_ENABLED` kill switch.)",
        "",
        # Section 1: Regulatory and security framework crosswalk table.
        "## 1. Regulatory & Security Framework Crosswalk",
        "",
        "| Framework / Family | Scope | Proof Artifacts |",
        "| :--- | :--- | :--- |",
        # Expand each framework crosswalk row into Markdown table syntax.
        *[f"| {row['framework']} | {row['scope']} | `{row['proof']}` |" for row in crosswalk],
        "",
        "## 2. Live Control & Verification Ledger Evidence",
        "",
        # Section 2: Live runtime control and ledger verification summary table.
        "| Control Domain | Status | Observed Evidence |",
        "| :--- | :--- | :--- |",
        f"| CIS/NIST Container Hardening | `{'ok' if not hardening_issues else 'violation'}` | Violations: `{len(hardening_issues)}` |",
        f"| PostgreSQL `pg_roles` & `pgaudit` | `{pg_info['status']}` | Privileged/BYPASSRLS roles: `{len(pg_info.get('privileged_roles', []))}` · `pgaudit`: `{pg_info.get('pgaudit_installed')}` |",
        # Render BI perimeter, EduAI hash chain, and standards verification ledger rows.
        f"| BI DuckDB `L1`/`L2` Perimeter | `{bi_info['status']}` | Exported tables: `{bi_info['table_count']}` · Violations: `{len(bi_info['violations'])}` |",
        f"| EduAI Audit Hash Chain | `{ai_info['status']}` | Chain valid: `{ai_info['chain_valid']}` · Entries: `{ai_info['total_entries']}` · Blocked: `{ai_info['blocked_total']}` |",
        f"| Standards Verification Ledger | `{vl_info['status']}` | Chain valid: `{vl_info['chain_valid']}` · Tracked: `{vl_info['standards_tracked']}` · `{vl_info['counts_by_status']}` |",
        "",
        # Section 3: Post-Quantum Cryptography Bill of Materials (CBOM) table.
        "## 3. Post-Quantum Cryptography (PQC) Cryptographic Bill of Materials (CBOM)",
        "",
        "| Layer | Active Configuration | NIST / CNSA 2.0 Readiness |",
        "| :--- | :--- | :--- |",
        # Render active crypto profile, TLS ingress, and database auth posture rows.
        f"| Active Crypto Profile | `{cbom['crypto_profile']}` | Switchable via `EDUOSS_CRYPTO_PROFILE` (`classical_modern` → `pqc_hybrid` → `pqc_strict`) |",
        f"| TLS Ingress | `{cbom['tls_ingress']['min_protocol']}` · curves `{', '.join(cbom['tls_ingress']['key_exchange_curves'])}` | `X25519MLKEM768` ready: `{cbom['tls_ingress']['pqc_hybrid_ready']}` |",
        f"| Database Auth | `{cbom['database_auth']['postgres_pgbouncer']}` | Internal TLS via `{cbom['database_auth']['internal_tls_overlay']}` |",
        # Render backup encryption, OIDC JWS signing, and audit hash-chain rows.
        f"| Backup Encryption | `{cbom['backup_encryption']['active_backend']}` | Backends: `{', '.join(cbom['backup_encryption']['supported_backends'])}` + MinIO Object Lock WORM |",
        f"| OIDC JWS Signing | `{', '.join(cbom['oidc_jws_algorithms'])}` | Supports `ML-DSA-65` under `pqc_strict` |",
        f"| Audit Hash Chains | `{cbom['audit_hash_chain']['algorithm']}` | Upgrades cleanly to `sha384` under `pqc_hybrid`/`pqc_strict` |",
        "",
        # Section 4: Link to the platform and standards certification matrix.
        "## 4. Platform & Standards Certification Status",
        "",
        "See `docs/CERTIFIED-PLATFORMS.md` for live host platform, browser, remote topology, and Tier 1–3 certification status (**Provisional → Certified**).",
        "",
    ]
    # Persist Markdown sign-off packet and return artifact paths plus structured dictionary.
    md_path.write_text("\n".join(md_lines), encoding="utf-8")
    return json_path, md_path, packet


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for generating compliance, Central IT sign-off, or access review bundles.

    Args:
        argv: Optional CLI argument list overriding ``sys.argv[1:]``.

    Returns:
        Subprocess or local execution exit code (``0`` on success).
    """
    # Parse report bundle mode, output directory, stale-sandbox window, and local-exec toggle.
    parser = argparse.ArgumentParser(description="Generate FERPA compliance, Central IT sign-off, or quarterly access review artifacts.")
    parser.add_argument("--mode", choices=("compliance", "signoff", "access-review"), default="compliance", help="Report bundle mode")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="Output directory for JSON/MD audit artifacts")
    # Register stale sandbox age threshold and host-only execution override.
    parser.add_argument("--stale-days", type=int, default=90, help="Age threshold in days for stale Superset Sandboxes")
    parser.add_argument("--local", action="store_true", help="Force local host execution without delegating into Compose network")
    args = parser.parse_args(argv)

    # Delegate into active Compose app network when invoked on host without --local.
    if not args.local and not Path("/.dockerenv").exists():
        sys.path.insert(0, str(REPO_ROOT))
        from eduoss.core.env import detect_active_compose_project, run_in_app_network

        # Detect running Compose project and forward CLI flags inside the app container.
        proj = detect_active_compose_project()
        if proj:
            # Execute report generation inside the internal Docker network with a 60s ceiling.
            in_net = run_in_app_network(
                proj,
                ["python", "-m", "eduoss.governance.compliance_audit", "--mode", args.mode, "--stale-days", str(args.stale_days)],
                timeout=60,
            )
            # Relay container stdout/stderr verbatim and propagate its exit status.
            if in_net.stdout:
                print(in_net.stdout, end="")
            if in_net.stderr:
                print(in_net.stderr, file=sys.stderr, end="")
            # Preserve exact container exit code for CI and Makefile callers.
            return in_net.returncode

    # Dispatch locally to the requested audit/sign-off generator and print JSON summary.
    out_dir = Path(args.out_dir)
    # Route CLI mode to Central IT sign-off, access review, or default compliance audit.
    if args.mode == "signoff":
        json_path, md_path, report = generate_it_signoff_packet(out_dir=out_dir)
        print(f"Generated Central IT & CISO sign-off packet: {md_path} & {json_path}")
    elif args.mode == "access-review":
        # Generate quarterly IdP group vs. domain owner and pg_roles access review bundle.
        json_path, md_path, report = generate_access_review_report(out_dir=out_dir)
        print(f"Generated quarterly access review report: {md_path} & {json_path}")
    else:
        # Default to quarterly FERPA and security compliance audit report generation.
        json_path, md_path, report = generate_compliance_report(out_dir=out_dir, stale_days=args.stale_days)
        print(f"Generated compliance audit: {md_path} & {json_path}")
    # Print formatted JSON report to stdout for CI log capture and return success.
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
