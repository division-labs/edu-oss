#!/usr/bin/env python3
"""Read-only, non-destructive operator preflight & health diagnostic (`make doctor`)."""

from __future__ import annotations

import argparse
import importlib
import json
import platform
import shutil
import socket
import ssl
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import urlparse

import duckdb
from eduoss.core.clients import connect_duckdb, get_http_session
import requests
import yaml
from minio.error import S3Error
from pydantic import ValidationError
from urllib3.exceptions import HTTPError as Urllib3HTTPError

_psycopg2: Any = None
try:
    _psycopg2 = importlib.import_module("psycopg2")
except ImportError:
    _psycopg2 = None

REPO_ROOT = Path(__file__).resolve().parents[2]

from eduoss.core.env import resolve_ods_topology
from eduoss.ops.validate_env import validate_environment

STATUS_PASS = "PASS"
STATUS_WARN = "WARN"
STATUS_FAIL = "FAIL"

DISALLOWED_BI_PREFIXES = ("raw_", "main_silver", "main_quarantine", "snapshots")


def _resolve_restricted_bi_models(repo_root: Path = REPO_ROOT) -> frozenset[str]:
    """Dynamically resolve non-BI-eligible Gold/Semantic models from `GovernanceManifest`.

    Args:
        repo_root: Repository root directory containing dbt model governance contracts.

    Returns:
        Frozenset of fully qualified model names restricted from the BI DuckDB snapshot.
    """
    from eduoss.contracts.governance import BI_SCHEMAS, load_classification_taxonomy, load_governance_manifest

    # Load governance metadata and the BI-allowed sensitivity tiers from the active taxonomy.
    gov = load_governance_manifest(repo_root=repo_root)
    allowed_sens = load_classification_taxonomy(repo_root=repo_root).bi_allowed_sensitivity_tags()
    # Partition BI-schema models into allowed vs. restricted names.
    _, restricted_short = gov.get_ai_sensitivity_catalog(
        allowed_schemas=BI_SCHEMAS,
        allowed_sensitivities=allowed_sens,
    )
    # Expand restricted short model names back into fully qualified `<schema>.<model>` keys.
    restricted_fq = {
        fq for fq, spec in gov.models.items()
        if spec.schema in BI_SCHEMAS and spec.name.lower() in restricted_short
    }
    # Return dynamically discovered restricted models when schema contracts loaded cleanly.
    if restricted_fq:
        return frozenset(restricted_fq)
    # Fall back to canonical statutory restricted extracts when schema contracts are absent.
    return frozenset(
        {
            # Unit-record restricted Gold extracts that must never land in the BI DuckDB snapshot.
            "main_gold.mart_acts_cohort_extract",
            "main_gold.fct_survey_frame",
            "main_gold.fct_survey_responses",
            "main_gold.mart_nsf_sed_doctoral_extract",
        }
    )


@dataclass(frozen=True)
class CheckResult:
    """Single read-only diagnostic check result."""

    category: str
    name: str
    status: str
    detail: str
    remediation: str = ""


class CheckDict(TypedDict):
    """JSON-serializable representation of a single doctor diagnostic check result."""
    category: str
    name: str
    status: str
    detail: str
    remediation: str


class DoctorSummary(TypedDict):
    """Aggregate pass/warn/fail counters and boolean gate for a doctor run."""
    pass_count: int
    warn_count: int
    fail_count: int
    passed: bool


class DoctorReport(TypedDict):
    """Top-level doctor diagnostic report payload emitted to CLI and alert sinks."""
    timestamp_utc: str
    eduoss_env: str
    source_mode: str
    alert_mode: str
    summary: dict[str, int | bool]
    checks: list[CheckDict]


def _load_merged_env(repo_root: Path, env_override: dict[str, str] | None = None) -> dict[str, str]:
    """Load merged `.env` defaults, process env, and caller overrides for doctor checks."""
    from eduoss.core.env import load_merged_env

    return load_merged_env(repo_root, filenames=(".env",), env_override=env_override)


def _detect_ram_gib() -> float | None:
    """Detect total host physical RAM in GiB across macOS, Windows, and Linux.

    Returns:
        Detected physical RAM in binary GiB, or `None` if unsupported or unreadable.
    """
    try:
        sys_name = platform.system()
        if sys_name == "Darwin":
            # Query macOS kernel `hw.memsize` byte count via `sysctl`.
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=3).strip()
            return int(out) / (1024**3)
        if sys_name == "Windows":
            import ctypes

            class _MemoryStatusEx(ctypes.Structure):
                """Win32 `MEMORYSTATUSEX` struct layout used to query physical host RAM."""

                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    # Physical and page-file capacity counters in bytes.
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    # Remaining page-file and virtual address space fields required by Win32 ABI.
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            # Populate `dwLength` prior to calling `kernel32.GlobalMemoryStatusEx`.
            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            windll = getattr(ctypes, "windll", None)
            # Call Win32 GlobalMemoryStatusEx and convert bytes to GiB.
            if windll is not None and windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return float(stat.ullTotalPhys) / (1024**3)
            # Return None gracefully if `/proc/meminfo` or `sysctl` fails.
            return None
        # Parse Linux `/proc/meminfo` `MemTotal` entry (expressed in KiB).
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            # Scan `/proc/meminfo` lines until `MemTotal:` is found.
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                # Match `MemTotal:` header and divide KiB by `1024**2` for GiB.
                if line.startswith("MemTotal:"):
                    # Parse KiB integer and convert to GiB (`1024**2` KiB per GiB).
                    kb = int(line.split()[1])
                    return kb / (1024**2)
    # Degrade gracefully when host memory telemetry is unreadable or unsupported.
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def check_host_and_env(
    repo_root: Path,
    env_map: dict[str, str],
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
) -> list[CheckResult]:
    """Check Docker/Compose v2, disk space, RAM, .env presence, and Pydantic runtime config.

    Args:
        repo_root: Repository root directory containing `.env` and `data/`.
        env_map: Merged runtime environment dictionary.
        cmd_runner: Optional subprocess runner override for unit tests.

    Returns:
        List of `CheckResult` entries for host prerequisites and environment validation.
    """
    results: list[CheckResult] = []
    runner = cmd_runner or (
        lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
    )
    eduoss_env = (env_map.get("EDUOSS_ENV") or "demo").strip().lower() or "demo"

    # Verify both Docker daemon reachability and Compose v2 CLI availability.
    try:
        dk = runner(["docker", "info"])
        dc = runner(["docker", "compose", "version"])
        # Record PASS only when both Docker daemon and Compose v2 CLI succeed.
        if dk.returncode == 0 and dc.returncode == 0:
            results.append(CheckResult("host_env", "docker_compose", STATUS_PASS, dc.stdout.strip() or "Docker & Compose v2 ready"))
        else:
            # Report actionable Colima / Docker Desktop remediation when daemon is down.
            results.append(
                CheckResult(
                    "host_env",
                    # Flag missing Docker daemon or Compose v2 plugin as FAIL.
                    "docker_compose",
                    # Record FAIL with installation/daemon start instructions.
                    STATUS_FAIL,
                    # Explain daemon/Compose failure and suggest starting Colima or Docker Desktop.
                    "Docker daemon or Compose v2 unavailable",
                    "Start Colima (`colima start --cpu 4 --memory 12`) or Docker Desktop.",
                )
            )
    except (OSError, subprocess.SubprocessError) as exc:
        # Handle missing `docker` binary or subprocess timeout cleanly as FAIL.
        results.append(
            CheckResult(
                "host_env",
                "docker_compose",
                # Emit critical FAIL below 3 GiB free space.
                STATUS_FAIL,
                f"Docker check failed: {exc}",
                "Install Docker CLI + Compose v2 and ensure the daemon is running.",
            )
        )

    # Check free disk capacity against 10 GiB PASS and 3 GiB critical thresholds.
    free_gib = shutil.disk_usage(repo_root).free / (1024**3)
    if free_gib >= 10.0:
        results.append(CheckResult("host_env", "disk_space", STATUS_PASS, f"{free_gib:.1f} GiB free"))
    elif free_gib >= 3.0:
        # Warn when 3-10 GiB remains so operators reclaim space before large exports.
        results.append(
            CheckResult(
                "host_env",
                "disk_space",
                # Emit low-disk warning between 3 GiB and 10 GiB free space.
                STATUS_WARN,
                f"Low disk space ({free_gib:.1f} GiB free)",
                "Free >= 10 GiB for Docker volumes, Parquet exports, and MinIO backups.",
            )
        )
    else:
        # Fail preflight when fewer than 3 GiB remain on the target volume.
        results.append(
            CheckResult(
                "host_env",
                "disk_space",
                # Surface concise Pydantic failure reason and `make validate-env` hint.
                STATUS_FAIL,
                f"Critical disk space ({free_gib:.1f} GiB free)",
                "Reclaim disk space immediately (>= 3 GiB required).",
            )
        )

    # Check host RAM against 12 GiB full-stack recommendation.
    ram_gib = _detect_ram_gib()
    if ram_gib is None:
        results.append(CheckResult("host_env", "memory", STATUS_WARN, "Unable to detect host RAM"))
    elif ram_gib >= 12.0:
        # Confirm >= 12 GiB host RAM for full-stack Docker Compose workloads.
        results.append(CheckResult("host_env", "memory", STATUS_PASS, f"{ram_gib:.1f} GiB host RAM"))
    else:
        # Warn on <12 GiB hosts and suggest `make start-core` lightweight profile.
        results.append(
            CheckResult(
                "host_env",
                "memory",
                # Suggest `make start-core` for resource-constrained hosts.
                STATUS_WARN,
                f"{ram_gib:.1f} GiB host RAM (< 12 GiB recommended for full stack)",
                "Allocate >= 12 GiB Docker RAM or lower EDUOSS_DUCKDB_MEM_LIMIT for constrained hosts.",
            )
        )

    # Confirm `.env` file exists (FAIL in production/sandbox, WARN in dev/demo).
    env_path = repo_root / ".env"
    if env_path.is_file():
        results.append(CheckResult("host_env", "env_file", STATUS_PASS, f"Found {env_path}"))
    else:
        st = STATUS_FAIL if eduoss_env in {"production", "sandbox"} else STATUS_WARN
        # Emit `.env` creation guidance using `make bootstrap` or `.env.example`.
        results.append(
            CheckResult(
                "host_env",
                "env_file",
                # Report missing `.env` with severity matching deployment environment.
                st,
                f"Missing {env_path}",
                "Run `make bootstrap` or `cp .env.example .env`.",
            )
        )

    # Run strict Pydantic environment preflight (`validate_environment`).
    try:
        cfg = validate_environment(env_map, data_dir=repo_root / "data")
        # Append validated environment summary check result.
        results.append(
            CheckResult(
                "host_env",
                "env_preflight",
                # Report validated mode, source mode, ERP, and ingestion tier.
                STATUS_PASS,
                f"EDUOSS_ENV={cfg.eduoss_env}, SOURCE_MODE={cfg.source_mode}, SOURCE_ERP={cfg.source_erp}, TIER={cfg.ingestion_tier}",
            )
        )
    except ValidationError as exc:
        # Surface first Pydantic error message with `make validate-env` hint.
        results.append(
            CheckResult(
                "host_env",
                "env_preflight",
                # Record environment schema violations as FAIL before startup.
                STATUS_FAIL,
                f"Environment validation failed: {exc.errors()[0].get('msg', exc)}",
                "Fix .env variables and verify with `make validate-env`.",
            )
        )
    # Return all host prerequisite and environment validation results.
    return results


def _default_pg_inspector(env_map: dict[str, str]) -> tuple[list[tuple[str, bool, bool]], int]:
    """Inspect Postgres analyst/dean roles and public-schema RLS policy count.

    Args:
        env_map: Merged runtime environment dictionary supplying Postgres credentials.

    Returns:
        Tuple `(roles, policy_count)` where `roles` lists `(rolname, rolsuper, rolbypassrls)`.
    """
    from eduoss.core.env import detect_active_compose_project, run_in_app_network

    # Fail clearly when psycopg2 is absent in remote-qa or lakehouse-only environments.
    if _psycopg2 is None:
        raise RuntimeError("psycopg2 is not installed in the active environment (remote-qa or lakehouse-only mode).")

    # Attempt direct host-side TCP connection to PostgreSQL first before in-network fallback.
    try:
        conn = _psycopg2.connect(
            host=env_map.get("SIS_POSTGRES_HOST", "127.0.0.1"),
            port=int(env_map.get("SIS_POSTGRES_PORT", "5432")),
            # Connect to the configured OLTP database as DBA admin to inspect `pg_roles`.
            dbname=env_map.get("SIS_POSTGRES_DB", "sis_oltp"),
            # Authenticate with admin role to read `pg_roles` and `pg_policies`.
            user=env_map.get("SIS_POSTGRES_USER", "sis_admin"),
            password=env_map.get("SIS_POSTGRES_PASSWORD", "change_me_local_oltp"),
            connect_timeout=3,
        )
    except _psycopg2.OperationalError as exc:
        # Fall back to an in-network probe when Postgres is isolated on `eduoss_data_internal`.
        proj = detect_active_compose_project()
        if not proj:
            raise
        # Run a self-contained read-only psycopg2 probe inside the active Compose network.
        probe = (
            "import json, os, psycopg2\n"
            "c = psycopg2.connect(host=os.getenv('SIS_POSTGRES_HOST','sis-postgres'),"
            "port=int(os.getenv('SIS_POSTGRES_PORT','5432')),"
            "dbname=os.getenv('SIS_POSTGRES_DB','sis_oltp'),"
            "user=os.getenv('SIS_POSTGRES_USER','sis_admin'),"
            "password=os.getenv('SIS_POSTGRES_PASSWORD','change_me_local_oltp'),connect_timeout=3)\n"
            "cur = c.cursor()\n"
            "cur.execute(\"SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN "
            "('role_ir_analyst','ir_analyst_user','dean_eng_user','role_dean_engineering') ORDER BY rolname\")\n"
            "roles = [[str(r[0]), bool(r[1]), bool(r[2])] for r in cur.fetchall()]\n"
            "cur.execute(\"SELECT COUNT(*) FROM pg_policies WHERE schemaname = 'public'\")\n"
            "cnt = int((cur.fetchone() or [0])[0])\n"
            "c.close()\n"
            "print(json.dumps({'roles': roles, 'policy_cnt': cnt}))\n"
        )
        # Execute the ephemeral in-network probe container with a strict 15s timeout.
        res = run_in_app_network(proj, ["python", "-c", probe], timeout=15)
        if res.returncode != 0 or not res.stdout.strip():
            raise RuntimeError(res.stderr.strip() or "In-network PostgreSQL RLS probe failed") from exc
        # Parse the last JSON stdout line to ignore any container startup noise.
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        return [(str(r[0]), bool(r[1]), bool(r[2])) for r in payload["roles"]], int(payload["policy_cnt"])

    try:
        # Inspect analyst/dean roles for `rolsuper`/`rolbypassrls` and count `pg_policies`.
        with conn.cursor() as cur:
            # Query non-admin RBAC roles (`role_ir_analyst`, `dean_eng_user`, etc.).
            cur.execute(
                """
                SELECT rolname, rolsuper, rolbypassrls
                FROM pg_roles
                WHERE rolname IN (
                    'role_ir_analyst', 'ir_analyst_user', 'dean_eng_user',
                    'role_dean_engineering'
                )
                ORDER BY rolname;
                """
            )
            # Collect role privilege tuples and count public schema RLS policies.
            roles = [(str(r[0]), bool(r[1]), bool(r[2])) for r in cur.fetchall()]
            cur.execute("SELECT COUNT(*) FROM pg_policies WHERE schemaname = 'public';")
            # Read scalar policy count safely and return `(roles, policy_cnt)`.
            row = cur.fetchone()
            policy_cnt = int(row[0]) if row else 0
            return roles, policy_cnt
    finally:
        conn.close()


def check_data_and_ferpa(
    repo_root: Path,
    env_map: dict[str, str],
    pg_inspector: Callable[[dict[str, str]], tuple[list[tuple[str, bool, bool]], int]] | None = None,
    bronze_validator: Callable[[], object] | None = None,
) -> list[CheckResult]:
    """Verify synthetic-vs-campus isolation, BI DuckDB L1/L2 perimeter, Bronze contract, and PG RLS.

    Args:
        repo_root: Repository root directory containing `data/`.
        env_map: Merged runtime environment dictionary.
        pg_inspector: Optional Postgres role/RLS inspector override for tests.
        bronze_validator: Optional Bronze schema validator callback override.

    Returns:
        List of `CheckResult` entries covering data hygiene, FERPA perimeter, RLS, and audit chain.
    """
    results: list[CheckResult] = []
    data_dir = repo_root / "data"
    eduoss_env = (env_map.get("EDUOSS_ENV") or "demo").strip().lower() or "demo"
    source_mode = (env_map.get("SOURCE_MODE") or "synthetic").strip().lower() or "synthetic"

    # Reject mixed campus+synthetic markers or active synthetic marker under campus mode.
    campus_m = (data_dir / ".campus_initialized").is_file()
    synth_m = (data_dir / ".synthetic_initialized").is_file()
    # Check both markers first before inspecting single-marker conflicts.
    if campus_m and synth_m:
        # Fail immediately when both campus and synthetic markers coexist.
        results.append(
            CheckResult(
                "data_ferpa",
                "campus_synthetic_hygiene",
                # Fail immediately when both initialization markers coexist on disk.
                STATUS_FAIL,
                "Both .campus_initialized and .synthetic_initialized markers exist",
                "Run `make purge-synthetic` before loading campus records.",
            )
        )
    elif source_mode == "campus" and synth_m:
        # Block campus mode ingestion if leftover synthetic marker is still present.
        results.append(
            CheckResult(
                "data_ferpa",
                "campus_synthetic_hygiene",
                # Explain why `.synthetic_initialized` blocks campus ingestion.
                STATUS_FAIL,
                "Synthetic marker (.synthetic_initialized) present while SOURCE_MODE=campus",
                "Run `make purge-synthetic` to wipe synthetic data cleanly.",
            )
        )
    # Otherwise invoke caller-injected mock validator callback.
    else:
        # Report active clean, synthetic, or campus marker label as PASS.
        state_lbl = "campus_initialized" if campus_m else ("synthetic_initialized" if synth_m else "clean/unmarked")
        results.append(CheckResult("data_ferpa", "campus_synthetic_hygiene", STATUS_PASS, f"Data perimeter state: {state_lbl}"))

    # Audit the L1/L2 BI DuckDB snapshot for any disallowed L3/L4 or non-Gold tables.
    bi_db = data_dir / "bi" / "university_lakehouse_bi.duckdb"
    if not bi_db.is_file():
        # Missing BI DuckDB is WARN in dev/demo and FAIL in sandbox/production.
        results.append(
            CheckResult(
                "data_ferpa",
                "bi_duckdb_isolation",
                # Warn in demo or fail in sandbox/production when BI snapshot is absent.
                STATUS_WARN if eduoss_env == "demo" else STATUS_FAIL,
                f"BI DuckDB snapshot not found at {bi_db}",
                "Run `make demo-up` (or `bootstrap build-snapshots`) to generate the L1/L2 BI snapshot.",
            )
        )
    else:
        # Read all schema-qualified user tables from the read-only BI DuckDB file.
        con = connect_duckdb(bi_db, read_only=True)
        # Ensure DuckDB connection closes even if schema inspection raises.
        try:
            tables = [
                f"{r[0]}.{r[1]}"
                # Fetch user schema/table pairs from BI DuckDB catalog.
                for r in con.execute(
                    "SELECT table_schema, table_name FROM information_schema.tables "
                    "WHERE table_schema NOT IN ('pg_catalog', 'information_schema')"
                ).fetchall()
            ]
        finally:
            # Close read-only DuckDB handle promptly to release file locks.
            con.close()

        restricted_bi = _resolve_restricted_bi_models(repo_root)
        # Check static restricted model names and disallowed schema prefixes first.
        bad = [
            t
            for t in tables
            if t in restricted_bi or any(t.startswith(pfx) for pfx in DISALLOWED_BI_PREFIXES)
        ]
        # Cross-check exported tables against `duckdb_snapshots.get_bi_eligible_models()`.
        if not bad:
            # Load `duckdb_snapshots.py` dynamically by file path to inspect the BI allowlist.
            snap_path = repo_root / "04-bi-and-analytics" / "superset" / "duckdb_snapshots.py"
            if snap_path.is_file():
                try:
                    # Resolve module spec directly from disk to avoid sys.path side effects.
                    import importlib.util

                    spec = importlib.util.spec_from_file_location("_eduoss_sup_snap", snap_path)
                    if spec is None or spec.loader is None:
                        raise RuntimeError(f"Could not load module spec for {snap_path}")
                    # Execute module in isolation and diff BI snapshot tables against the allowlist.
                    snap_mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(snap_mod)
                    allowed = {f"{s}.{n}" for s, n in snap_mod.get_bi_eligible_models()}
                    # Collect any exported BI table missing from the certified L1/L2 allowlist.
                    bad = [t for t in tables if t not in allowed]
                except (ImportError, OSError, RuntimeError, ValueError, SyntaxError) as exc:
                    # Report allowlist loader failure rather than silently trusting BI table contents.
                    results.append(
                        CheckResult(
                            "data_ferpa",
                            "bi_duckdb_isolation",
                            # Escalate allowlist import failure to FAIL in sandbox/production.
                            STATUS_FAIL if eduoss_env in {"production", "sandbox"} else STATUS_WARN,
                            f"Failed to verify BI allowlist via duckdb_snapshots.py: {exc}",
                            "Ensure 04-bi-and-analytics/superset/duckdb_snapshots.py imports cleanly.",
                        )
                    )
                    # Clear table lists so we do not emit a duplicate PASS result below.
                    bad = []
                    tables = []
        # Record FAIL if any disallowed table leaked into BI DuckDB, else PASS.
        if bad:
            # Report exact leaked L3/L4 or non-certified object names for immediate remediation.
            results.append(
                CheckResult(
                    "data_ferpa",
                    "bi_duckdb_isolation",
                    # Flag L3/L4 leakage as FAIL with snapshot rebuild hint.
                    STATUS_FAIL,
                    f"Disallowed L3/L4 or non-certified tables in BI DuckDB: {', '.join(sorted(bad))}",
                    "Rebuild BI snapshot cleanly via `bootstrap_superset.py --snapshot-only`.",
                )
            )
        elif tables or not (repo_root / "04-bi-and-analytics" / "superset" / "duckdb_snapshots.py").is_file():
            # Record PASS once all exported BI objects match the certified L1/L2 allowlist.
            results.append(
                CheckResult(
                    "data_ferpa",
                    "bi_duckdb_isolation",
                    # Confirm exact L1/L2 exported table count passed isolation verification.
                    STATUS_PASS,
                    f"Verified {len(tables)} L1/L2 BI objects; zero L3/L4 leaks",
                )
            )

        # Data Refresh Calendar SLA freshness check
        if "main_semantic.sem_data_refresh_calendar" in tables:
            # Ensure SLA DuckDB connection closes cleanly even on query errors.
            try:
                # Read BI_DUCKDB_AND_SUPERSET SLA latency window from semantic calendar.
                con_sla = connect_duckdb(bi_db, read_only=True)
                try:
                    # Fetch configured SLA max latency hours for the BI DuckDB snapshot.
                    sla_row = con_sla.execute(
                        "SELECT sla_max_latency_hours FROM main_semantic.sem_data_refresh_calendar "
                        "WHERE data_element_id = 'BI_DUCKDB_AND_SUPERSET' LIMIT 1"
                    ).fetchone()
                finally:
                    # Release read-only DuckDB connection immediately after scalar query.
                    con_sla.close()
                # Compare BI DuckDB file mtime age against configured SLA hours (default 26h).
                max_sla_h = float(sla_row[0]) if sla_row and sla_row[0] else 26.0
                age_h = max(0.0, (datetime.now(UTC).timestamp() - bi_db.stat().st_mtime) / 3600.0)
                # Record PASS if snapshot age is within calendar SLA, else WARN/FAIL.
                if age_h <= max_sla_h:
                    # Confirm BI snapshot mtime satisfies the semantic calendar SLA threshold.
                    results.append(
                        CheckResult(
                            "data_ferpa",
                            "data_refresh_sla",
                            # Report actual age in hours vs calendar SLA ceiling.
                            STATUS_PASS,
                            f"BI snapshot freshness {age_h:.1f}h <= {max_sla_h:.0f}h calendar SLA",
                        )
                    )
                else:
                    # Emit FAIL in production or WARN elsewhere when snapshot exceeds SLA age.
                    results.append(
                        CheckResult(
                            "data_ferpa",
                            "data_refresh_sla",
                            # Escalate stale BI snapshot to FAIL in production mode.
                            STATUS_FAIL if eduoss_env == "production" else STATUS_WARN,
                            f"BI snapshot freshness {age_h:.1f}h exceeds {max_sla_h:.0f}h calendar SLA",
                            # Point operator to Dagster daily ELT or snapshot jobs for refresh.
                            "Trigger Dagster `eduoss_daily_elt_job` or `bi_duckdb_snapshot`.",
                        )
                    )
            except (OSError, duckdb.Error) as exc:
                # Surface unreadable BI DuckDB or missing calendar rows without crashing doctor.
                results.append(
                    CheckResult(
                        "data_ferpa",
                        "data_refresh_sla",
                        # Escalate SLA read failure to FAIL only in production.
                        STATUS_FAIL if eduoss_env == "production" else STATUS_WARN,
                        f"Unable to read BI snapshot SLA freshness: {exc}",
                        "Verify BI DuckDB readability and re-run `bi_duckdb_snapshot`.",
                    )
                )

    # Run pre-dbt Bronze schema contract check when operating in real campus mode.
    if source_mode == "campus":
        # Inspect analyst/dean roles and RLS policy count against Postgres.
        try:
            # Use default Bronze contract gate unless a mock validator callback was injected.
            if bronze_validator is None:
                elt_dir = str(repo_root / "02-elt-and-orchestration")
                # Ensure `02-elt-and-orchestration` is importable before loading gate module.
                if elt_dir not in sys.path:
                    sys.path.insert(0, elt_dir)
                # Import contract gate lazily from `02-elt-and-orchestration`.
                from ingestion.bronze_contract_gate import validate_bronze_schema_contract

                report = validate_bronze_schema_contract()
            else:
                report = bronze_validator()
            # Record PASS/FAIL based on `report.passed` and checked table count.
            passed = bool(getattr(report, "passed", False))
            checked = getattr(report, "checked_tables", 0)
            # Append Bronze schema contract result based on validator outcome.
            if passed:
                results.append(CheckResult("data_ferpa", "bronze_schema_contract", STATUS_PASS, f"Bronze contract passed ({checked} tables)"))
            else:
                # Fail immediately if any non-admin role can bypass Postgres RLS.
                results.append(
                    CheckResult(
                        "data_ferpa",
                        "bronze_schema_contract",
                        # Surface actionable remediation command for Bronze schema mismatches.
                        STATUS_FAIL,
                        "Bronze schema contract violations detected",
                        "Run `make bronze-contract-check` for column-level details.",
                    )
                )
        except (OSError, RuntimeError, ValueError, duckdb.Error) as exc:
            # Fail when expected RBAC roles or public RLS policies have not been applied.
            results.append(
                CheckResult(
                    "data_ferpa",
                    "bronze_schema_contract",
                    # Surface contract check exception message and remediation command.
                    STATUS_FAIL,
                    f"Bronze contract check errored: {exc}",
                    "Run `make bronze-contract-check` after Bronze ingestion.",
                )
            )
    else:
        # Synthetic mode uses demo fixtures, so campus Bronze contracts are advisory.
        results.append(CheckResult("data_ferpa", "bronze_schema_contract", STATUS_PASS, "Synthetic mode active (campus contract gate optional)"))

    # Resolve ODS topology to skip local Postgres RLS checks when running lakehouse-only or external ODS.
    ods_topo = resolve_ods_topology(env_map)
    if not ods_topo["uses_local_postgres"] and pg_inspector is None:
        # Record a clean pass when no local Postgres ODS container is part of this topology.
        results.append(
            CheckResult(
                "data_ferpa",
                "postgres_rls_and_roles",
                # Include resolved topology mode for diagnostic clarity.
                STATUS_PASS,
                f"Local PostgreSQL ODS skipped cleanly (topology={ods_topo['mode']})",
            )
        )
    else:
        # Query live Postgres roles and `pg_policies` via caller override or default inspector.
        pg_error_cls: type[BaseException] = _psycopg2.Error if _psycopg2 is not None else RuntimeError
        inspector = pg_inspector or _default_pg_inspector
        try:
            roles, policy_cnt = inspector(env_map)
            # Flag any non-admin analyst role with superuser or BYPASSRLS privileges.
            bad_roles = [name for name, is_super, bypass in roles if is_super or bypass]
            if bad_roles:
                # Fail immediately if any analyst role can bypass Row-Level Security.
                results.append(
                    CheckResult(
                        "data_ferpa",
                        "postgres_rls_and_roles",
                        # Surface offending role names and SQL remediation files.
                        STATUS_FAIL,
                        f"Privileged bypass on non-admin roles: {', '.join(bad_roles)}",
                        "Re-apply `01-oltp-olap-and-dba/sql/rls_policies.sql` & `analyst_rbac_roles.sql`.",
                    )
                )
            elif not roles or policy_cnt == 0:
                # Fail when expected RBAC roles or RLS policies are absent from the database.
                results.append(
                    CheckResult(
                        "data_ferpa",
                        "postgres_rls_and_roles",
                        # Include observed role and policy counts in the failure diagnostic.
                        STATUS_FAIL,
                        f"Missing RBAC roles ({len(roles)}) or RLS policies ({policy_cnt})",
                        "Apply `01-oltp-olap-and-dba/sql/rls_policies.sql` & `analyst_rbac_roles.sql`.",
                    )
                )
            else:
                # Confirm all non-admin roles enforce NOBYPASSRLS and active policies exist.
                results.append(
                    CheckResult(
                        "data_ferpa",
                        "postgres_rls_and_roles",
                        # Report verified role and RLS policy counts.
                        STATUS_PASS,
                        f"Verified {len(roles)} NOBYPASSRLS non-superuser roles and {policy_cnt} RLS policies",
                    )
                )
        except (OSError, RuntimeError, ValueError, pg_error_cls) as exc:
            st = STATUS_FAIL if eduoss_env in {"production", "sandbox"} else STATUS_WARN
            # Record Postgres reachability diagnostic with recovery hint.
            results.append(
                CheckResult(
                    "data_ferpa",
                    "postgres_rls_and_roles",
                    # Surface connection error and stack startup command.
                    st,
                    f"PostgreSQL unreachable for RLS check ({exc})",
                    "Start the stack via `make demo-up` (or `make prod-up` in production).",
                )
            )

    # Verify EduAI JSONL cryptographic audit hash chain when ledger exists on disk.
    audit_log = data_dir / "audit" / "ai_query_audit.jsonl"
    if audit_log.is_file():
        # Guard dynamic module loading so audit-chain verification errors report WARN.
        try:
            import importlib.util

            # Load `web_app.py` dynamically to invoke `verify_audit_chain`.
            wa_path = repo_root / "04-bi-and-analytics" / "ai_assistant" / "web_app.py"
            if not wa_path.is_file():
                wa_path = REPO_ROOT / "04-bi-and-analytics" / "ai_assistant" / "web_app.py"
            wa_spec = importlib.util.spec_from_file_location("_eduoss_wa", wa_path)
            # Execute `web_app.py` module spec and validate contiguous hash chain.
            if wa_spec and wa_spec.loader:
                wa_mod = importlib.util.module_from_spec(wa_spec)
                wa_spec.loader.exec_module(wa_mod)
                # Validate contiguous hash chain across all active and rotated ledger entries.
                ok_chain, total_entries = wa_mod.verify_audit_chain(audit_log)
                if ok_chain:
                    results.append(CheckResult("data_ferpa", "eduai_audit_chain", STATUS_PASS, f"Verified SHA-256 audit chain ({total_entries} entries)"))
                else:
                    # Emit FAIL immediately when hash-chain verification detects tampering.
                    results.append(
                        CheckResult(
                            "data_ferpa",
                            "eduai_audit_chain",
                            # Flag tampering or truncation immediately as FAIL.
                            STATUS_FAIL,
                            f"EduAI audit hash chain mismatch at entry {total_entries}",
                            "Inspect data/audit/ai_query_audit.jsonl for tampering or truncation.",
                        )
                    )
        except (OSError, RuntimeError, ValueError) as exc:
            # Surface unable-to-verify error as WARN rather than crashing doctor.
            results.append(CheckResult("data_ferpa", "eduai_audit_chain", STATUS_WARN, f"Unable to verify audit chain: {exc}"))
    else:
        # Report PASS when no EduAI queries have written an audit ledger yet.
        results.append(CheckResult("data_ferpa", "eduai_audit_chain", STATUS_PASS, "No EduAI audit ledger entries yet"))

    # Return accumulated FERPA, BI isolation, RLS, and audit-chain check results.
    return results


def _default_http_get(url: str, verify_tls: bool = True) -> int | None:
    """Perform a 3-second non-redirecting HTTP GET probe and return status code or `None`.

    Args:
        url: Target HTTP/HTTPS URL to probe.
        verify_tls: Whether to verify TLS certificates (False suppresses warnings).

    Returns:
        HTTP status code integer, or `None` on connection/timeout failure.
    """
    import warnings

    try:
        with warnings.catch_warnings():
            # Suppress self-signed warning only when `verify_tls=False` is explicitly passed.
            if not verify_tls:
                warnings.simplefilter("ignore")
            # Perform 3s non-redirecting GET probe and return raw HTTP status code.
            resp = get_http_session().get(url, timeout=3, allow_redirects=False, verify=verify_tls)
        return resp.status_code
    except requests.RequestException:
        return None


def check_ingress_and_services(
    repo_root: Path,
    env_map: dict[str, str],
    http_getter: Callable[[str, bool], int | None] | None = None,
) -> list[CheckResult]:
    """Check zero-trust Compose port policy, Caddy TLS health, and live service endpoints.

    Args:
        repo_root: Repository root directory containing `deploy/`.
        env_map: Merged runtime environment dictionary.
        http_getter: Optional `(url, verify_tls) -> status_code` override for tests.

    Returns:
        List of `CheckResult` entries covering Compose hardening, Caddy, and service health.
    """
    results: list[CheckResult] = []
    getter = http_getter or _default_http_get
    eduoss_env = (env_map.get("EDUOSS_ENV") or "demo").strip().lower() or "demo"

    # Audit `deploy/docker-compose.prod.yml` zero-trust host ports and CIS/NIST hardening.
    prod_compose = repo_root / "deploy" / "docker-compose.prod.yml"
    if prod_compose.is_file():
        doc = yaml.safe_load(prod_compose.read_text(encoding="utf-8")) or {}
        # Collect every service declaring host-bound `ports:` in production Compose.
        exposed = {
            name: svc.get("ports")
            for name, svc in (doc.get("services") or {}).items()
            if svc.get("ports")
        }
        # Enforce that only Caddy binds host ports 80 and 443 in production Compose.
        if list(exposed.keys()) == ["caddy"] and exposed["caddy"] == ["80:80", "443:443"]:
            results.append(CheckResult("ingress_services", "prod_compose_ports", STATUS_PASS, "Zero-trust port policy verified (only caddy binds 80/443)"))
        else:
            # Fail when any backend database/app binds host ports directly in prod Compose.
            results.append(
                CheckResult(
                    "ingress_services",
                    "prod_compose_ports",
                    # Flag any non-Caddy host port binding in `docker-compose.prod.yml`.
                    STATUS_FAIL,
                    f"Unexpected host ports in deploy/docker-compose.prod.yml: {exposed}",
                    "Expose only caddy ports 80:80 and 443:443 in production Compose.",
                )
            )
        # Run full container hardening audit when networks block is declared.
        if isinstance(doc.get("networks"), dict):
            from eduoss.ops.hardening import audit_compose_hardening

            # Audit non-root users, cap_drop, read-only rootfs, and internal network isolation.
            hardening_issues = audit_compose_hardening(repo_root)
            if not hardening_issues:
                # Confirm CIS/NIST non-root, cap_drop, and internal network checks passed.
                results.append(
                    CheckResult(
                        "ingress_services",
                        "container_hardening",
                        # Confirm CIS/NIST hardening passed cleanly.
                        STATUS_PASS,
                        "CIS/NIST hardening, eduoss_data_internal (internal: true), and credential isolation verified",
                    )
                )
            else:
                # Fail in sandbox/prod and warn in dev/demo when hardening violations exist.
                st = STATUS_FAIL if eduoss_env in {"production", "sandbox"} else STATUS_WARN
                # Surface count and first violation alongside `make check-hardening` hint.
                results.append(
                    CheckResult(
                        "ingress_services",
                        "container_hardening",
                        # Surface first hardening violation and `make check-hardening` command.
                        st,
                        f"{len(hardening_issues)} container hardening violation(s): {hardening_issues[0]}",
                        "Run `make security` to inspect and remediate Compose/Dockerfile violations.",
                    )
                )

    # Import Compose network and TLS helpers lazily to support standalone unit tests.
    from eduoss.core.env import (
        detect_active_compose_project,
        # Resolve local Caddy internal CA bundle and public portal URL helpers.
        resolve_local_ca_verify,
        resolve_portal_base_url,
        run_in_app_network,
    )

    # Resolve public portal URL and CA bundle for Caddy HTTPS health probing.
    base_url = resolve_portal_base_url(env_map)
    tls_mode = (env_map.get("EDUOSS_TLS_MODE") or "internal").strip().lower()
    ca_verify = resolve_local_ca_verify(repo_root, env_map)
    caddy_verify: bool | str = ca_verify if (http_getter is None and isinstance(ca_verify, str)) else (tls_mode != "internal")
    # Prefer direct requests with local Caddy CA verification, falling back to unverified probe.
    if http_getter is None:
        try:
            caddy_resp = get_http_session().get(f"{base_url}/caddy-healthz", timeout=3, allow_redirects=False, verify=caddy_verify)
            caddy_code: int | None = caddy_resp.status_code
        except requests.RequestException:
            # Retry without strict TLS check to distinguish internal PKI mismatch from outage.
            caddy_code = getter(f"{base_url}/caddy-healthz", False)
    else:
        caddy_code = getter(f"{base_url}/caddy-healthz", tls_mode != "internal")
    # Record Caddy gateway health; absence is FAIL in production and WARN in local dev.
    if caddy_code == 200:
        results.append(CheckResult("ingress_services", "caddy_ingress", STATUS_PASS, f"Caddy HTTPS healthy at {base_url}/caddy-healthz"))
    else:
        st = STATUS_FAIL if eduoss_env == "production" else STATUS_WARN
        # Warn in dev/demo when unified Caddy gateway is not running.
        results.append(
            CheckResult(
                "ingress_services",
                "caddy_ingress",
                # Report unreachable Caddy gateway with `make prod-up` hint.
                st,
                f"Caddy HTTPS not responding at {base_url}/caddy-healthz (normal when Caddy is stopped)",
                "Run `make demo-up` (or `make prod-up` in production) for unified Caddy + OIDC TLS ingress.",
            )
        )

    # Define dev-port and in-network health probes across core and optional platform services.
    endpoints = (
        ("minio", "http://127.0.0.1:9000/minio/health/live", "http://minio:9000/minio/health/live", True, True),
        ("superset", "http://127.0.0.1:8088/health", "http://superset:8088/health", True, True),
        ("frappe", "http://127.0.0.1:8089/api/method/ping", "http://frappe-frontend:8080/api/method/ping", True, True),
        # Optional governance and documentation consoles (non-fatal if stopped locally).
        ("cookbook", "http://127.0.0.1:3080/", "http://cookbook:8080/", True, False),
        ("openmetadata", "http://127.0.0.1:8585/api/v1/system/version", "http://openmetadata-server:8585/api/v1/system/version", True, False),
        ("dagster", "http://127.0.0.1:3000/", "http://127.0.0.1:3000/dagster/server_info", True, True),
        # AI assistant, DBA console, and MLflow model registry probes.
        ("eduai", f"http://127.0.0.1:{env_map.get('IR_AI_PORT', '8502')}/healthz", "http://eduai:8502/healthz", True, True),
        ("tabularis", "https://127.0.0.1:8978/healthz", "http://tabularis:8080/healthz", False, False),
        ("mlflow", "http://127.0.0.1:5000/mlflow/health", "http://mlflow:5000/mlflow/health", True, False),
    )
    # In production with healthy Caddy ingress, direct localhost service ports are intentionally closed.
    if eduoss_env == "production" and caddy_code == 200:
        results.append(CheckResult("ingress_services", "live_services", STATUS_PASS, "Production services fronted behind healthy Caddy TLS ingress"))
        return results

    # When a Compose stack is active, probe internal service DNS names from the app network.
    active_proj = detect_active_compose_project() if http_getter is None else None
    if active_proj:
        pub_host = (env_map.get("EDUOSS_DOMAIN") or "localhost").strip() or "localhost"
        # Preserve expected Host header for Tabularis strict origin validation.
        probe_spec = [
            (name, internal_url, {"Host": pub_host} if name == "tabularis" else {})
            for name, _local, internal_url, _v, _req in endpoints
        ]
        # Build a single-shot in-network HTTP prober to avoid spawning one container per service.
        probe_code = (
            "import json, requests, sys\n"
            "specs = json.loads(sys.argv[1])\n"
            "out = {}\n"
            "for name, url, hdrs in specs:\n"
            "    try:\n"
            "        r = requests.get(url, headers=hdrs, timeout=3, allow_redirects=False)\n"
            "        out[name] = r.status_code\n"
            "    except Exception:\n"
            "        out[name] = None\n"
            "print(json.dumps(out))\n"
        )
        # Execute the batched probe inside the active Compose network and parse status map.
        in_net = run_in_app_network(active_proj, ["python", "-c", probe_code, json.dumps(probe_spec)], timeout=20)
        in_net_codes: dict[str, int | None] = (
            json.loads(in_net.stdout.strip().splitlines()[-1]) if in_net.returncode == 0 and in_net.stdout.strip() else {}
        )
    else:
        # Fall back to direct localhost probes when no Compose project is detected.
        in_net_codes = {}

    # Tally healthy vs unreachable endpoints, separating required services from optional consoles.
    down_required: list[str] = []
    down_optional: list[str] = []
    up_count = 0
    for name, url, _internal_url, verify_tls, required in endpoints:
        # Accept HTTP 200 or 302 (auth/login redirect) as proof that the service is serving traffic.
        code = in_net_codes.get(name) if active_proj else getter(url, verify_tls)
        if code in (200, 302):
            up_count += 1
        # Track failed required endpoints separately from optional console outages.
        elif required:
            down_required.append(name)
        else:
            down_optional.append(name)

    # Summarize service probe counts with remediation hints for any stopped consoles.
    if not down_required and not down_optional:
        results.append(CheckResult("ingress_services", "live_services", STATUS_PASS, f"All {up_count}/{len(endpoints)} service endpoints healthy"))
    elif down_required:
        st = STATUS_FAIL if eduoss_env in {"production", "sandbox"} else STATUS_WARN
        # Report missing required services cleanly.
        results.append(
            CheckResult(
                "ingress_services",
                # Flag missing required services as FAIL in prod/sandbox or WARN locally.
                "live_services",
                # List down required service names and startup command hint.
                st,
                f"{up_count}/{len(endpoints)} up; down required: {', '.join(down_required)}",
                # Provide mode-appropriate startup command (`make demo-up` vs `make prod-up`).
                "Run `make demo-up` (or `make prod-up` in production) to start services.",
            )
        )
    else:
        # Report missing optional services as WARN so core stack still passes.
        results.append(
            CheckResult(
                "ingress_services",
                "live_services",
                # List stopped optional consoles as WARN.
                STATUS_WARN,
                f"{up_count}/{len(endpoints)} up; down optional: {', '.join(down_optional)}",
                "Run `make demo-up` (or enable optional profiles) if you need all consoles.",
            )
        )
    return results


def _default_backup_inspector(env_map: dict[str, str]) -> tuple[bool, bool, datetime | None]:
    """Inspect MinIO `lakehouse-backups` bucket existence, versioning, and newest object mtime.

    Args:
        env_map: Merged runtime environment dictionary supplying MinIO settings.

    Returns:
        Tuple `(bucket_exists, versioning_enabled, latest_modified_utc)`.
    """
    from minio import Minio

    # Parse MinIO endpoint scheme and construct root client for backup bucket metadata.
    from eduoss.core.env import detect_active_compose_project, run_in_app_network

    # Normalize MinIO endpoint URL into host:port and TLS boolean for the Minio SDK.
    from eduoss.core.urls import resolve_internal_service_url

    # Split scheme from host:port and select the configured backup bucket.
    endpoint = resolve_internal_service_url("minio", env=env_map)
    secure = endpoint.startswith("https://")
    host = endpoint.replace("https://", "").replace("http://", "").rstrip("/")
    bucket = env_map.get("MINIO_BUCKET_BACKUP", "lakehouse-backups")
    # Authenticate with root credentials to query bucket existence and versioning state.
    client = Minio(
        host,
        # Supply MinIO root credentials to query bucket existence and versioning.
        access_key=env_map.get("MINIO_ROOT_USER", "minioadmin"),
        secret_key=env_map.get("MINIO_ROOT_PASSWORD", "change_me_local_minio"),
        secure=secure,
    )
    # Query bucket existence, versioning status, and newest object mtime directly first.
    try:
        if not client.bucket_exists(bucket):
            return False, False, None
        ver = client.get_bucket_versioning(bucket)
        ver_ok = getattr(ver, "status", None) == "Enabled"
        # Walk all archive objects to find the most recent backup timestamp for RPO checks.
        latest: datetime | None = None
        for obj in client.list_objects(bucket, recursive=True):
            if obj.last_modified and (latest is None or obj.last_modified > latest):
                latest = obj.last_modified
        # Return direct MinIO probe results when host-side access succeeds.
        return True, ver_ok, latest
    except (OSError, S3Error, Urllib3HTTPError) as exc:
        # Retry inside the Compose network when MinIO is isolated from localhost ports.
        proj = detect_active_compose_project()
        if not proj:
            raise
        # Run a read-only MinIO probe script inside the active Compose project network.
        probe = (
            "import json, os\n"
            "from minio import Minio\n"
            "ep = os.getenv('MINIO_ENDPOINT', 'http://minio:9000')\n"
            "c = Minio(ep.replace('http://','').replace('https://','').rstrip('/'),"
            "access_key=os.getenv('MINIO_ROOT_USER','minioadmin'),"
            "secret_key=os.getenv('MINIO_ROOT_PASSWORD','minioadmin123'),"
            "secure=ep.startswith('https://'))\n"
            "b = os.getenv('MINIO_BUCKET_BACKUP','lakehouse-backups')\n"
            "if not c.bucket_exists(b): print(json.dumps({'exists':False,'ver':False,'latest':None})); raise SystemExit(0)\n"
            "ver = getattr(c.get_bucket_versioning(b), 'status', None) == 'Enabled'\n"
            "latest = None\n"
            "for obj in c.list_objects(b, recursive=True):\n"
            "    if obj.last_modified and (latest is None or obj.last_modified > latest): latest = obj.last_modified\n"
            "print(json.dumps({'exists':True,'ver':ver,'latest':latest.isoformat() if latest else None}))\n"
        )
        # Forward MinIO root credentials and bucket name explicitly to the ephemeral container.
        res = run_in_app_network(
            proj,
            ["python", "-c", probe],
            # Inject MinIO root credentials and backup bucket name into the ephemeral probe.
            env_vars={
                "MINIO_ROOT_USER": env_map.get("MINIO_ROOT_USER", "minioadmin"),
                # Keep fallback aligned with default local Compose credentials.
                "MINIO_ROOT_PASSWORD": env_map.get("MINIO_ROOT_PASSWORD", "minioadmin123"),
                "MINIO_BUCKET_BACKUP": bucket,
            },
            timeout=15,
        )
        # Fail with container stderr when the in-network MinIO probe does not return JSON.
        if res.returncode != 0 or not res.stdout.strip():
            raise RuntimeError(res.stderr.strip() or "In-network MinIO backup probe failed") from exc
        # Parse final JSON stdout line into `(exists, versioning_enabled, latest_datetime)`.
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        latest_dt = datetime.fromisoformat(payload["latest"]) if payload.get("latest") else None
        return bool(payload["exists"]), bool(payload["ver"]), latest_dt


def check_backup_readiness(
    env_map: dict[str, str],
    backup_inspector: Callable[[dict[str, str]], tuple[bool, bool, datetime | None]] | None = None,
) -> list[CheckResult]:
    """Verify MinIO lakehouse-backups versioning and latest backup RPO recency.

    Args:
        env_map: Merged runtime environment dictionary.
        backup_inspector: Optional `(env_map) -> (exists, versioned, latest_dt)` test override.

    Returns:
        Single-element `CheckResult` list reporting backup bucket readiness and RPO SLA status.
    """
    eduoss_env = (env_map.get("EDUOSS_ENV") or "demo").strip().lower() or "demo"
    inspector = backup_inspector or _default_backup_inspector
    # Catch MinIO socket/S3 errors so offline dev boxes report WARN instead of crashing.
    try:
        exists, versioned, latest = inspector(env_map)
    except (OSError, RuntimeError, ValueError, S3Error, Urllib3HTTPError) as exc:
        st = STATUS_FAIL if eduoss_env == "production" else STATUS_WARN
        # Report MinIO unavailability with `make minio-init` hint.
        return [
            CheckResult(
                "backups",
                "backup_readiness",
                # Escalate MinIO outage to FAIL in production, WARN in dev/demo.
                st,
                f"MinIO backup check unavailable ({exc})",
                "Ensure MinIO is running and run `docker compose --profile bootstrap run --rm bootstrap ensure-minio`.",
            )
        ]

    # Verify backup bucket exists and has S3 versioning enabled.
    if not exists:
        st = STATUS_FAIL if eduoss_env == "production" else STATUS_WARN
        # Fail in production or warn locally when backup bucket hasn't been created.
        return [
            CheckResult(
                "backups",
                "backup_readiness",
                # Surface missing `lakehouse-backups` bucket with `make minio-init` hint.
                st,
                "Backup bucket 'lakehouse-backups' missing",
                "Run `make demo-up` or `bootstrap ensure-minio` to create the versioned backup bucket.",
            )
        ]
    if not versioned:
        # Warn in dev/demo or fail in production when bucket versioning is disabled.
        return [
            CheckResult(
                "backups",
                "backup_readiness",
                # Enforce MinIO bucket versioning in production.
                STATUS_WARN if eduoss_env != "production" else STATUS_FAIL,
                "Bucket 'lakehouse-backups' versioning is not Enabled",
                "Run `bootstrap ensure-minio` to enable MinIO bucket versioning.",
            )
        ]
    if latest is None:
        # Warn when bucket exists and is versioned but no archives have landed yet.
        return [
            CheckResult(
                "backups",
                "backup_readiness",
                # Warn when versioned backup bucket contains zero archives so far.
                STATUS_WARN,
                "Bucket 'lakehouse-backups' is versioned but contains no archives yet",
                "Run `offen/docker-volume-backup` or `make restore-drill` once backups exist.",
            )
        ]

    # Compare newest backup timestamp against 26-hour daily RPO SLA threshold.
    now = datetime.now(UTC)
    latest_utc = latest if latest.tzinfo else latest.replace(tzinfo=UTC)
    age_h = max(0.0, (now - latest_utc).total_seconds() / 3600.0)
    # Derive security profile (`standup` in production, `demo` otherwise) for SLA severity.
    sec_profile = (env_map.get("EDUOSS_SECURITY_PROFILE") or ("standup" if eduoss_env == "production" else "demo")).strip().lower()
    if age_h <= 26.0:
        return [CheckResult("backups", "backup_readiness", STATUS_PASS, f"Versioned backup bucket healthy (latest archive {age_h:.1f}h old)")]
    st = STATUS_FAIL if (eduoss_env == "production" or sec_profile == "standup") else STATUS_WARN
    # Flag stale backup archives exceeding 26 hours.
    return [
        CheckResult(
            "backups",
            "backup_readiness",
            # Report stale backup age exceeding 26h daily RPO SLA.
            st,
            f"Latest backup archive is {age_h:.1f}h old (> 26h SLA)",
            "Verify `volume-backup` sidecar logs and run `make restore-drill`.",
        )
    ]


def check_oidc_and_mfa(
    env_map: dict[str, str],
    http_getter: Callable[[str, bool], int | None] | None = None,
) -> list[CheckResult]:
    """Verify OIDC discovery reachability, MFA claim posture, and Redis session store readiness.

    Args:
        env_map: Merged runtime environment dictionary.
        http_getter: Optional `(url, verify_tls) -> status_code` override for tests.

    Returns:
        List of `CheckResult` entries for `mfa_posture` and `oidc_discovery`.
    """
    results: list[CheckResult] = []
    getter = http_getter or _default_http_get
    eduoss_env = (env_map.get("EDUOSS_ENV") or "demo").strip().lower() or "demo"
    sec_profile = (env_map.get("EDUOSS_SECURITY_PROFILE") or ("standup" if eduoss_env == "production" else "demo")).strip().lower()
    # Default MFA requirement to True under `standup` unless explicitly overridden.
    mfa_req = (env_map.get("EDUOSS_REQUIRE_MFA") or ("true" if sec_profile == "standup" else "false")).strip().lower() in {"1", "true", "yes"}
    issuer = (env_map.get("OIDC_ISSUER_URL") or "").strip().rstrip("/")
    allowed_domains = (env_map.get("OIDC_ALLOWED_DOMAINS") or "*").strip()
    tls_mode = (env_map.get("EDUOSS_TLS_MODE") or "internal").strip().lower()

    # Evaluate MFA and domain allowlist posture against `standup` policy.
    if sec_profile == "standup" and not mfa_req:
        # Fail standup preflight when MFA enforcement is disabled.
        results.append(
            CheckResult(
                "identity_sso",
                "mfa_posture",
                # Report disabled MFA under `standup` profile.
                STATUS_FAIL,
                "EDUOSS_SECURITY_PROFILE=standup has EDUOSS_REQUIRE_MFA disabled",
                "Set EDUOSS_REQUIRE_MFA=true and configure OAUTH2_PROXY_ACR_VALUES.",
            )
        )
    elif sec_profile == "standup" and allowed_domains == "*":
        # Warn when standup MFA is enabled without institutional email domain restriction.
        results.append(
            CheckResult(
                "identity_sso",
                "mfa_posture",
                # Warn when `OIDC_ALLOWED_DOMAINS` remains wildcard `*` in standup.
                STATUS_WARN,
                "Standup MFA enabled, but OIDC_ALLOWED_DOMAINS='*' permits any IdP domain",
                "Restrict OIDC_ALLOWED_DOMAINS to your institutional domain (e.g. university.edu).",
            )
        )
    else:
        # Confirm active security profile, MFA enforcement, and domain allowlist.
        results.append(
            CheckResult(
                "identity_sso",
                "mfa_posture",
                # Report PASS with evaluated MFA and OIDC domain posture.
                STATUS_PASS,
                f"security_profile={sec_profile}, mfa_required={mfa_req}, allowed_domains={allowed_domains}",
            )
        )

    # Probe `.well-known/openid-configuration` when an OIDC issuer URL is configured.
    if issuer:
        disc_url = f"{issuer}/.well-known/openid-configuration"
        code = getter(disc_url, tls_mode != "internal")
        # Require HTTP 200 on `.well-known/openid-configuration` for valid OIDC discovery.
        if code == 200:
            results.append(CheckResult("identity_sso", "oidc_discovery", STATUS_PASS, f"OIDC discovery reachable at {disc_url}"))
        else:
            # Fail in standup if OIDC discovery is unreachable; warn in dev/demo.
            st = STATUS_FAIL if sec_profile == "standup" else STATUS_WARN
            # Emit OIDC discovery failure/warning with Caddy/IdP remediation hint.
            results.append(
                CheckResult(
                    "identity_sso",
                    "oidc_discovery",
                    # Surface unreachable OIDC discovery endpoint and HTTP status.
                    st,
                    f"OIDC discovery unreachable at {disc_url} (HTTP {code})",
                    "Ensure IdP / Dex is running and Caddy TLS is reachable.",
                )
            )
    else:
        # Empty OIDC_ISSUER_URL is allowed only in local dev/demo modes.
        st = STATUS_FAIL if sec_profile == "standup" else STATUS_PASS
        detail = (
            "OIDC_ISSUER_URL is empty"
            # Distinguish missing standup OIDC issuer from intentional local dev mode.
            if sec_profile == "standup"
            else "Non-standup mode without external OIDC_ISSUER_URL"
        )
        # Attach configuration guidance whenever `standup` fails for missing issuer.
        results.append(
            CheckResult(
                "identity_sso",
                "oidc_discovery",
                # Require OIDC_ISSUER_URL in standup; pass cleanly in local dev.
                st,
                detail,
                "Configure OIDC_ISSUER_URL in .env or eduoss.provision.json." if st == STATUS_FAIL else "",
            )
        )
    return results


def _default_tls_inspector(base_url: str, env_map: dict[str, str] | None = None) -> tuple[float | None, str]:
    """Inspect leaf TLS certificate remaining validity days using verified TLS >= 1.2.

    Args:
        base_url: HTTPS portal origin URL to inspect.
        env_map: Optional environment dictionary supplying local CA and crypto profile settings.

    Returns:
        Tuple `(remaining_days, subject_or_error)` where `remaining_days` is `None` on failure.
    """
    from eduoss.core.crypto import resolve_crypto_policy
    from eduoss.core.env import resolve_local_ca_verify

    # Reject non-HTTPS origins immediately rather than opening a cleartext socket.
    parsed = urlparse(base_url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None, "non-https origin"
    # Extract target SNI hostname and default HTTPS port 443.
    host = parsed.hostname
    port = parsed.port or 443
    # Build a verified SSLContext pinned to the local Caddy CA when present.
    ca_verify = resolve_local_ca_verify(REPO_ROOT, env_map or {})
    cafile = ca_verify if isinstance(ca_verify, str) else None
    ctx = ssl.create_default_context(cafile=cafile)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    # Enforce TLS 1.3 floor when required by the active cryptographic policy profile.
    crypto_profile = (env_map or {}).get("EDUOSS_CRYPTO_PROFILE", "classical_modern").strip() or "classical_modern"
    try:
        if resolve_crypto_policy(crypto_profile).min_tls_protocol == "tls1.3":
            ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    # Keep TLS 1.2 floor if an unrecognized crypto profile string is configured.
    except ValueError:
        pass
    # Perform TLS handshake and compute leaf certificate remaining lifetime in fractional days.
    try:
        with socket.create_connection((host, port), timeout=3) as raw_sock:
            with ctx.wrap_socket(raw_sock, server_hostname=host) as tls_sock:
                cert = tls_sock.getpeercert()
                # Require a verified peer certificate containing an X.509 `notAfter` field.
                if not cert or "notAfter" not in cert:
                    return None, "no verified peer certificate"
                # Convert X.509 `notAfter` timestamp into remaining days relative to UTC now.
                not_after_ts = ssl.cert_time_to_seconds(str(cert["notAfter"]))
                days = (not_after_ts - datetime.now(UTC).timestamp()) / 86400.0
                subj_parts = [f"{k}={v}" for rdn in cert.get("subject", ()) for k, v in rdn if isinstance(rdn, tuple)]
                return days, ", ".join(subj_parts) or host
    # Return handshake/verification errors as a diagnostic string instead of raising.
    except (OSError, ssl.SSLError, ValueError) as exc:
        return None, str(exc)


def _default_jwks_inspector(issuer: str, verify_tls: bool) -> tuple[bool, int, str]:
    """Fetch OIDC discovery -> jwks_uri and confirm at least one signing key is published.

    Args:
        issuer: OIDC issuer base URL.
        verify_tls: Whether to verify HTTPS TLS certificates during discovery/JWKS fetch.

    Returns:
        Tuple `(ok, key_count, jwks_uri_or_error)`.
    """
    import warnings

    # Query standard OIDC discovery metadata to locate the authoritative JWKS endpoint.
    disc_url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
    try:
        with warnings.catch_warnings():
            # Suppress urllib3 self-signed warnings only when internal PKI disables verification.
            if not verify_tls:
                warnings.simplefilter("ignore")
            # Fetch OIDC discovery document and require an HTTP 2xx response.
            disc = get_http_session().get(disc_url, timeout=3, verify=verify_tls)
            if not disc.ok:
                return False, 0, f"discovery HTTP {disc.status_code}"
            # Extract `jwks_uri` and fail if the IdP omits key publication metadata.
            jwks_uri = str((disc.json() or {}).get("jwks_uri") or "").strip()
            if not jwks_uri:
                return False, 0, "jwks_uri missing from discovery document"
            # Fetch JWKS JSON and verify at least one active signing key is advertised.
            jwks = get_http_session().get(jwks_uri, timeout=3, verify=verify_tls)
            if not jwks.ok:
                return False, 0, f"jwks HTTP {jwks.status_code}"
            # Count published JWK entries so empty key sets are flagged immediately.
            keys = (jwks.json() or {}).get("keys") or []
            return len(keys) > 0, len(keys), jwks_uri
    except (requests.RequestException, ValueError) as exc:
        # Surface network or malformed JSON errors to the caller cleanly.
        return False, 0, str(exc)


def check_tls_and_jwks_expiry(
    env_map: dict[str, str],
    *,
    http_getter: Callable[[str, bool], int | None] | None = None,
    tls_inspector: Callable[[str], tuple[float | None, str]] | None = None,
    jwks_inspector: Callable[[str, bool], tuple[bool, int, str]] | None = None,
) -> list[CheckResult]:
    """Check HTTPS leaf TLS certificate expiry and OIDC JWKS signing-key availability.

    Args:
        env_map: Merged runtime environment dictionary.
        http_getter: Optional HTTP getter override (presence skips unmocked TLS/JWKS calls).
        tls_inspector: Optional `(base_url) -> (days_left, info)` test override.
        jwks_inspector: Optional `(issuer, verify_tls) -> (ok, key_count, detail)` test override.

    Returns:
        List of `CheckResult` entries covering `tls_cert_expiry` and `oidc_jwks`.
    """
    from eduoss.core.env import resolve_portal_base_url

    # Resolve deployment environment, security profile, TLS mode, and portal base URL.
    results: list[CheckResult] = []
    eduoss_env = (env_map.get("EDUOSS_ENV") or "demo").strip().lower() or "demo"
    # Default to `standup` profile in production and `demo` locally unless explicitly set.
    sec_profile = (
        env_map.get("EDUOSS_SECURITY_PROFILE") or ("standup" if eduoss_env == "production" else "demo")
    ).strip().lower()
    # Read TLS termination mode (`internal` vs public ACME) and public portal origin.
    tls_mode = (env_map.get("EDUOSS_TLS_MODE") or "internal").strip().lower()
    base_url = resolve_portal_base_url(env_map)

    # Probe leaf TLS certificate validity unless skipped by an offline mocked HTTP test run.
    if tls_inspector is not None or http_getter is None:
        # Prefer caller-injected TLS inspector during unit tests; otherwise perform live handshake.
        days_left, info = (
            tls_inspector(base_url)
            if tls_inspector is not None
            else _default_tls_inspector(base_url, env_map)
        )
        # Missing TLS certificates fail in standup/production but are skipped cleanly in dev.
        if days_left is None:
            if sec_profile == "standup" or eduoss_env == "production":
                # Emit FAIL when production/standup ingress does not present a valid leaf cert.
                results.append(
                    CheckResult(
                        "identity_sso",
                        "tls_cert_expiry",
                        # Missing or untrusted cert blocks zero-trust standup readiness.
                        STATUS_FAIL,
                        f"Unable to verify TLS certificate at {base_url}: {info}",
                        "Ensure Caddy HTTPS ingress is healthy and serving a valid certificate.",
                    )
                )
            else:
                # Local dev stacks may run without Caddy TLS; record PASS with skip reason.
                results.append(
                    CheckResult(
                        "identity_sso",
                        "tls_cert_expiry",
                        # Skip missing local HTTPS cert cleanly in non-standup dev/demo runs.
                        STATUS_PASS,
                        f"TLS expiry probe skipped in {eduoss_env} ({info})",
                    )
                )
        elif tls_mode == "internal" and days_left > (1.0 / 24.0):
            # Caddy internal PKI intentionally issues short-lived (~12h) auto-renewed leaf certificates.
            results.append(
                CheckResult(
                    "identity_sso",
                    "tls_cert_expiry",
                    # Treat internal CA leaf certs with >1h remaining as healthy auto-renewed certs.
                    STATUS_PASS,
                    f"Caddy internal PKI leaf valid for {days_left * 24.0:.1f}h (auto-renewed)",
                )
            )
        elif days_left <= 3.0:
            # Fail critically when fewer than 3 days remain before TLS certificate expiration.
            results.append(
                CheckResult(
                    "identity_sso",
                    "tls_cert_expiry",
                    # Immediate rotation required within the 72-hour critical window.
                    STATUS_FAIL,
                    f"TLS certificate expires in {days_left:.1f}d ({info})",
                    "Renew or rotate Caddy TLS certificate immediately.",
                )
            )
        elif days_left <= 14.0:
            # Warn at <= 14 days remaining so operators verify ACME or CA renewal well ahead of outage.
            results.append(
                CheckResult(
                    "identity_sso",
                    "tls_cert_expiry",
                    # Surface proactive 14-day certificate renewal warning before expiration.
                    STATUS_WARN,
                    f"TLS certificate expires in {days_left:.1f}d ({info})",
                    "Verify ACME/internal CA auto-renewal before expiration.",
                )
            )
        else:
            # Record PASS when public/ACME certificate has > 14 days of validity left.
            results.append(
                CheckResult(
                    "identity_sso",
                    "tls_cert_expiry",
                    # Certificate exceeds the 14-day warning window with valid chain.
                    STATUS_PASS,
                    f"TLS certificate valid for {days_left:.1f}d ({info})",
                )
            )

    # Probe OIDC JWKS endpoint whenever an issuer is configured and network/mock inspector is active.
    issuer = (env_map.get("OIDC_ISSUER_URL") or "").strip().rstrip("/")
    if issuer and (jwks_inspector is not None or http_getter is None):
        # Invoke custom test inspector or live OIDC discovery -> JWKS HTTP probe.
        j_inspector = jwks_inspector or _default_jwks_inspector
        ok_jwks, key_cnt, detail = j_inspector(issuer, tls_mode != "internal")
        # Require at least one published signing key so oauth2-proxy can verify ID tokens.
        if ok_jwks and key_cnt > 0:
            # Emit PASS result when the IdP publishes at least one active JWK signing key.
            results.append(
                CheckResult(
                    "identity_sso",
                    "oidc_jwks",
                    # Record active signing key count and resolved JWKS URI.
                    STATUS_PASS,
                    f"OIDC JWKS healthy ({key_cnt} signing key(s) at {detail})",
                )
            )
        else:
            # Escalate unreachable or empty JWKS to FAIL under the standup security profile.
            st = STATUS_FAIL if sec_profile == "standup" else STATUS_WARN
            # Record JWKS availability error with IdP reachability remediation hint.
            results.append(
                CheckResult(
                    "identity_sso",
                    "oidc_jwks",
                    # Surface exact JWKS probe failure detail and IdP verification hint.
                    st,
                    f"OIDC JWKS check failed ({detail})",
                    "Verify OIDC IdP / Dex JWKS endpoint reachability and key rotation state.",
                )
            )
    # Return all TLS expiry and OIDC JWKS signing-key checks.
    return results


def check_wal_and_disk_saturation(
    repo_root: Path,
    env_map: dict[str, str],
    *,
    disk_usage_fn: Callable[[Path], tuple[int, int, int]] | None = None,
) -> list[CheckResult]:
    """Check filesystem saturation percentage and PostgreSQL WAL PITR archive readiness.

    Args:
        repo_root: Repository root directory whose backing volume is checked.
        env_map: Merged runtime environment dictionary.
        disk_usage_fn: Optional `(path) -> (total, used, free)` test override.

    Returns:
        List of `CheckResult` entries covering `disk_saturation` and `wal_archive`.
    """
    results: list[CheckResult] = []
    eduoss_env = (env_map.get("EDUOSS_ENV") or "demo").strip().lower() or "demo"
    # Derive security profile (`standup` in production, `demo` locally unless overridden).
    sec_profile = (
        env_map.get("EDUOSS_SECURITY_PROFILE") or ("standup" if eduoss_env == "production" else "demo")
    ).strip().lower()
    # Measure filesystem utilization via injected test callback or `shutil.disk_usage`.
    if disk_usage_fn is not None:
        total_b, used_b, _free_b = disk_usage_fn(repo_root)
    else:
        usage = shutil.disk_usage(repo_root)
        total_b, used_b = usage.total, usage.used
    # Guard against zero-byte synthetic totals and evaluate 95% FAIL / 85% WARN saturation bands.
    used_pct = (100.0 * used_b / total_b) if total_b > 0 else 0.0
    if used_pct >= 95.0:
        # Emit critical saturation failure once volume usage reaches or exceeds 95%.
        results.append(
            CheckResult(
                "host_env",
                "disk_saturation",
                # Critical saturation risks PostgreSQL WAL and DuckDB write stalls.
                STATUS_FAIL,
                f"Disk saturation critical ({used_pct:.1f}% used)",
                "Free disk space or expand volume before WAL/DuckDB writes stall.",
            )
        )
    elif used_pct >= 85.0:
        # Warn above 85% so operators prune container images or resize volumes proactively.
        results.append(
            CheckResult(
                "host_env",
                "disk_saturation",
                # Report elevated utilization with cleanup remediation hint.
                STATUS_WARN,
                f"Disk saturation elevated ({used_pct:.1f}% used)",
                "Prune stale container images or expand backing volume.",
            )
        )
    else:
        # Record healthy filesystem utilization below 85%.
        results.append(
            CheckResult(
                "host_env",
                "disk_saturation",
                # Utilization remains safely under the 85% warning watermark.
                STATUS_PASS,
                f"Disk saturation healthy ({used_pct:.1f}% used)",
            )
        )

    # Audit PostgreSQL WAL archive directory for point-in-time recovery (PITR) readiness.
    wal_dir = Path(env_map.get("EDUOSS_WAL_ARCHIVE_DIR") or (repo_root / "data" / "pitr" / "wal"))
    pitr_required = (env_map.get("EDUOSS_ENABLE_PITR") or "").strip().lower() in {"1", "true", "yes"}
    if wal_dir.is_dir():
        wal_files = [p for p in wal_dir.iterdir() if p.is_file()]
        # When WAL segments exist, verify the newest segment is within the 26-hour daily RPO window.
        if wal_files:
            newest_mtime = max(p.stat().st_mtime for p in wal_files)
            age_h = max(0.0, (datetime.now(UTC).timestamp() - newest_mtime) / 3600.0)
            st = STATUS_PASS if age_h <= 26.0 else (STATUS_FAIL if sec_profile == "standup" else STATUS_WARN)
            # Report WAL segment count and age of the most recently archived segment.
            results.append(
                CheckResult(
                    "backups",
                    "wal_archive",
                    # Escalate stale WAL shipping to FAIL only under the standup profile.
                    st,
                    f"WAL archive present ({len(wal_files)} segment(s), latest {age_h:.1f}h old)",
                    "Verify PostgreSQL archive_command / WAL shipping." if st != STATUS_PASS else "",
                )
            )
        else:
            # Empty WAL directory fails only when PITR is explicitly enabled in standup mode.
            st = STATUS_FAIL if (pitr_required and sec_profile == "standup") else STATUS_PASS
            # Emit WAL segment absence check with archive_mode hint when non-passing.
            results.append(
                CheckResult(
                    "backups",
                    "wal_archive",
                    # Guide operator to enable PostgreSQL `archive_mode` when segments are missing.
                    st,
                    "WAL archive directory exists with 0 archived segments",
                    "Enable PostgreSQL archive_mode and verify WAL shipping." if st != STATUS_PASS else "",
                )
            )
    elif pitr_required and (sec_profile == "standup" or eduoss_env == "production"):
        # Fail when PITR is required in production/standup but the WAL directory was never initialized.
        results.append(
            CheckResult(
                "backups",
                "wal_archive",
                # Direct operator to `make backup-worm-init` to initialize PITR archival.
                STATUS_FAIL,
                f"EDUOSS_ENABLE_PITR=true but WAL archive directory missing ({wal_dir})",
                "Initialize PITR WAL archival via `make backup-worm-init`.",
            )
        )
    else:
        # PITR WAL archival is optional in local dev/demo stacks without `EDUOSS_ENABLE_PITR=true`.
        results.append(
            CheckResult(
                "backups",
                "wal_archive",
                # Pass cleanly when PITR archival is not mandated by the active profile.
                STATUS_PASS,
                "WAL PITR archive check optional in current profile",
            )
        )
    # Return filesystem saturation and WAL archival diagnostic results.
    return results


def emit_doctor_alert(
    report: DoctorReport,
    env_map: dict[str, str],
    *,
    alert_log_path: Path | None = None,
    http_poster: Callable[[str, dict[str, object]], int] | None = None,
) -> dict[str, object]:
    """Record a doctor failure event and deliver webhook alerts unless ALERT_MODE=shadow.

    Args:
        report: Completed `DoctorReport` dictionary from `run_doctor`.
        env_map: Merged runtime environment dictionary supplying alert webhook settings.
        alert_log_path: Optional override path for the JSONL alert audit ledger.
        http_poster: Optional `(url, payload) -> status_code` webhook override for tests.

    Returns:
        Recorded alert event dictionary including delivery status and failed check IDs.
    """
    alert_mode = (env_map.get("ALERT_MODE") or "live").strip().lower() or "live"
    log_path = alert_log_path or (REPO_ROOT / "data" / "audit" / "doctor_alerts.jsonl")
    failed = [c for c in report["checks"] if c["status"] == STATUS_FAIL]
    # Assemble structured failure payload for both local audit logging and webhook delivery.
    event: dict[str, object] = {
        "timestamp_utc": report["timestamp_utc"],
        "eduoss_env": report["eduoss_env"],
        "alert_mode": alert_mode,
        # Capture exact failing `<category>.<name>` identifiers for alert triage.
        "fail_count": len(failed),
        "failed_checks": [f"{c['category']}.{c['name']}" for c in failed],
        "delivered": False,
    }
    # Select notification webhook URL, preferring doctor-specific config over backup fallback.
    target_url = (
        env_map.get("DOCTOR_NOTIFICATION_URL") or env_map.get("BACKUP_NOTIFICATION_URLS") or ""
    ).strip()
    # Dispatch HTTP webhook only when failures exist, mode is live, and URL uses HTTP(S).
    if failed and alert_mode != "shadow" and target_url.startswith(("http://", "https://")):
        poster = http_poster or (
            lambda url, payload: get_http_session().post(url, json=payload, timeout=5).status_code
        )
        # Capture HTTP status or network error inside the audit event rather than raising.
        try:
            code = poster(target_url, event)
            event["delivered"] = 200 <= code < 300
            event["http_status"] = code
        # Record transport failure inside the event ledger rather than aborting doctor.
        except requests.RequestException as exc:
            event["delivery_error"] = str(exc)

    # Append the event to the local JSONL audit ledger regardless of webhook delivery outcome.
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event) + "\n")
    return event


def run_doctor(
    repo_root: Path = REPO_ROOT,
    env_override: dict[str, str] | None = None,
    cmd_runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
    pg_inspector: Callable[[dict[str, str]], tuple[list[tuple[str, bool, bool]], int]] | None = None,
    bronze_validator: Callable[[], object] | None = None,
    http_getter: Callable[[str, bool], int | None] | None = None,
    backup_inspector: Callable[[dict[str, str]], tuple[bool, bool, datetime | None]] | None = None,
    tls_inspector: Callable[[str], tuple[float | None, str]] | None = None,
    jwks_inspector: Callable[[str, bool], tuple[bool, int, str]] | None = None,
    disk_usage_fn: Callable[[Path], tuple[int, int, int]] | None = None,
) -> DoctorReport:
    """Execute all read-only diagnostic checks and return structured summary.

    Args:
        repo_root: Repository root directory.
        env_override: Optional environment overrides layered above `.env` and `os.environ`.
        cmd_runner: Optional subprocess runner override for Docker checks.
        pg_inspector: Optional Postgres role/RLS inspector override.
        bronze_validator: Optional Bronze contract validator override.
        http_getter: Optional HTTP GET probe override.
        backup_inspector: Optional MinIO backup readiness inspector override.
        tls_inspector: Optional TLS certificate expiry probe override.
        jwks_inspector: Optional OIDC JWKS key probe override.
        disk_usage_fn: Optional disk saturation usage override.

    Returns:
        Complete `DoctorReport` dictionary with summary counts and individual checks.
    """
    env_map = _load_merged_env(repo_root, env_override)
    alert_mode = (env_map.get("ALERT_MODE") or "live").strip().lower() or "live"
    checks = [
        *check_host_and_env(repo_root, env_map, cmd_runner=cmd_runner),
        # Evaluate filesystem saturation and PITR WAL archival alongside host prerequisites.
        *check_wal_and_disk_saturation(repo_root, env_map, disk_usage_fn=disk_usage_fn),
        *check_oidc_and_mfa(env_map, http_getter=http_getter),
        *check_tls_and_jwks_expiry(
            env_map,
            # Pass optional mock probes through so offline tests stay hermetic.
            http_getter=http_getter,
            tls_inspector=tls_inspector,
            jwks_inspector=jwks_inspector,
        ),
        # Run FERPA/BI isolation, ingress hardening, and MinIO backup RPO diagnostics.
        *check_data_and_ferpa(repo_root, env_map, pg_inspector=pg_inspector, bronze_validator=bronze_validator),
        *check_ingress_and_services(repo_root, env_map, http_getter=http_getter),
        *check_backup_readiness(env_map, backup_inspector=backup_inspector),
    ]
    # Tally PASS/WARN/FAIL outcomes; any FAIL marks the overall report as not passed.
    pass_n = sum(1 for c in checks if c.status == STATUS_PASS)
    warn_n = sum(1 for c in checks if c.status == STATUS_WARN)
    fail_n = sum(1 for c in checks if c.status == STATUS_FAIL)
    # Serialize frozen CheckResult dataclasses into JSON-compatible dictionaries.
    check_dicts: list[CheckDict] = [
        {
            "category": c.category,
            "name": c.name,
            "status": c.status,
            # Include remediation guidance alongside status detail for operator output.
            "detail": c.detail,
            "remediation": c.remediation,
        }
        for c in checks
    ]
    # Assemble final UTC-timestamped diagnostic report dictionary.
    return {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "eduoss_env": (env_map.get("EDUOSS_ENV") or "demo").strip().lower() or "demo",
        "source_mode": (env_map.get("SOURCE_MODE") or "synthetic").strip().lower() or "synthetic",
        # Preserve active alert mode so downstream automation knows whether paging is shadowed.
        "alert_mode": alert_mode,
        "summary": {"pass": pass_n, "warn": warn_n, "fail": fail_n, "passed": fail_n == 0},
        "checks": check_dicts,
    }


def _print_human(report: DoctorReport) -> None:
    """Print human-readable doctor check statuses, remediations, and summary totals.

    Args:
        report: Completed `DoctorReport` dictionary to format onto stdout.
    """
    print(
        f"edu-oss doctor (EDUOSS_ENV={report['eduoss_env']}, "
        f"SOURCE_MODE={report['source_mode']}, ALERT_MODE={report['alert_mode']})"
    )
    # Emit one line per check and indent remediation instructions for non-PASS entries.
    for chk in report["checks"]:
        line = f"  [{chk['status']}] {chk['category']}.{chk['name']}: {chk['detail']}"
        print(line)
        # Print operator remediation guidance only for WARN or FAIL checks.
        if chk["remediation"] and chk["status"] != STATUS_PASS:
            print(f"         -> {chk['remediation']}")
    # Print aggregate PASS/WARN/FAIL totals as the final status line.
    s = report["summary"]
    print(f"Summary: PASS={s['pass']} WARN={s['warn']} FAIL={s['fail']}")


def run_doctor_watch(
    *,
    interval_s: float = 30.0,
    iterations: int = 0,
    as_json: bool = False,
    notify: bool = False,
    runner_fn: Callable[[], DoctorReport] = run_doctor,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Run doctor continuously (or for N bounded soak iterations) for live stability monitoring.

    Args:
        interval_s: Poll interval in seconds between diagnostic sweeps.
        iterations: Maximum number of cycles (`0` runs continuously until Ctrl+C).
        as_json: If True, print one JSON report line per cycle.
        notify: If True, emit alert events when any cycle fails.
        runner_fn: Diagnostic sweep callable (defaults to `run_doctor`).
        sleep_fn: Sleep function override for deterministic unit tests.

    Returns:
        Exit code `0` if every cycle passed, or `1` if any cycle reported a failure.
    """
    cycle = 0
    any_failed = False
    env_map = _load_merged_env(REPO_ROOT, None)
    try:
        while True:
            # Execute one diagnostic pass and print in JSON or human-readable format.
            cycle += 1
            report = runner_fn()
            if as_json:
                print(json.dumps(report))
            else:
                # Print cycle divider with UTC timestamp before human-formatted check lines.
                print(f"--- doctor --watch cycle {cycle} ({report['timestamp_utc']}) ---")
                _print_human(report)
            # Record failure latch and optionally dispatch alert log/webhook notification.
            if not bool(report["summary"]["passed"]):
                any_failed = True
                if notify:
                    emit_doctor_alert(report, env_map)
            # Stop cleanly once the requested bounded iteration count is reached.
            if iterations > 0 and cycle >= iterations:
                break
            sleep_fn(max(0.1, interval_s))
    except KeyboardInterrupt:
        # Exit cleanly on Ctrl+C while preserving the cumulative failure exit code.
        pass
    return 1 if any_failed else 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for single-shot or continuous soak `--watch` health checks.

    Args:
        argv: Optional CLI argument list overriding `sys.argv[1:]`.

    Returns:
        Exit code `0` when all checks pass, or `1` on any failure.
    """
    parser = argparse.ArgumentParser(description="Read-only EduOSS operator preflight and health diagnostic.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    parser.add_argument("--watch", action="store_true", help="Continuously poll health checks for soak testing")
    parser.add_argument("--interval", type=float, default=30.0, help="Seconds between --watch cycles (default: 30)")
    # Allow bounded soak runs (`--iterations N`) and optional shadow/live webhook alerts.
    parser.add_argument("--iterations", type=int, default=0, help="Stop after N --watch cycles (0 = infinite)")
    # Enable failure alert logging and webhook delivery (suppressed externally under shadow mode).
    parser.add_argument(
        "--notify",
        action="store_true",
        help="Emit failure alert events (honors ALERT_MODE=shadow without external paging)",
    )
    # Parse CLI flags before choosing between watch mode and single-shot execution.
    args = parser.parse_args(argv)
    # Delegate to continuous soak loop when `--watch` is requested.
    if args.watch:
        return run_doctor_watch(
            interval_s=args.interval,
            iterations=args.iterations,
            # Pass JSON formatting and notification switches into the watch loop.
            as_json=args.json,
            notify=args.notify,
        )
    # Run single-shot diagnostic sweep and optionally emit a failure alert event.
    report = run_doctor()
    if args.notify and not bool(report["summary"]["passed"]):
        emit_doctor_alert(report, _load_merged_env(REPO_ROOT, None))
    # Print formatted output and return non-zero exit status on any FAIL check.
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_human(report)
    return 0 if bool(report["summary"]["passed"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
